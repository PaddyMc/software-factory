"""Claims: a run tells every board, before any agent runs, that it is working on a task.

The lock is git's own `--force-with-lease`: a push the remote applies only while the branch still
has the value the run expects, so of two racing runs exactly one wins. The record of the claim is
the draft PR it opens, whose body carries the claim block; a run that passes its gates pushes its
candidate over the claim commit and the draft becomes the task's ready PR. A run that loses the
claim builds nothing and exits 75 (devbox.md#claims, #the-lock, #the-claim-block).

A run that rebuilds on an open PR claims that PR the same way (devbox-t08, devbox.md#reworks): a
conflict resolution, a CI fix, a review rework or a `--force` rebuild pushes an empty claim commit
on the PR's head, leased on that head, turns the PR into a draft with the claim block above its
body, and builds from the head as it was. Its push is leased on the claim commit, so the PR's
commits never include it, and the PR is made ready again.
"""

import json
import re
import subprocess

from langchain_core.messages import AIMessage

from factory import agents, claims
from factory.cli import main
from factory.db import open_db
from conftest import git
from fake_model import ScriptedModel, call, scripts
from test_pipeline import (FMT, FMT_LOG, SANDBOX, SKIP, _ci_says, _github_says, _push_to_main, _review,
                           _reviews_say, _use_model, factory_repo)

BRANCH = "refs/heads/factory/demo-t01"
LEASE = "--force-with-lease=refs/heads/factory/demo-t01"      # the lease every claiming push carries
ISO = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|\+00:00)"    # a UTC ISO time, as the block carries

# The claim block, as devbox.md#the-claim-block specifies it: the JSON first, one sentence after.
BLOCK = ("<!-- factory-claim {{\"board\": \"{board}\", \"host\": \"{host}\", \"kind\": \"build\", "
         "\"since\": \"{since}\", \"heartbeat\": \"{heartbeat}\"}} -->\n"
         "The factory is building this task on {host} since {when} UTC. "
         "This draft becomes ready for review when its gates pass.")


def _block(host="devbox-a", board="3f9c1a7e02bd", since="2026-12-08T09:05:00+00:00"):
    return BLOCK.format(host=host, board=board, since=since, heartbeat=since, when=since[11:16])


def _state(fake_gh):
    return json.loads(fake_gh.read_text()) if fake_gh.exists() else {"prs": {}, "calls": []}


def _say(fake_gh, **changes):
    """Put a test's facts on the fake gh's state file, as GitHub would have them."""
    state = _state(fake_gh)
    state.update(changes)
    fake_gh.write_text(json.dumps(state))


def _checkout(repo):
    """The checkout's branches, index and files: everything a claim commit must leave alone."""
    return (git(repo, "rev-parse", "HEAD"),
            git(repo, "for-each-ref", "refs/heads", "refs/tags"),
            git(repo, "status", "--porcelain"))


def _watch_the_claim(monkeypatch, repo, ref=BRANCH):
    """Record the claim (its branch's head) and the checkout when the run creates the worktree,
    which the claim must already have happened by. Looking changes nothing."""
    from factory import pipeline
    seen = {}
    real = pipeline.create_worktree

    def spy(root, home, task_id, base_ref, merge=()):
        if "claim" not in seen:
            seen["claim"] = git(repo, "ls-remote", "origin", ref).split()[0]
            seen["checkout"] = _checkout(repo)
        return real(root, home, task_id, base_ref, merge)

    monkeypatch.setattr(pipeline, "create_worktree", spy)
    return seen


def _traced_pushes(monkeypatch, tmp_path):
    """Every git push the run makes, with its arguments, as git's own trace records them."""
    trace = tmp_path / "git-trace.log"
    monkeypatch.setenv("GIT_TRACE", str(trace))

    def made():
        if not trace.exists():
            return []
        return [line.split("trace: built-in: git ", 1)[1].split()
                for line in trace.read_text().splitlines() if "trace: built-in: git push" in line]
    return made


def _claim_sha(pushes):
    """The claim commit's sha, read from the push that claimed: its refspec names the commit it
    pushes, where a deletion's refspec (or the candidate push's HEAD) names no sha."""
    for p in pushes():
        if p[0] != "push" or LEASE + ":" not in p:
            continue
        for arg in p:
            if arg.endswith(":" + BRANCH) and not arg.startswith(":"):
                return arg.split(":")[0]
    raise AssertionError("no claim push in git's trace")


def _claimed_pushes(pushes):
    """Every claiming push as (the commit its refspec pushes, the head its lease expects), in the
    order the run made them: the claim's push on the PR's head, and the pushes that replace it."""
    out = []
    for p in pushes():
        lease = next((a for a in p if a.startswith(LEASE + ":")), None)
        if lease is None:
            continue
        spec = next((a for a in p if a.endswith(":" + BRANCH) and not a.startswith(":")
                     and not a.startswith("-")), "")
        out.append((spec.split(":")[0] if spec else None, lease[len(LEASE) + 1:]))
    return out


