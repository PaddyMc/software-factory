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

import datetime as dt
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

from langchain_core.messages import AIMessage, SystemMessage

from factory import agents, claims
from factory.cli import main
from factory.db import open_db
from conftest import git
from fake_model import ScriptedModel, call, scripts
from test_pipeline import (FMT, FMT_LOG, SANDBOX, SKIP, _ci_says, _github_says, _push_to_main, _review,
                           _reviews_say, _use_model, factory_repo)
from test_stop import BLOCKING_RUN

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
    # claim block, its heartbeat fresh — a live claim, which devbox-t09's take-over leaves alone.
    # The racing run's claim push is refused, so it builds nothing and reports.
    git(factory_repo, "push", "-q", "origin", "main:refs/heads/factory/demo-t01")
    holder = "https://github.test/pr/7"
    live = dt.datetime.now(dt.timezone.utc).isoformat()
    _say(fake_gh, prs={"factory/demo-t01": {"url": holder, "state": "OPEN", "base": "main", "isDraft": True,
                                            "title": "demo-t01: Add the greeting module",
                                            "body": _block(since=live)}})
    calls = _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 75

    row = open_db(home).task("demo-t01")
    assert row["status"] == "queued"                          # the task is exactly as it was
    assert row["note"] == f"claimed by devbox-a since {live[11:16]} UTC: {holder}"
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
    # block above the body in a draft PR — its heartbeat fresh, so the claim is live and
    # devbox-t09's take-over leaves it alone.
    foreign = git(factory_repo, "commit-tree", f"{old}^{{tree}}", "-p", old, "-m",
                  "factory: claim demo-t01 [skip ci]\n\nFactory-Board: 0123456789ab\nFactory-Host: devbox-b")
    git(factory_repo, "push", "-q", "origin", f"{foreign}:{BRANCH}")
    live = dt.datetime.now(dt.timezone.utc).isoformat()
    state = json.loads(fake_gh.read_text())
    state["prs"]["factory/demo-t01"].update(
        isDraft=True, body=_block(host="devbox-b", board="0123456789ab", since=live) + "\n" + body_before)
    fake_gh.write_text(json.dumps(state))
    held = dict(state["prs"]["factory/demo-t01"])

    pushes = _traced_pushes(monkeypatch, tmp_path)
    plays = scripts(review_verdicts=["APPROVE"])
    calls = _use_model(monkeypatch, plays)
    seen = _watch_the_rework_claim(monkeypatch, factory_repo, fake_gh, calls)
    capsys.readouterr()
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 75

    row = db.task("demo-t01")
    note = f"claimed by devbox-b since {live[11:16]} UTC: https://github.test/pr/1"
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


# ------------------------ a claim ends with its run, and can be taken over (devbox-t09)

HOST = socket.gethostname()      # the host every claim this machine makes names
FAILED_BLOCK = r"<!-- factory-claim-failed (\{.*\}) -->"    # the marker a failed run leaves behind

# One board's `factory run`, as a child process, for the two-board race over one stale claim. It
# logs every gh call it makes to a file of its own — the two boards share one fake gh, whose state
# file can lose a record when both write at once — and waits for the barrier so both start together.
RACING_RUN = '''\\
import json, os, shutil, subprocess, sys, time
sys.path.insert(0, {tests!r})
from factory import agents
agents.PROVIDER_KEYS["fake"] = "FAKE_API_KEY"
from fake_model import ScriptedModel, scripts
agents.build_model = lambda spec: ScriptedModel(plays=scripts(review_verdicts=["APPROVE"]))
from factory.cli import main
real_run, real_output = subprocess.run, subprocess.check_output
mine = []
def logged(kind):
    def call(args, *rest, **kw):
        if isinstance(args, (list, tuple)) and args[:1] == ["gh"]:
            mine.append([str(x) for x in args[1:]])
        return kind(args, *rest, **kw)
    return call
subprocess.run, subprocess.check_output = logged(real_run), logged(real_output)
end = time.monotonic() + 120
while not os.path.exists({barrier!r}) and time.monotonic() < end:
    time.sleep(0.02)
code = main(["run", {task!r}, "--skip-gates", {skip!r}]
            + ([] if shutil.which("bwrap") else ["--no-sandbox"]))
open({log!r}, "w").write(json.dumps(mine))
sys.exit(code)
'''


