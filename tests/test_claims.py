"""Claims: a run tells every board, before any agent runs, that it is working on a task.

The lock is git's own `--force-with-lease`: a push the remote applies only while the branch still
has the value the run expects, so of two racing runs exactly one wins. The record of the claim is
the draft PR it opens, whose body carries the claim block; a run that passes its gates pushes its
candidate over the claim commit and the draft becomes the task's ready PR. A run that loses the
claim builds nothing and exits 75 (devbox.md#claims, #the-lock, #the-claim-block).
"""

import json
import re

from factory import agents, claims
from factory.cli import main
from factory.db import open_db
from conftest import git
from fake_model import ScriptedModel, scripts
from test_pipeline import SANDBOX, SKIP, _use_model, factory_repo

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


def test_no_pr_runs_and_open_prs_take_no_new_claim(factory_repo, home, fake_gh, monkeypatch):
    # A run on a task's open PR (--force on a task whose PR is open) takes no claim: the PR stays
    # the task's PR and no draft is opened, nothing converted, nothing made ready.
    _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0
    assert open_db(home).task("demo-t01")["pr_url"] == "https://github.test/pr/1"
    before = len(_state(fake_gh)["calls"])

    _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, "--force", *SANDBOX]) == 0
    added = _state(fake_gh)["calls"][before:]
    assert not any(c[:2] == ["pr", "create"] for c in added)          # no draft is opened
    assert not any(c[:2] == ["api", "graphql"] for c in added)        # nothing is made ready
    row = open_db(home).task("demo-t01")
    assert row["status"] == "pr_open" and row["pr_url"] == "https://github.test/pr/1"

    # A --no-pr run takes no claim either, and makes no gh call at all.
    before = len(_state(fake_gh)["calls"])
    _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, "--force", "--no-pr", *SANDBOX]) == 0
    assert _state(fake_gh)["calls"][before:] == []
    assert open_db(home).task("demo-t01")["note"] == "gates passed; --no-pr"