def _watch_the_rework_claim(monkeypatch, repo, fake_gh, calls=()):
    """Record the branch's head, the PR and the model calls when the run creates its worktree — via
    create_worktree (a ci or review rework, or a --force rebuild) or replay_worktree (a conflict
    resolution) — by which time the whole rework claim must already be in place. Like
    _watch_the_claim, looking changes nothing; a run that never reaches its worktree leaves {}."""
    from factory import pipeline
    seen = {}
    real_create, real_replay = pipeline.create_worktree, pipeline.replay_worktree

    def record(task_id, base):
        if "head" not in seen:
            seen["head"] = git(repo, "ls-remote", "origin", f"refs/heads/factory/{task_id}").split()[0]
            seen["pr"] = json.loads(fake_gh.read_text())["prs"][f"factory/{task_id}"]
            seen["base"] = base
            seen["calls"] = list(calls)

    def create(root, home, task_id, base_ref, merge=()):
        record(task_id, base_ref)
        return real_create(root, home, task_id, base_ref, merge)

    def replay(root, home, task_id, old_base, candidate, onto, label):
        record(task_id, onto)
        return real_replay(root, home, task_id, old_base, candidate, onto, label)

    monkeypatch.setattr(pipeline, "create_worktree", create)
    monkeypatch.setattr(pipeline, "replay_worktree", replay)
    return seen


def test_the_board_id_is_made_once_and_kept(tmp_path):
    home = tmp_path / "a-board"
    home.mkdir()
    first = claims.board_id(home)
    assert re.fullmatch(r"[0-9a-f]{12}", first)              # 12 random lowercase hex characters
    assert (home / "board-id").read_text().strip() == first  # kept in $FACTORY_HOME/board-id
    assert claims.board_id(home) == first                    # one id across runs and restarts

    other = tmp_path / "another-board"
    other.mkdir()
    second = claims.board_id(other)
    assert second != first                                    # two FACTORY_HOMEs are two boards
    assert re.fullmatch(r"[0-9a-f]{12}", second)
    assert claims.board_id(other) == (other / "board-id").read_text().strip()


def test_a_fresh_run_opens_a_draft_pr_before_any_agent_runs(factory_repo, home, fake_gh, monkeypatch,
                                                            tmp_path):
    before = _checkout(factory_repo)
    base = git(factory_repo, "rev-parse", "origin/main")
    seen = _watch_the_claim(monkeypatch, factory_repo)
    pushes = _traced_pushes(monkeypatch, tmp_path)
    plays = scripts(review_verdicts=["APPROVE"])

    class FirstCall(ScriptedModel):
        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            if "draft" not in seen:
                seen["draft"] = _state(fake_gh)["prs"].get("factory/demo-t01")
            return super()._generate(messages, stop, run_manager, **kwargs)

    monkeypatch.setattr(agents, "build_model", lambda spec: FirstCall(plays=plays))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0

    # The claim was pushed before the worktree was created: an empty commit on the base, its
    # message naming the task, the board and the host.
    claim = seen["claim"]
    assert claim and claim != base
    commit = git(factory_repo, "cat-file", "commit", claim)
    assert commit.splitlines()[0].split()[1] == git(factory_repo, "rev-parse", f"{base}^{{tree}}")
    assert [l.split()[1] for l in commit.splitlines() if l.startswith("parent ")] == [base]
    message = commit.split("\n\n", 1)[1]
    assert message.splitlines()[0] == "factory: claim demo-t01 [skip ci]"
    trailers = dict(l.split(": ", 1) for l in message.splitlines()[2:] if ": " in l)
    assert trailers["Factory-Board"] == claims.board_id(home)
    assert trailers["Factory-Host"]
    assert seen["checkout"] == before                          # no ref, index or file of the checkout moved

    # The push that claims is leased on the branch not existing.
    assert any(p[0] == "push" and LEASE + ":" in p for p in pushes())

    # Before the first agent ran, the task's PR was already open as a draft holding the claim block.
    draft = seen["draft"]
    assert draft["url"] == "https://github.test/pr/1" and draft["isDraft"] is True
    assert draft["base"] == "main" and draft["state"] == "OPEN"
    assert draft["title"] == "demo-t01: Add the greeting module"   # a PR titled without a summary
    assert re.fullmatch(r"<!-- factory-claim \{.*\} -->", draft["body"].splitlines()[0])
    block = claims.parse(draft["body"])
    assert set(block) == {"board", "host", "kind", "since", "heartbeat"}
    assert block["board"] == claims.board_id(home)
    assert block["host"] == trailers["Factory-Host"]
    assert block["kind"] == "build"
    assert re.fullmatch(ISO, block["since"]) and re.fullmatch(ISO, block["heartbeat"])
    assert draft["body"].splitlines()[1] == (f"The factory is building this task on {block['host']} "
                                             f"since {block['since'][11:16]} UTC. This draft becomes "
                                             f"ready for review when its gates pass.")
    assert len(draft["body"].splitlines()) == 2                 # a fresh build's body is the block alone
    assert claims.parse("## What changed\n- nothing yet") is None