def _failed_block(body):
    """The keys of the failed-claim marker that replaces a claim block's first line, or None."""
    m = re.fullmatch(FAILED_BLOCK, body.splitlines()[0] if body else "")
    try:
        return json.loads(m.group(1)) if m else None
    except json.JSONDecodeError:
        return None


def _fields(call):
    """The -f fields of a recorded gh api call, exactly as the fake gh applies them."""
    out = {}
    for i, arg in enumerate(call):
        if arg == "-f" and i + 1 < len(call) and "=" in call[i + 1]:
            key, _, value = call[i + 1].partition("=")
            out[key] = value
    return out


def _patched_claim_blocks(calls):
    """The claim blocks a run rewrote on its PR through `gh api -X PATCH`, in the order it sent
    them: a heartbeat's rewrites, a take-over's, and nothing else (a PR body carries no block)."""
    out = []
    for c in calls:
        if c[:3] == ["api", "-X", "PATCH"] and len(c) > 3 and "/pulls/" in c[3]:
            block = claims.parse(_fields(c).get("body", ""))
            if block:
                out.append(block)
    return out


def _heartbeat_call(args):
    """A gh api -X PATCH that rewrites a claim block's body: what the heartbeat timer sends."""
    return (isinstance(args, (list, tuple)) and args[:1] == ["gh"] and "api" in args
            and "PATCH" in args
            and any(a == "-f" and i + 1 < len(args)
                    and str(args[i + 1]).startswith("body=<!-- factory-claim ")
                    for i, a in enumerate(args)))


def _trace_pushes(trace):
    """Every git push a child process made, from the GIT_TRACE file the test gave it."""
    if not trace.exists():
        return []
    return [line.split("trace: built-in: git ", 1)[1].split()
            for line in trace.read_text().splitlines() if "trace: built-in: git push" in line]


def _watch_the_claimed_draft(monkeypatch, repo, fake_gh):
    """The claim commit and the draft PR, recorded when the run creates its worktree: by then the
    whole claim is in place (devbox-t07 proves the draft exists before any agent runs)."""
    from factory import pipeline
    seen = {}
    real = pipeline.create_worktree

    def spy(root, home, task_id, base_ref, merge=()):
        if "claim" not in seen:
            seen["claim"] = git(repo, "ls-remote", "origin", BRANCH).split()[0]
            seen["draft"] = _state(fake_gh)["prs"]["factory/demo-t01"]
        return real(root, home, task_id, base_ref, merge)

    monkeypatch.setattr(pipeline, "create_worktree", spy)
    return seen


def _plant_claim_commit(repo, parent, task_id, board, host):
    """A claim commit like a run's own: an empty commit on parent, with the claim message."""
    return git(repo, "commit-tree", f"{parent}^{{tree}}", "-p", parent, "-m",
               f"factory: claim {task_id} [skip ci]\n\nFactory-Board: {board}\nFactory-Host: {host}")


def _spawn_run(repo, tmp_path, name, script=BLOCKING_RUN, **extra):
    """A `factory run` child on this board: its git pushes traced to a file of its own, its output
    captured, in its own session so a signal reaches it alone."""
    out, trace = tmp_path / f"{name}.out", tmp_path / f"{name}.trace"
    proc = subprocess.Popen([sys.executable, "-c", script], cwd=repo,
                             env={**os.environ, "GIT_TRACE": str(trace), **extra},
                             stdin=subprocess.DEVNULL, stdout=out.open("w"), stderr=subprocess.STDOUT,
                             start_new_session=True)
    return proc, out, trace


def _reap(proc):
    if proc.poll() is None:
        proc.kill()
    proc.wait()