def test_a_leftover_branch_is_claimed_over(factory_repo, home, fake_gh, monkeypatch, tmp_path):
    # A branch left over from a closed PR or a board reset: on origin, with no open PR and no
    # recent claim commit at its head. A fresh build replaced such a branch before, so this run
    # claims over it, its push leased on the leftover's head.
    leftover = git(factory_repo, "rev-parse", "origin/main")
    git(factory_repo, "push", "-q", "origin", f"{leftover}:refs/heads/factory/demo-t01")
    pushes = _traced_pushes(monkeypatch, tmp_path)
    _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))

    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0

    row = open_db(home).task("demo-t01")
    assert row["status"] == "pr_open" and row["pr_url"] == "https://github.test/pr/1"
    assert any(f"{LEASE}:{leftover}" in p for p in pushes())
    assert git(factory_repo, "ls-remote", "origin", BRANCH).split()[0] == row["candidate_sha"]


def test_a_stale_claim_commit_with_no_pr_is_a_leftover(factory_repo, home, fake_gh, monkeypatch, tmp_path):
    # A claim commit at the head, but committed an hour ago, with no open PR: past the 1800-second
    # window a claim is no one's claim, so the branch is a leftover like any other and this run
    # claims over it, its push leased on the stale commit.
    import datetime as dt

    base = git(factory_repo, "rev-parse", "origin/main")
    an_hour_ago = int((dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=1)).timestamp())
    monkeypatch.setenv("GIT_COMMITTER_DATE", f"{an_hour_ago} +0000")
    monkeypatch.setenv("GIT_AUTHOR_DATE", f"{an_hour_ago} +0000")
    stale = git(factory_repo, "commit-tree", "origin/main^{tree}", "-p", base,
                "-m", "factory: claim demo-t01 [skip ci]\n\nFactory-Board: 9a1c0ffee11e\n"
                      "Factory-Host: devbox-b")
    monkeypatch.delenv("GIT_COMMITTER_DATE", raising=False)
    monkeypatch.delenv("GIT_AUTHOR_DATE", raising=False)
    git(factory_repo, "push", "-q", "origin", f"{stale}:refs/heads/factory/demo-t01")
    pushes = _traced_pushes(monkeypatch, tmp_path)
    _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))

    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0

    row = open_db(home).task("demo-t01")
    assert row["status"] == "pr_open" and row["pr_url"] == "https://github.test/pr/1"
    assert any(f"{LEASE}:{stale}" in p for p in pushes())       # claimed over, leased on the stale commit
    assert git(factory_repo, "ls-remote", "origin", BRANCH).split()[0] == row["candidate_sha"]


def test_a_run_that_loses_the_claim_builds_nothing_and_exits_75(factory_repo, home, fake_gh, monkeypatch,
                                                                capsys):
    # Another board holds the claim: the branch is on origin with an open draft PR carrying its
    # claim block. The racing run's claim push is refused, so it builds nothing and reports.
    git(factory_repo, "push", "-q", "origin", "main:refs/heads/factory/demo-t01")
    holder = "https://github.test/pr/7"
    _say(fake_gh, prs={"factory/demo-t01": {"url": holder, "state": "OPEN", "base": "main", "isDraft": True,
                                            "title": "demo-t01: Add the greeting module", "body": _block()}})
    calls = _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 75

    row = open_db(home).task("demo-t01")
    assert row["status"] == "queued"                          # the task is exactly as it was
    assert row["note"] == f"claimed by devbox-a since 09:05 UTC: {holder}"
    assert calls == []                                        # no agent ran
    assert not (home / "worktrees/demo-t01").exists()          # nothing was built
    assert row["note"] in capsys.readouterr().err              # the note is printed to stderr
    assert git(factory_repo, "ls-remote", "origin", BRANCH).split()[0] == \
        git(factory_repo, "rev-parse", "origin/main")          # the holder's branch is untouched

    # An open PR without a claim block is someone's open PR, not a claim.
    _say(fake_gh, prs={"factory/demo-t01": {"url": holder, "state": "OPEN", "base": "main", "isDraft": True,
                                            "title": "demo-t01: Add the greeting module",
                                            "body": "## What changed\n- someone else's work"}})
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 75
    row = open_db(home).task("demo-t01")
    assert row["status"] == "queued"
    assert row["note"] == f"factory/demo-t01 already has an open PR: {holder}"

    # A branch that appeared on origin with no PR at all was just created there.
    state = _state(fake_gh)
    state["prs"] = {}
    fake_gh.write_text(json.dumps(state))
    git(factory_repo, "push", "-q", "origin", "--delete", "refs/heads/factory/demo-t01")
    fresh = git(factory_repo, "commit-tree", "origin/main^{tree}", "-p",
                git(factory_repo, "rev-parse", "origin/main"),
                "-m", "factory: claim demo-t01 [skip ci]\n\nFactory-Board: 3f9c1a7e02bd\n"
                      "Factory-Host: devbox-a")
    git(factory_repo, "push", "-q", "origin", f"{fresh}:refs/heads/factory/demo-t01")
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 75
    row = open_db(home).task("demo-t01")
    assert row["status"] == "queued"
    assert row["note"] == "claimed: factory/demo-t01 was just created on origin"
    assert calls == []                                         # still no agent ever ran


def test_a_claim_push_the_origin_refuses_fails_the_run(factory_repo, home, tmp_path, monkeypatch, capsys):
    # Not the branch existing: origin itself refuses the push (a frozen remote), so no claim can be
    # made and the run fails before any agent runs, naming the push's message.
    hook = tmp_path / "origin.git" / "hooks" / "pre-receive"
    hook.write_text('#!/bin/sh\necho "the origin is frozen" >&2\nexit 1\n')
    hook.chmod(0o755)
    calls = _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 1

    out = capsys.readouterr()
    said = out.out + out.err
    assert "can't push the claim:" in said and "the origin is frozen" in said
    assert calls == []                                          # no agent ran
    assert not (home / "worktrees/demo-t01").exists()           # nothing was built
    assert git(factory_repo, "ls-remote", "origin", BRANCH) == ""   # no branch was made


def test_the_claimed_draft_becomes_the_tasks_pr(factory_repo, home, fake_gh, monkeypatch, tmp_path):
    seen = _watch_the_claim(monkeypatch, factory_repo)
    pushes = _traced_pushes(monkeypatch, tmp_path)
    _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0

    row = open_db(home).task("demo-t01")
    candidate = row["candidate_sha"]
    assert row["status"] == "pr_open" and row["pr_url"] == "https://github.test/pr/1"

    # The candidate is pushed over the claim commit, leased on it, so the claim commit is never
    # one of the PR's commits.
    assert seen["claim"] not in git(factory_repo, "rev-list", f"{row['base_sha']}..{candidate}").split()
    assert git(factory_repo, "rev-parse", f"{candidate}^") == row["base_sha"]
    assert any(f"{LEASE}:{seen['claim']}" in p for p in pushes())

    # The draft became the PR: the verifier's title and body set through the REST API, and it is
    # ready for review through GraphQL.
    pr = _state(fake_gh)["prs"]["factory/demo-t01"]
    assert pr["title"] == "demo-t01: Adds the greeting"
    assert pr["isDraft"] is False
    assert "## What changed" in pr["body"] and "VERDICT: APPROVE" in pr["body"]
    calls = _state(fake_gh)["calls"]
    assert any(c[:3] == ["api", "-X", "PATCH"] and "/pulls/1" in " ".join(c)
               and "title=demo-t01: Adds the greeting" in c for c in calls)
    assert any(c[:2] == ["api", "graphql"] and "markPullRequestReadyForReview" in " ".join(c)
               for c in calls)


def test_a_repository_without_drafts_runs_unclaimed(factory_repo, home, fake_gh, monkeypatch, capsys,
                                                    tmp_path):
    _say(fake_gh, refuse_draft_prs="Draft pull requests are not supported in this repository.")
    pushes = _traced_pushes(monkeypatch, tmp_path)
    _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0

    out = capsys.readouterr()
    assert ("warning: GitHub refused a draft PR (Draft pull requests are not supported in this repository.); "
            "running without a claim") in out.out + out.err
    row = open_db(home).task("demo-t01")
    assert row["status"] == "pr_open" and row["pr_url"] == "https://github.test/pr/1"
    # The claim branch is deleted by a push leased on the claim commit, and the run opens its PR
    # as today: never a draft.
    assert any(f"{LEASE}:{_claim_sha(pushes)}" in p for p in pushes())
    pr = _state(fake_gh)["prs"]["factory/demo-t01"]
    assert pr["isDraft"] is False and pr["title"] == "demo-t01: Adds the greeting"
    assert git(factory_repo, "ls-remote", "origin", BRANCH).split()[0] == row["candidate_sha"]