def _wait_for_the_claim(home, fake_gh, repo, child, out, task_id="demo-t01", timeout=90.0):
    """Wait until the child holds the claim — its row running under its pid, the branch's head its
    claim commit, and its draft open with a claim block — then return the claim and the draft."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        row = open_db(home).task(task_id)
        if row and row["status"] == "planning" and row["pid"] == child.pid:
            draft = _state(fake_gh)["prs"].get(f"factory/{task_id}", {})
            if draft.get("isDraft") and claims.parse(draft.get("body", "")):
                claim = git(repo, "ls-remote", "origin", f"refs/heads/factory/{task_id}").split()[0]
                return claim, draft
        assert child.poll() is None, f"the child died:\n{out.read_text()}"
        time.sleep(0.05)
    raise AssertionError(f"the child never claimed its draft:\n{out.read_text()}")


def _assert_the_draft_was_closed(home, fake_gh, repo, claim, note, before, trace, task_id="demo-t01"):
    """What a fresh build's run leaves behind when it ends failed or stopped (devbox.md#ending-a-
    claim): the draft closed through the REST API with state closed, the claim block's first line
    replaced by the failed-claim marker, the failure comment posted, and the branch deleted by a
    push leased on the claim commit."""
    gh = _state(fake_gh)
    pr = gh["prs"][f"factory/{task_id}"]
    assert pr["state"] == "CLOSED"
    assert any(c[:3] == ["api", "-X", "PATCH"] and len(c) > 3 and f"/pulls/" in c[3]
               and _fields(c).get("state", "").lower() == "closed" for c in gh["calls"])
    failed = _failed_block(pr["body"])
    assert failed is not None and failed.keys() == {"board", "host", "at"}
    assert failed["board"] == claims.board_id(home)
    assert failed["host"] == claims.parse(before)["host"] == HOST
    assert re.fullmatch(ISO, failed["at"])
    assert pr["body"].splitlines()[1:] == before.splitlines()[1:]   # only the block's first line moved
    assert any(c["body"] == f"The factory's run on {HOST} failed: {note}"
               for c in pr.get("issue_comments", []))
    assert git(repo, "ls-remote", "origin", f"refs/heads/factory/{task_id}") == ""
    pushes = _trace_pushes(trace)
    assert any(f":refs/heads/factory/{task_id}" in p for p in pushes
               if f"--force-with-lease=refs/heads/factory/{task_id}:{claim}" in p)


def test_a_failed_fresh_build_closes_its_draft_and_deletes_its_branch(factory_repo, home, fake_gh,
                                                                      monkeypatch, tmp_path):
    """devbox-t09: a claimed fresh build that ends failed closes its draft through `gh api -X
    PATCH` with state closed, replaces the claim block's first line with a `factory-claim-failed`
    marker naming its board, its host and the time, posts `The factory's run on HOST failed: NOTE`
    — NOTE the first line of the task's note — and deletes its branch with a push leased on the
    claim commit (devbox.md#ending-a-claim)."""
    seen = _watch_the_claimed_draft(monkeypatch, factory_repo, fake_gh)
    pushes = _traced_pushes(monkeypatch, tmp_path)
    plays = scripts(review_verdicts=["APPROVE"])
    plays["BUILDER"] = [AIMessage("Could not fix the greeting.\nRESULT: BLOCKED")]
    _use_model(monkeypatch, plays)
    assert main(["run", "demo-t01", "--skip-gates", SKIP, "--max-attempts", "1", *SANDBOX]) == 1

    row = open_db(home).task("demo-t01")
    assert row["status"] == "failed" and row["note"]
    _assert_the_draft_was_closed(home, fake_gh, factory_repo, seen["claim"], row["note"].splitlines()[0],
                                 seen["draft"]["body"], tmp_path / "git-trace.log")
    # The claim push, leased on the branch not existing, is the only push before that deletion.
    assert [head for _, head in _claimed_pushes(pushes)] == ["", seen["claim"]]


def test_a_failed_rework_puts_the_pr_back(factory_repo, home, fake_gh, monkeypatch, tmp_path):
    """devbox-t09: a claimed rework that ends failed pushes the PR's old head back, leased on the
    claim commit, puts the body back without the claim block, marks the PR ready for review and
    posts the same failure comment. The PR stays open, and the task's candidate stays the old head
    (devbox.md#ending-a-claim)."""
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
    plays["BUILDER"] = [AIMessage("Could not fix the greeting.\nRESULT: BLOCKED")]
    _use_model(monkeypatch, plays)
    assert main(["run", "demo-t01", "--skip-gates", SKIP, "--max-attempts", "1", *SANDBOX]) == 1

    row = db.task("demo-t01")
    assert row["status"] == "failed" and row["candidate_sha"] == old
    assert row["pr_url"] == "https://github.test/pr/1" and row["note"]
    note = row["note"].splitlines()[0]
    # The old head is back: the claim was leased on it, and the restore was leased on the claim.
    claim = _claim_sha(pushes)
    assert [head for _, head in _claimed_pushes(pushes)] == [old, claim]
    assert git(factory_repo, "ls-remote", "origin", BRANCH).split()[0] == old
    assert git(factory_repo, "rev-parse", f"{claim}^") == old
    # The PR is ready again, still open, with the body it had before the claim block — and the
    # comment a failed fresh build's draft gets.
    pr = _state(fake_gh)["prs"]["factory/demo-t01"]
    assert pr["state"] == "OPEN" and pr["isDraft"] is False and pr["body"] == body_before
    assert any(c[:2] == ["api", "graphql"] and "markPullRequestReadyForReview" in " ".join(c)
               for c in _state(fake_gh)["calls"])
    assert any(c["body"] == f"The factory's run on {HOST} failed: {note}"
               for c in pr.get("issue_comments", []))


def test_a_stopped_run_ends_its_claim(factory_repo, home, fake_gh, monkeypatch, tmp_path):
    """devbox-t09: a run stopped by `factory stop TASK` — or interrupted with Ctrl-C — ends its
    claim exactly as a failed one does: the draft closed with the failed marker, the failure
    comment, and the branch deleted by a push leased on the claim commit (devbox.md#ending-a-claim)."""
    child, out, trace = _spawn_run(factory_repo, tmp_path, "stopped-a")
    try:
        claim, draft = _wait_for_the_claim(home, fake_gh, factory_repo, child, out)
        assert main(["stop", "demo-t01"]) == 0
        assert child.wait(timeout=20) == 1, out.read_text()      # it ends its claim, then exits
        row = open_db(home).task("demo-t01")
        assert row["status"] == "failed" and row["note"]
        note = row["note"].splitlines()[0]
        assert re.fullmatch(r"stopped by factory stop at \d\d:\d\d UTC; run it again to start over", note)
        _assert_the_draft_was_closed(home, fake_gh, factory_repo, claim, note, draft["body"], trace)

        # The same ending for a run interrupted with Ctrl-C: the task starts over from where the
        # stop left it, and a SIGINT stands in for the terminal's.
        open_db(home).update("demo-t01", status="queued", pr_url=None, candidate_sha=None, note=None)
        child_b, out_b, trace_b = _spawn_run(factory_repo, tmp_path, "stopped-b")
        try:
            claim_b, draft_b = _wait_for_the_claim(home, fake_gh, factory_repo, child_b, out_b)
            os.kill(child_b.pid, signal.SIGINT)
            child_b.wait(timeout=20)          # the run — and its heartbeat timer — end with it
            row = open_db(home).task("demo-t01")
            assert row["status"] == "failed" and row["note"]
            _assert_the_draft_was_closed(home, fake_gh, factory_repo, claim_b, row["note"].splitlines()[0],
                                         draft_b["body"], trace_b)
        finally:
            _reap(child_b)
    finally:
        _reap(child)


def test_the_heartbeat_is_rewritten_every_five_minutes(factory_repo, home, fake_gh, monkeypatch,
                                                        capsys):
    """devbox-t09: while a run holds its claim, a background timer rewrites the claim block's
    heartbeat with the current UTC time at least every claims.HEARTBEAT seconds, through `gh api
    -X PATCH`. A heartbeat that can't reach GitHub is logged and tried again at the next tick, and
    never stops the run; when the run ends the timer stops, and no gh call is made for the claim
    again (devbox.md#heartbeat-and-take-over)."""
    assert claims.HEARTBEAT == 300 and claims.TTL == 1800    # five minutes between beats, half an hour of life
    monkeypatch.setattr(claims, "HEARTBEAT", 0.25)           # a tick every quarter second, not five minutes

    real_run, real_output = subprocess.run, subprocess.check_output
    refused = []

    def refusing_run(args, *rest, **kw):
        if _heartbeat_call(args) and not refused:            # GitHub is down for the first beat
            refused.append(list(args))
            return subprocess.CompletedProcess(args, 1, stdout="", stderr="gh: upstream is gone (HTTP 502)")
        return real_run(args, *rest, **kw)

    def refusing_output(args, *rest, **kw):
        if _heartbeat_call(args) and not refused:
            refused.append(list(args))
            raise subprocess.CalledProcessError(1, args, stderr="gh: upstream is gone (HTTP 502)")
        return real_output(args, *rest, **kw)

    monkeypatch.setattr(subprocess, "run", refusing_run)
    monkeypatch.setattr(subprocess, "check_output", refusing_output)

    class Slow(ScriptedModel):      # the run holds its claim long enough for several ticks
        def _generate(self, messages, **kw):
            time.sleep(0.15)
            return super()._generate(messages, **kw)

    monkeypatch.setattr(agents, "build_model",
                        lambda spec: Slow(plays=scripts(review_verdicts=["APPROVE"])))
    started = dt.datetime.now(dt.timezone.utc)
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0
    finished = dt.datetime.now(dt.timezone.utc)

    # The beat that couldn't reach GitHub didn't stop the run …
    row = open_db(home).task("demo-t01")
    assert row["status"] == "pr_open" and row["pr_url"] == "https://github.test/pr/1"
    assert len(refused) == 1
    # … and the next tick tried again: the rewrites went through gh api -X PATCH to the draft,
    # each with the current UTC time in the heartbeat and the rest of the block untouched.
    beats = _patched_claim_blocks(_state(fake_gh)["calls"])
    assert len(beats) >= 2
    for block in beats:
        when = dt.datetime.fromisoformat(block["heartbeat"].replace("Z", "+00:00"))
        assert started - dt.timedelta(minutes=5) <= when <= finished + dt.timedelta(minutes=5)
        assert block["board"] == claims.board_id(home) and block["kind"] == "build"
    assert len({b["heartbeat"] for b in beats}) >= 2         # the heartbeat really is rewritten
    assert len({b["since"] for b in beats}) == 1             # only the heartbeat, not the rest
    # The failed beat was logged …
    captured = capsys.readouterr()
    log = (home / "logs/demo-t01.log").read_text() + captured.out + captured.err
    assert "heartbeat" in log.lower()
    # … and the timer stopped with the run: no gh call is made for the claim once it has ended.
    time.sleep(0.5)
    still = len(_state(fake_gh)["calls"])
    time.sleep(0.4)
    assert len(_state(fake_gh)["calls"]) == still


def test_a_stale_claim_is_taken_over_by_one_run(factory_repo, home, fake_gh, monkeypatch, tmp_path):
    """devbox-t09: a claim whose heartbeat is older than claims.TTL is stale, so a run takes it
    over: its own claim commit pushed leased on the stale one, the draft's base moved to the run's
    base, the block rewritten with its own board and times, and `Took over the claim from HOST,
    silent since HH:MM UTC.` posted. Of two boards racing to take one stale claim over, exactly one
    push lands — the other run exits 75 as devbox-t07 says — and exactly one PR results
    (devbox.md#heartbeat-and-take-over)."""
    assert claims.TTL == 1800
    # The stale claim: a claim commit from a board that went silent at 09:05 three days ago — long
    # past the 1800-second TTL — its draft left targeting the trunk that run built on.
    base = git(factory_repo, "rev-parse", "origin/main")
    git(factory_repo, "push", "-q", "origin", "main:refs/heads/dev")
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2026-12-08T09:05:00 +0000")
    monkeypatch.setenv("GIT_AUTHOR_DATE", "2026-12-08T09:05:00 +0000")
    stale = _plant_claim_commit(factory_repo, base, "demo-t01", "3f9c1a7e02bd", "devbox-a")
    monkeypatch.delenv("GIT_COMMITTER_DATE", raising=False)
    monkeypatch.delenv("GIT_AUTHOR_DATE", raising=False)
    git(factory_repo, "push", "-q", "origin", f"{stale}:{BRANCH}")
    _say(fake_gh, prs={"factory/demo-t01": {
        "url": "https://github.test/pr/1", "state": "OPEN", "base": "dev", "isDraft": True,
        "title": "demo-t01: Add the greeting module", "body": _block()}})

    # Two boards race for it: the same run on two FACTORY_HOMEs, started together by a barrier.
    board_b = tmp_path / "board-b"
    board_b.mkdir()
    homes, ids = {"a": home, "b": board_b}, {"a": claims.board_id(home), "b": claims.board_id(board_b)}
    barrier = tmp_path / "go"
    children = {}
    for name in ("a", "b"):
        script = RACING_RUN.format(tests=str(Path(__file__).resolve().parent), barrier=str(barrier),
                                   log=str(tmp_path / f"{name}.gh.json"), task="demo-t01", skip=SKIP)
        children[name] = subprocess.Popen(
            [sys.executable, "-c", script], cwd=factory_repo,
            env={**os.environ, "FACTORY_HOME": str(homes[name]), "GIT_TRACE": str(tmp_path / f"{name}.trace")},
            stdin=subprocess.DEVNULL, stdout=(tmp_path / f"{name}.out").open("w"),
            stderr=subprocess.STDOUT, start_new_session=True)
    barrier.write_text("go")
    codes = {}
    for name, child in children.items():
        try:
            codes[name] = child.wait(timeout=300)
        except subprocess.TimeoutExpired:
            _reap(child)
            raise AssertionError(f"board {name} never finished:\n{(tmp_path / f'{name}.out').read_text()}")
    assert sorted(codes.values()) == [0, 75], {n: (tmp_path / f"{n}.out").read_text() for n in codes}
    winner = next(n for n, code in codes.items() if code == 0)
    loser = next(n for n, code in codes.items() if code == 75)
    won = json.loads((tmp_path / f"{winner}.gh.json").read_text())
    lost = json.loads((tmp_path / f"{loser}.gh.json").read_text())

    # Exactly one PR results: neither board opened one — the stale draft is the task's PR.
    assert not any(c[:2] == ["pr", "create"] for c in won + lost)
    gh = _state(fake_gh)
    assert list(gh["prs"]) == ["factory/demo-t01"]
    pr = gh["prs"]["factory/demo-t01"]
    assert pr["state"] == "OPEN" and pr["isDraft"] is False       # the base its log shows moving, below
    assert "## What changed" in pr["body"] and "<!-- factory-claim" not in pr["body"]

    # The winner took the claim over: the block rewritten with its own board and times, the draft's
    # base moved to its base, and the take-over comment posted.
    takeover = _patched_claim_blocks(won)
    assert takeover and {b["board"] for b in takeover} == {ids[winner]}
    assert takeover[0]["host"] == HOST and re.fullmatch(ISO, takeover[0]["heartbeat"])
    taken = dt.datetime.fromisoformat(takeover[0]["heartbeat"].replace("Z", "+00:00"))
    assert dt.datetime.now(dt.timezone.utc) - taken < dt.timedelta(minutes=10)
    assert any("base=main" in c for c in won if c[:3] == ["api", "-X", "PATCH"])
    assert any("Took over the claim from devbox-a, silent since 09:05 UTC." in " ".join(c) for c in won)
    # Its claim commit sits on the run's base — not on the stale claim — leased on the stale claim
    # commit, and its candidate on that claim, leased on it.
    claimed = _claimed_pushes(lambda: _trace_pushes(tmp_path / f"{winner}.trace"))
    assert len(claimed) == 2
    new_claim, candidate = claimed[0][0], claimed[1][0]
    assert [head for _, head in claimed] == [stale, new_claim]
    assert git(factory_repo, "rev-parse", f"{new_claim}^") == base
    assert git(factory_repo, "rev-parse", f"{candidate}^") == base
    assert git(factory_repo, "ls-remote", "origin", BRANCH).split()[0] == candidate

    # The loser built nothing: its board is untouched, it notes the claim it found, and no
    # worktree was ever made.
    row = open_db(homes[loser]).task("demo-t01")
    assert row["status"] == "queued" and row["note"]
    assert row["note"].startswith("claimed by ") and row["note"].endswith("https://github.test/pr/1")
    assert not (homes[loser] / "worktrees/demo-t01").exists()
    row = open_db(homes[winner]).task("demo-t01")
    assert row["status"] == "pr_open" and row["pr_url"] == "https://github.test/pr/1"
    assert row["candidate_sha"] == candidate


def test_this_boards_claim_from_a_dead_run_is_taken_over_at_once(factory_repo, home, fake_gh,
                                                                  monkeypatch, tmp_path):
    """devbox-t09: a claim of this board whose run's process is gone is stale at once — no
    1800-second wait — so the rework that finds it takes it over: its own claim commit on the
    stale claim's parent, pushed leased on the stale claim commit, the block rewritten with its own
    times, the draft's base moved to the run's base, and the take-over comment posted
    (devbox.md#heartbeat-and-take-over)."""
    _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0
    db = open_db(home)
    old = db.task("demo-t01")["candidate_sha"]
    body_before = _state(fake_gh)["prs"]["factory/demo-t01"]["body"]
    _ci_says(fake_gh, "factory/demo-t01", old, FMT, logs={"22": FMT_LOG})
    assert main(["status", "--refresh"]) == 0
    assert db.task("demo-t01")["status"] == "ci_failed"

    # This board's run died mid-rework: a heartbeat a minute old — well inside the TTL, so only the
    # dead process makes the claim stale — its claim commit on the PR's head, its block above the
    # body, the draft left targeting an old trunk. The box has been renamed since the run died.
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    db.claim("demo-t01", dead.pid)
    board = claims.board_id(home)
    silent = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=60)).isoformat()
    stale = _plant_claim_commit(factory_repo, old, "demo-t01", board, "devbox-a")
    git(factory_repo, "push", "-q", "origin", f"{stale}:{BRANCH}")
    git(factory_repo, "push", "-q", "origin", "main:refs/heads/dev")
    state = _state(fake_gh)
    state["prs"]["factory/demo-t01"].update(
        isDraft=True, base="dev",
        body=_block(host="devbox-a", board=board, since=silent) + "\n\n" + body_before)
    fake_gh.write_text(json.dumps(state))

    pushes = _traced_pushes(monkeypatch, tmp_path)
    plays = scripts(review_verdicts=["APPROVE"])
    plays["BUILDER"] = [call("write_file", path="src/greet.txt", content="hello, world\n"),
                        AIMessage("Fixed the greeting CI expects.\nRESULT: DONE")]
    _use_model(monkeypatch, plays)
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0

    # The take-over: its claim commit on the stale claim's parent, pushed leased on the stale claim.
    claimed = _claimed_pushes(pushes)
    takeover = claimed[0][0]
    assert [head for _, head in claimed] == [stale, takeover]
    assert git(factory_repo, "rev-parse", f"{takeover}^") == old
    # The run said so on the PR, naming the host the dead run had claimed it on.
    pr = _state(fake_gh)["prs"]["factory/demo-t01"]
    comment = f"Took over the claim from devbox-a, silent since {silent[11:16]} UTC."
    assert any(c["body"] == comment for c in pr.get("issue_comments", []))
    # The block was rewritten with this board's own times, and the draft's base moved to its base.
    rewritten = _patched_claim_blocks(_state(fake_gh)["calls"])
    assert rewritten and rewritten[0]["board"] == board and rewritten[0]["host"] == HOST
    assert rewritten[0]["kind"] == "ci" and re.fullmatch(ISO, rewritten[0]["since"])
    since = dt.datetime.fromisoformat(rewritten[0]["since"].replace("Z", "+00:00"))
    assert dt.datetime.now(dt.timezone.utc) - since < dt.timedelta(minutes=10)
    assert any("base=main" in c for c in _state(fake_gh)["calls"] if c[:3] == ["api", "-X", "PATCH"])
    # And the rework finished: the PR ready with its new body and its new candidate on the branch.
    row = db.task("demo-t01")
    assert row["status"] == "pr_open" and row["candidate_sha"]
    assert pr["isDraft"] is False and pr["base"] == "main" and "**CI fixed**" in pr["body"]
    assert git(factory_repo, "ls-remote", "origin", BRANCH).split()[0] == row["candidate_sha"]