def test_a_draft_that_fails_to_open_for_another_reason_fails_the_run(factory_repo, home, fake_gh,
                                                                     monkeypatch, capsys, tmp_path):
    _say(fake_gh, refuse_draft_prs="gh: Not Found (HTTP 404)")
    pushes = _traced_pushes(monkeypatch, tmp_path)
    calls = _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 1

    out = capsys.readouterr()
    assert "can't open the claim draft: gh: Not Found (HTTP 404)" in out.out + out.err
    assert calls == []                                         # no agent ran
    assert not (home / "worktrees/demo-t01").exists()
    assert any(f"{LEASE}:{_claim_sha(pushes)}" in p for p in pushes())   # the branch deleted the same way
    assert git(factory_repo, "ls-remote", "origin", BRANCH) == ""   # the claim branch is deleted, leased


def test_a_no_pr_run_takes_no_claim(factory_repo, home, fake_gh, monkeypatch):
    """devbox-t07, unchanged by devbox-t08: a `--no-pr` run claims nothing and makes no gh call at
    all. (A `--force` run on a task whose PR is open now claims that PR, as
    test_a_forced_rebuild_claims_the_open_pr covers.)"""
    _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0
    assert open_db(home).task("demo-t01")["pr_url"] == "https://github.test/pr/1"

    # A --no-pr run takes no claim, and makes no gh call at all.
    before = len(_state(fake_gh)["calls"])
    _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, "--force", "--no-pr", *SANDBOX]) == 0
    assert _state(fake_gh)["calls"][before:] == []
    assert open_db(home).task("demo-t01")["note"] == "gates passed; --no-pr"


# ------------------------------------------- reworks claim the open PR they rebuild (devbox-t08)


def test_a_ci_rework_claims_its_pr_as_a_draft_first(factory_repo, home, fake_gh, monkeypatch, tmp_path):
    """devbox-t08: before its worktree is created or any agent runs, a CI rework claims its open PR:
    an empty claim commit whose parent is the PR's head, pushed leased on that head, and the PR
    turned into a draft whose body starts with a `ci` claim block above the body it already had
    (devbox.md#reworks, #the-claim-block)."""
    _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0
    db = open_db(home)
    old = db.task("demo-t01")["candidate_sha"]
    body_before = _state(fake_gh)["prs"]["factory/demo-t01"]["body"]
    _ci_says(fake_gh, "factory/demo-t01", old, FMT, logs={"22": FMT_LOG})
    assert main(["status", "--refresh"]) == 0
    assert db.task("demo-t01")["status"] == "ci_failed"

    pushes = _traced_pushes(monkeypatch, tmp_path)
    plays = scripts(review_verdicts=["APPROVE"])
    plays["BUILDER"] = [call("write_file", path="src/greet.txt", content="hello, world\n"),
                        AIMessage("Fixed the greeting CI expects.\nRESULT: DONE")]
    calls = _use_model(monkeypatch, plays)
    seen = _watch_the_rework_claim(monkeypatch, factory_repo, fake_gh, calls)
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0

    # The claim commit: empty, its parent the PR's head the task's candidate names, with the claim
    # message and trailers a fresh claim's commit carries.
    claim = seen["head"]
    assert claim != old and git(factory_repo, "rev-parse", f"{claim}^") == old
    assert git(factory_repo, "rev-parse", f"{claim}^{{tree}}") == git(factory_repo, "rev-parse", f"{old}^{{tree}}")
    message = git(factory_repo, "log", "-1", "--format=%B", claim)
    assert message.splitlines()[0] == "factory: claim demo-t01 [skip ci]"
    assert f"Factory-Board: {claims.board_id(home)}" in message and "Factory-Host: " in message
    # It was pushed leased on the head the PR had, and nothing else was pushed before the rework's
    # own candidate, leased on the claim commit.
    new = db.task("demo-t01")["candidate_sha"]
    assert _claimed_pushes(pushes) == [(claim, old), (new, claim)]
    # By the time the worktree was created no agent had run, and the PR was already a draft whose
    # body started with a `ci` claim block above its unchanged body.
    assert seen["calls"] == [] and seen["base"] == old
    pr = seen["pr"]
    assert pr["state"] == "OPEN" and pr["isDraft"] is True
    block = claims.parse(pr["body"].splitlines()[0])
    assert block and block["kind"] == "ci" and block["board"] == claims.board_id(home) and block["host"]
    assert pr["body"] != body_before and pr["body"].endswith(body_before)
    assert any(c[:2] == ["api", "graphql"] and "convertPullRequestToDraft" in " ".join(c)
               for c in _state(fake_gh)["calls"])
    # And the rework built from the head as it was, never from the claim: its candidate sits on the
    # old head, so the claim commit is not one of the PR's commits.
    assert new != old and git(factory_repo, "rev-parse", f"{new}^") == old
    assert claim not in git(factory_repo, "rev-list", f"{old}..{new}").splitlines()


def test_a_rework_that_loses_the_claim_changes_nothing(factory_repo, home, fake_gh, monkeypatch, capsys,
                                                       tmp_path):
    """devbox-t08: a rework whose claim push is rejected creates no worktree, runs no agent, and
    leaves the PR, the task's status and its candidate exactly as they were. It notes the board that
    holds the PR, or where its head moved to, prints the note and exits 75 (devbox.md#the-lock)."""
    _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0
    db = open_db(home)
    old = db.task("demo-t01")["candidate_sha"]
    _ci_says(fake_gh, "factory/demo-t01", old, FMT, logs={"22": FMT_LOG})
    assert main(["status", "--refresh"]) == 0
    body_before = _state(fake_gh)["prs"]["factory/demo-t01"]["body"]

    # Another board claims the PR first: its own empty claim commit on the same head, and its claim
    # block above the body in a draft PR.
    foreign = git(factory_repo, "commit-tree", f"{old}^{{tree}}", "-p", old, "-m",
                  "factory: claim demo-t01 [skip ci]\n\nFactory-Board: 0123456789ab\nFactory-Host: devbox-b")
    git(factory_repo, "push", "-q", "origin", f"{foreign}:{BRANCH}")
    state = json.loads(fake_gh.read_text())
    state["prs"]["factory/demo-t01"].update(
        isDraft=True, body=_block(host="devbox-b", board="0123456789ab") + "\n" + body_before)
    fake_gh.write_text(json.dumps(state))
    held = dict(state["prs"]["factory/demo-t01"])

    pushes = _traced_pushes(monkeypatch, tmp_path)
    plays = scripts(review_verdicts=["APPROVE"])
    calls = _use_model(monkeypatch, plays)
    seen = _watch_the_rework_claim(monkeypatch, factory_repo, fake_gh, calls)
    capsys.readouterr()
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 75

    row = db.task("demo-t01")
    note = "claimed by devbox-b since 09:05 UTC: https://github.test/pr/1"
    assert row["status"] == "ci_failed" and row["candidate_sha"] == old
    assert row["pr_url"] == "https://github.test/pr/1" and row["note"] == note
    assert note in capsys.readouterr().err
    assert calls == [] and seen == {}                # no agent ran; no worktree was created
    assert [head for _, head in _claimed_pushes(pushes)] == [old]   # its claim was leased on the PR's head
    # The PR and the branch are exactly as the other board left them.
    assert _state(fake_gh)["prs"]["factory/demo-t01"] == held
    assert git(factory_repo, "ls-remote", "origin", BRANCH).split()[0] == foreign

    # A human pushes a new head instead — no claim block in the body explains it, so the note names
    # the head the PR moved to.
    moved = git(factory_repo, "commit-tree", f"{foreign}^{{tree}}", "-p", foreign, "-m", "a human's fix")
    git(factory_repo, "push", "-q", "origin", f"{moved}:{BRANCH}")
    state = json.loads(fake_gh.read_text())
    state["prs"]["factory/demo-t01"].update(isDraft=False, body=body_before)
    fake_gh.write_text(json.dumps(state))
    held = dict(state["prs"]["factory/demo-t01"])
    capsys.readouterr()
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 75

    row = db.task("demo-t01")
    note = row["note"]
    assert row["status"] == "ci_failed" and row["candidate_sha"] == old and row["pr_url"] == "https://github.test/pr/1"
    assert note.startswith("its PR moved: head is now ")
    tail = note[len("its PR moved: head is now "):]
    assert tail and moved.startswith(tail.split()[0]) and len(tail.split()[0]) >= 7
    assert note in capsys.readouterr().err
    assert calls == [] and seen == {}
    assert [head for _, head in _claimed_pushes(pushes)] == [old, old]  # both attempts leased on the head
    assert _state(fake_gh)["prs"]["factory/demo-t01"] == held
    assert git(factory_repo, "ls-remote", "origin", BRANCH).split()[0] == moved