def test_a_run_whose_claim_was_taken_over_pushes_nothing(factory_repo, home, fake_gh, monkeypatch,
                                                         tmp_path):
    """devbox-t09: a run that finds, just before its push, that its claim was taken over pushes
    nothing and fails with `the claim was taken over by HOST; nothing pushed` — whether the block on
    the PR now names another board, or the leased push of its candidate is refused because the
    claim commit moved. It leaves the PR exactly as it is (devbox.md#heartbeat-and-take-over)."""
    seen = _watch_the_claimed_draft(monkeypatch, factory_repo, fake_gh)
    pushes = _traced_pushes(monkeypatch, tmp_path)
    plays = scripts(review_verdicts=["APPROVE"])

    class Flipped(ScriptedModel):
        """Another board's take-over, seen once the run's agents are underway: the block on the
        draft names another board now."""
        def _generate(self, messages, **kw):
            if "flipped" not in seen:
                seen["flipped"] = _block(host="devbox-b", board="0123456789ab")
                state = _state(fake_gh)
                state["prs"]["factory/demo-t01"]["body"] = seen["flipped"]
                fake_gh.write_text(json.dumps(state))
            return super()._generate(messages, **kw)

    monkeypatch.setattr(agents, "build_model", lambda spec: Flipped(plays=plays))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 1

    message = "the claim was taken over by devbox-b; nothing pushed"
    row = open_db(home).task("demo-t01")
    assert row["status"] == "failed" and message in row["note"]
    # Nothing was pushed over the other board's claim: the claim push is the only one there was,
    # and the branch still holds the claim it made.
    assert _claimed_pushes(pushes) == [(seen["claim"], "")]
    assert git(factory_repo, "ls-remote", "origin", BRANCH).split()[0] == seen["claim"]
    # The PR is exactly as the other board left it: their block, a draft, no comment of ours, and
    # no gh call patched it.
    gh = _state(fake_gh)
    pr = gh["prs"]["factory/demo-t01"]
    assert pr["state"] == "OPEN" and pr["isDraft"] is True and pr["base"] == "main"
    assert pr["body"] == seen["flipped"] and pr.get("issue_comments", []) == []
    assert not any(c[:3] == ["api", "-X", "PATCH"] and len(c) > 3 and "/pulls/1" in c[3]
                   for c in gh["calls"])

    # The same discovery when the claim commit moved under the run instead: the block still names
    # this board, but another board's claim commit is the branch's head now, so the leased push of
    # the candidate is refused.
    plays = scripts(review_verdicts=["APPROVE"])
    moved = {}

    class Moved(ScriptedModel):
        def _generate(self, messages, **kw):
            system = next(m.content for m in messages if isinstance(m, SystemMessage))
            if "You are the VERIFIER" in system and "foreign" not in moved:
                head = git(factory_repo, "ls-remote", "origin", "refs/heads/factory/demo-t02").split()[0]
                moved["foreign"] = _plant_claim_commit(
                    factory_repo, git(factory_repo, "rev-parse", "origin/main"),
                    "demo-t02", "0123456789ab", "devbox-b")
                git(factory_repo, "push", "-q", f"--force-with-lease=refs/heads/factory/demo-t02:{head}",
                    "origin", f"{moved['foreign']}:refs/heads/factory/demo-t02")
            return super()._generate(messages, **kw)

    monkeypatch.setattr(agents, "build_model", lambda spec: Moved(plays=plays))
    assert main(["run", "demo-t02", "--skip-gates", SKIP, "--force", *SANDBOX]) == 1
    row = open_db(home).task("demo-t02")
    assert row["status"] == "failed"
    assert re.search(r"the claim was taken over by .+; nothing pushed", row["note"])
    # Nothing was pushed over the moved claim, and the PR is as it was: this board's block, a
    # draft, no comment, and no patch.
    assert git(factory_repo, "ls-remote", "origin", "refs/heads/factory/demo-t02").split()[0] \
        == moved["foreign"]
    pr = _state(fake_gh)["prs"]["factory/demo-t02"]
    block = claims.parse(pr["body"])
    assert block and block["board"] == claims.board_id(home)
    assert pr["state"] == "OPEN" and pr["isDraft"] is True and pr.get("issue_comments", []) == []
    assert not any(c[:3] == ["api", "-X", "PATCH"] and len(c) > 3 and "/pulls/2" in c[3]
                   for c in _state(fake_gh)["calls"])