def test_a_pushed_rework_replaces_the_claim_commit_and_is_ready(factory_repo, home, fake_gh, monkeypatch,
                                                                tmp_path):
    """devbox-t08: a pushed rework never leaves the claim commit in its PR. It builds from the head as
    it was, pushes leased on the claim commit, and the PR is ready for review again with its new
    body and the comment a rework posts today (devbox.md#reworks)."""
    _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0
    db = open_db(home)
    old = db.task("demo-t01")["candidate_sha"]
    new_main = _push_to_main(factory_repo, "src/greet.txt", "hi there\n", "other work (#7)")
    _github_says(fake_gh, "factory/demo-t01", mergeable="CONFLICTING")
    assert main(["status", "--refresh"]) == 0
    assert db.task("demo-t01")["status"] == "conflict"

    pushes = _traced_pushes(monkeypatch, tmp_path)
    plays = scripts(review_verdicts=["APPROVE"])
    plays["BUILDER"] = [call("read_file", path="src/greet.txt"),
                        call("write_file", path="src/greet.txt", content="hi there\nhello\n"),
                        AIMessage("Kept main's line and re-applied the greeting.\nRESULT: DONE")]
    calls = _use_model(monkeypatch, plays)
    seen = _watch_the_rework_claim(monkeypatch, factory_repo, fake_gh, calls)
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0

    # The conflict resolution claimed its PR like any rework, with a `resolve` block on a draft.
    claim = seen["head"]
    block = claims.parse(seen["pr"]["body"].splitlines()[0])
    assert block and block["kind"] == "resolve" and seen["pr"]["isDraft"] is True
    assert _claimed_pushes(pushes)[0] == (claim, old)            # the claim, leased on the PR's head

    # The rework built from the head as it was and pushed over the claim, leased on the claim commit,
    # so the PR's commits hold no claim commit.
    row = db.task("demo-t01")
    new = row["candidate_sha"]
    assert row["status"] == "pr_open" and row["pr_url"] == "https://github.test/pr/1"
    assert _claimed_pushes(pushes) == [(claim, old), (new, claim)]
    assert git(factory_repo, "rev-parse", f"{new}^") == new_main
    assert claim not in git(factory_repo, "rev-list", f"{new_main}..{new}").splitlines()
    assert git(factory_repo, "ls-remote", "origin", BRANCH).split()[0] == new

    # The PR is ready for review again, its body the new body without the claim block, and the
    # comment a rework posts today is posted.
    gh = _state(fake_gh)
    pr = gh["prs"]["factory/demo-t01"]
    assert pr["isDraft"] is False and "<!-- factory-claim" not in pr["body"]
    assert "**Conflicts resolved**" in pr["body"] and f"Candidate `{new}`" in pr["body"]
    comment = [c for c in gh["calls"] if c[0] == "api" and c[1].endswith("/issues/1/comments")][-1]
    assert f"Candidate {old[:12]} → {new[:12]}" in comment[-1] and "resolved conflicts in `src/greet.txt`" in comment[-1]
    assert sum(c[:2] == ["pr", "create"] for c in gh["calls"]) == 1


def test_an_answered_review_puts_the_old_head_back(factory_repo, home, fake_gh, monkeypatch, tmp_path):
    """devbox-t08: a review answered without a change claims the PR like any rework (a `human_review`
    block on a draft), then puts the PR's old head back, leased on the claim commit: the body is back
    without the claim block, the PR is ready for review again, and the answer is posted as today
    (devbox.md#reworks)."""
    _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0
    db = open_db(home)
    old = db.task("demo-t01")["candidate_sha"]
    body_before = _state(fake_gh)["prs"]["factory/demo-t01"]["body"]
    _reviews_say(fake_gh, "factory/demo-t01", old, _review(1, "alice", "CHANGES_REQUESTED", "Is this really needed?"))
    assert main(["status", "--refresh"]) == 0
    assert db.task("demo-t01")["status"] == "changes_requested"

    pushes = _traced_pushes(monkeypatch, tmp_path)
    plays = scripts(review_verdicts=["APPROVE"])
    plays["BUILDER"] = [AIMessage("No change needed: the greeting is already correct as shipped.\nRESULT: DONE")]
    calls = _use_model(monkeypatch, plays)
    seen = _watch_the_rework_claim(monkeypatch, factory_repo, fake_gh, calls)
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0

    # The run claimed like any rework — on the PR's head — and the answer pushed the old head back
    # over the claim commit, leased on the claim commit.
    claim = seen["head"]
    assert [head for _, head in _claimed_pushes(pushes)] == [old, claim]
    assert git(factory_repo, "ls-remote", "origin", BRANCH).split()[0] == old
    # The PR is exactly as it was: ready, its body without the claim block, the answer as the comment.
    gh = _state(fake_gh)
    pr = gh["prs"]["factory/demo-t01"]
    assert pr["isDraft"] is False and pr["body"] == body_before
    comment = [c for c in gh["calls"] if c[0] == "api" and c[1].endswith("/issues/1/comments")][-1]
    assert comment[-1] == "body=No change needed: the greeting is already correct as shipped."
    row = db.task("demo-t01")
    assert row["status"] == "pr_open" and row["candidate_sha"] == old and row["reviews_addressed"] == 1


def test_a_forced_rebuild_claims_the_open_pr(factory_repo, home, fake_gh, monkeypatch, tmp_path):
    """devbox-t08: `--force` on a task whose PR is open claims that PR first — an empty claim commit on
    its head, pushed leased on that head, a draft with a `build` claim block above the unchanged body
    — and the rebuild replaces the claim, so the same PR is ready again with the new body (devbox.md#reworks)."""
    _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0
    db = open_db(home)
    old = db.task("demo-t01")["candidate_sha"]
    trunk = git(factory_repo, "rev-parse", "origin/main")
    body_before = _state(fake_gh)["prs"]["factory/demo-t01"]["body"]

    pushes = _traced_pushes(monkeypatch, tmp_path)
    plays = scripts(review_verdicts=["APPROVE"])
    calls = _use_model(monkeypatch, plays)
    seen = _watch_the_rework_claim(monkeypatch, factory_repo, fake_gh, calls)
    assert main(["run", "demo-t01", "--skip-gates", SKIP, "--force", *SANDBOX]) == 0

    # The claim: an empty commit on the PR's head, pushed leased on that head, before any agent ran.
    claim = seen["head"]
    assert claim != old and git(factory_repo, "rev-parse", f"{claim}^") == old
    assert seen["calls"] == [] and seen["base"] == trunk        # the rebuild builds on the trunk, never the claim
    # The PR was a draft carrying a `build` claim block above the body it already had.
    pr = seen["pr"]
    assert pr["isDraft"] is True
    block = claims.parse(pr["body"].splitlines()[0])
    assert block and block["kind"] == "build" and block["board"] == claims.board_id(home)
    assert pr["body"] != body_before and pr["body"].endswith(body_before)
    # The rebuild replaces the claim: its push is leased on the claim commit, the new head is off the
    # trunk, and the PR is ready again with the new body — the same PR, no new one.
    row = db.task("demo-t01")
    new = row["candidate_sha"]
    assert row["status"] == "pr_open" and row["pr_url"] == "https://github.test/pr/1"
    assert _claimed_pushes(pushes) == [(claim, old), (new, claim)]
    assert git(factory_repo, "rev-parse", f"{new}^") == trunk
    assert claim not in git(factory_repo, "rev-list", f"{trunk}..{new}").splitlines()
    gh = _state(fake_gh)
    pr = gh["prs"]["factory/demo-t01"]
    assert pr["isDraft"] is False and "<!-- factory-claim" not in pr["body"] and new in pr["body"]
    assert sum(c[:2] == ["pr", "create"] for c in gh["calls"]) == 1
    assert "PLANNER" in {role for role, _ in calls}            # it really was a fresh rebuild


def test_a_rework_on_a_repository_without_drafts_runs_as_today(factory_repo, home, fake_gh, monkeypatch,
                                                              capsys, tmp_path):
    """devbox-t08: a repository that allows no draft PRs refuses the conversion, so the run puts the
    PR's old head back — leased on the claim commit — prints the warning, and reworks as today
    (devbox.md#reworks)."""
    _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0
    db = open_db(home)
    old = db.task("demo-t01")["candidate_sha"]
    _ci_says(fake_gh, "factory/demo-t01", old, FMT, logs={"22": FMT_LOG})
    assert main(["status", "--refresh"]) == 0
    assert db.task("demo-t01")["status"] == "ci_failed"

    # GitHub refuses to turn the PR into a draft, with the message a closed repository gives.
    refusal = "Draft pull requests are not supported in this repository."
    real_run, real_output = subprocess.run, subprocess.check_output

    def refuses(args):
        return isinstance(args, (list, tuple)) and "convertPullRequestToDraft" in " ".join(str(x) for x in args)

    def refusing_run(args, *rest, **kw):
        if refuses(args):
            return subprocess.CompletedProcess(args, 1, stdout="", stderr=refusal)
        return real_run(args, *rest, **kw)

    def refusing_output(args, *rest, **kw):
        if refuses(args):
            raise subprocess.CalledProcessError(1, args, output="", stderr=refusal)
        return real_output(args, *rest, **kw)

    monkeypatch.setattr(subprocess, "run", refusing_run)
    monkeypatch.setattr(subprocess, "check_output", refusing_output)

    pushes = _traced_pushes(monkeypatch, tmp_path)
    plays = scripts(review_verdicts=["APPROVE"])
    plays["BUILDER"] = [call("write_file", path="src/greet.txt", content="hello, world\n"),
                        AIMessage("Fixed the greeting CI expects.\nRESULT: DONE")]
    _use_model(monkeypatch, plays)
    capsys.readouterr()
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0
    out = capsys.readouterr()
    assert f"warning: GitHub refused a draft PR ({refusal}); running without a claim" in out.out + out.err

    # The claim was taken and rolled back — the old head pushed back over the claim commit — and the
    # rework ran as today: its push leased on the old head, the PR never a draft.
    claim = _claim_sha(pushes)
    row = db.task("demo-t01")
    new = row["candidate_sha"]
    assert row["status"] == "pr_open"
    assert [head for _, head in _claimed_pushes(pushes)] == [old, claim, old]
    assert git(factory_repo, "rev-parse", f"{new}^") == old
    assert claim not in git(factory_repo, "rev-list", f"{old}..{new}").splitlines()
    assert git(factory_repo, "ls-remote", "origin", BRANCH).split()[0] == new
    pr = _state(fake_gh)["prs"]["factory/demo-t01"]
    assert pr["isDraft"] is False and "<!-- factory-claim" not in pr["body"] and "**CI fixed**" in pr["body"]
