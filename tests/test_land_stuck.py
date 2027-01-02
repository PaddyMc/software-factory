"""The stuck cases land calls waiting today: what their records must say when only a person can move.

Every live pass judges the open factory PRs of the plans it was given, and a PR can be stuck in
ways land never acts on: a reviewer asked for changes, two verdict-less lander reviews at one
head, GitHub refusing a head's merge twice, checks missing for ten minutes, a failed or vanished
factory run. land-handoffs-t06 maps each of those onto its needs-you code, shares the counts in
the record so every land agrees, links a red trunk's failed checks, names the commit that turned
the trunk red, and records the open promotion PR. The tests build on the fake gh and the land
fixtures of tests/test_land.py.
"""

import datetime as dt
import json
import os
import subprocess
import re
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import GIT_ENV, git, plan_text
from factory import claims, factory_home, handoff, landstate, scheduler
from factory.cli import main
from factory.db import open_db, pid_alive
from test_land import (LIVE_BODY, LIVE_TASKS, _github, _live_pr, _passing_gates, _scripted_lander,
                       _set_commit_checks, _tip, checked_land, live_land)

# ----------------------------------------------------------------- shared helpers

RECORD_MINUTES = re.compile(r"in (\d+) minutes")


def _at(seconds_ago: int) -> str:
    """A record's timestamp, as land writes them everywhere: UTC, to the second."""
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=seconds_ago)).isoformat(
        timespec="seconds")


def _when(stamp: str) -> dt.datetime:
    """A record's timestamp back to a comparable datetime (they are UTC, to the second)."""
    when = dt.datetime.fromisoformat(stamp)
    return when if when.tzinfo else when.replace(tzinfo=dt.timezone.utc)


def _pass(monkeypatch, board: Path, capsys) -> tuple[int, str]:
    """One `factory land` pass on the given board: its exit code and everything it printed."""
    monkeypatch.setenv("FACTORY_HOME", str(board))
    code = main(["land", "--no-sandbox"])
    out = capsys.readouterr()
    return code, out.out + out.err


def _record(root: Path, tid: str) -> handoff.Handoff:
    """The shared record one task's PR carries after a pass."""
    record = landstate.fetch(root).tasks.get(tid)
    assert record is not None, f"no land record for {tid}"
    return record


def _instance(root: Path, board_id: str) -> handoff.Instance:
    """The instance record one board's land wrote about itself."""
    instance = landstate.fetch(root).instances.get(board_id)
    assert instance is not None, "no land instance record for this board"
    return instance


def _git_in(root: Path, *args: str, stdin: str | None = None) -> str:
    """One git plumbing call, as landstate builds its record commits: no branch, no worktree."""
    done = subprocess.run(["git", *args], cwd=root, input=stdin, capture_output=True, text=True,
                          check=True, env={**os.environ, **GIT_ENV})
    return done.stdout.strip()


def _push_record(root: Path, record, ref: str) -> None:
    """Another land's write: one parentless commit holding record.json, force-pushed to `ref`."""
    blob = _git_in(root, "hash-object", "-w", "--stdin", stdin=handoff.to_json(record))
    tree = _git_in(root, "mktree", stdin=f"100644 blob {blob}\trecord.json")
    commit = _git_in(root, "commit-tree", tree, "-m", "another land's record")
    _git_in(root, "push", "-q", "origin", f"+{commit}:{ref}")


def _review_request(fake_gh, tid: str, login: str) -> str:
    """A reviewer's change request, as the refresh reads it from GitHub and the board's note."""
    state = _github(fake_gh)
    state["prs"][f"factory/{tid}"]["reviews"] = [
        {"user": {"login": login}, "state": "CHANGES_REQUESTED", "id": 1, "body": "Please rework"}]
    fake_gh.write_text(json.dumps(state))
    note = f"a review requests changes (@{login}): `factory run {tid}` addresses them"
    return note


def _red_trunk(repo: Path, fake_gh, subject: str, *, name="factory / tests",
               link="https://github.test/checks/1/runs/1") -> str:
    """Advance the trunk to an empty commit with `subject` whose only check fails."""
    git(repo, "checkout", "-q", "main")
    git(repo, "commit", "-q", "--allow-empty", "-m", subject)
    git(repo, "push", "-q", "origin", "main")
    sha = _tip(repo, "main")
    _set_commit_checks(fake_gh, sha, runs=[
        {"name": name, "status": "COMPLETED", "conclusion": "FAILURE", "html_url": link}])
    return sha


def _launches(monkeypatch, pid=999999):
    """Every fix a pass starts reaches the test through this launcher spy."""
    launched = []

    def default_launch(root):
        def launch(task_id, args):
            open_db(factory_home()).update(task_id, pid=pid)
            launched.append((task_id, list(args)))
            return SimpleNamespace(returncode=0, pid=pid, poll=lambda: 0)
        return launch

    monkeypatch.setattr(scheduler, "default_launch", default_launch)
    return launched


@pytest.fixture
def boards(tmp_path, repo, home, fake_gh, monkeypatch):
    """live_land's repo with two boards' FACTORY_HOMEs, each holding the same plan's tasks."""
    monkeypatch.chdir(repo)
    (repo / ".factory/config.yaml").write_text(
        "trunk: main\nland:\n  release: release\n  method: squash\n  require_checks: false\n")
    (repo / "docs/plans/demo/demo.md").write_text(plan_text(LIVE_BODY))
    second = tmp_path / "factory-home-b"
    second.mkdir()
    for board in (home, second):
        db = open_db(board)
        for task in LIVE_TASKS.values():
            db.upsert_task(task)
    fake_gh.write_text(json.dumps({"calls": [], "prs": {},
                                   "origin": git(repo, "remote", "get-url", "origin")}))
    return repo, home, second


# ------------------------------------------------------------------- the tests

def test_a_reviewers_change_request_needs_you(live_land, home, fake_gh, monkeypatch, capsys):
    """changes_requested with no lander hold: a reviewer, not land, moves the PR."""
    head, url = _live_pr(live_land, home, fake_gh, "demo-t01")
    note = _review_request(fake_gh, "demo-t01", "alice")
    open_db(home).update("demo-t01", status="changes_requested", note=note)
    launched = _launches(monkeypatch)

    code, text = _pass(monkeypatch, home, capsys)
    assert code == 0

    record = _record(live_land, "demo-t01")
    assert (record.code, record.state) == ("review", "you")
    assert "alice" in record.reason and record.reason.endswith("requested changes.")
    assert record.next_step.startswith("Run `factory run demo-t01`")
    # land never starts a fix for a reviewer's request, and never reviews or merges the PR
    assert launched == []
    assert "NEEDS YOU demo-t01" in text                  # the pass's summary says so
    assert _github(fake_gh)["prs"]["factory/demo-t01"]["state"] == "OPEN"


def test_no_verdict_twice_needs_you_on_every_board(boards, fake_gh, monkeypatch, capsys):
    """A head with two verdict-less reviews is needs-you, counted in the shared record."""
    repo, home_a, home_b = boards
    head, url = _live_pr(repo, home_a, fake_gh, "demo-t01")
    base_sha = git(repo, "merge-base", head, "origin/main")
    for board in (home_a, home_b):
        _passing_gates(board, "demo-t01", head)
    open_db(home_b).update("demo-t01", status="pr_open", branch="factory/demo-t01", pr_url=url,
                           candidate_sha=head, base_ref="main", base_sha=base_sha, trunk="main",
                           note=None)
    calls = _scripted_lander(monkeypatch, None)          # every review is verdict-less

    code, _ = _pass(monkeypatch, home_a, capsys)         # board A's land reviews, without verdict
    assert code == 0
    record = _record(repo, "demo-t01")
    assert record.counts.no_verdict == {head: 1}         # one verdict-less review counted
    assert record.state != "you"                         # once is a wait, not needs you

    code, _ = _pass(monkeypatch, home_b, capsys)         # board B's land reviews the same head
    assert code == 0
    record = _record(repo, "demo-t01")
    assert record.counts.no_verdict == {head: 2}         # the count is shared between boards
    assert (record.code, record.state) == ("no_verdict", "you")
    assert "twice" in record.reason and head[:12] in record.reason
    pr = _github(fake_gh)["prs"]["factory/demo-t01"]
    assert len(pr["issue_comments"]) == 1               # its one land comment says a person is needed
    body = pr["issue_comments"][0]["body"]
    assert body.startswith(landstate.COMMENT_PREFIX)
    assert "## factory land: needs you" in body
    assert [label["name"] for label in pr["labels"]] == [landstate.LABEL]

    code, _ = _pass(monkeypatch, home_a, capsys)         # no land reviews that head again
    assert code == 0
    record = _record(repo, "demo-t01")
    assert len(calls) == 2 and record.counts.no_verdict == {head: 2}
    assert (record.code, record.state) == ("no_verdict", "you")


def test_a_merge_refused_twice_needs_you_and_land_keeps_retrying(
        live_land, home, fake_gh, monkeypatch, capsys):
    """GitHub refusing a head's merge twice is needs you; land retries the merge every pass."""
    head, url = _live_pr(live_land, home, fake_gh, "demo-t01")
    _passing_gates(home, "demo-t01", head)
    _scripted_lander(monkeypatch, "MERGE")

    def refuse():
        state = _github(fake_gh)
        state["refuse_merges"] = [1]      # the PR's number: the fake gh refuses its merge once
        fake_gh.write_text(json.dumps(state))

    refuse()
    code, _ = _pass(monkeypatch, home, capsys)
    assert code == 1                                     # a refused pass exits 1
    record = _record(live_land, "demo-t01")
    refused = record.counts.refused
    assert refused is not None and refused["head"] == head and refused["passes"] == 1
    assert "Pull Request is not mergeable" in str(refused["message"])
    assert record.code == "waits"                        # the first refusal is a wait with the message
    assert "Pull Request is not mergeable" in record.reason

    refuse()
    code, _ = _pass(monkeypatch, home, capsys)
    assert code == 1
    record = _record(live_land, "demo-t01")
    assert record.counts.refused["passes"] == 2
    assert (record.code, record.state) == ("refused", "you")
    assert record.reason == handoff.describe("refused", head=head, message=refused["message"],
                                             trunk="main", pr_url=url)[0]
    # land retried the merge on both passes, at the same head
    merges = [c for c in _github(fake_gh)["calls"] if c[0] == "api" and "PUT" in c]
    assert len(merges) == 2 and all(f"sha={head}" in m for m in merges)

    # a new head clears it: the count starts again at the new head, and land retries there too
    git(live_land, "checkout", "-q", "factory/demo-t01")
    git(live_land, "commit", "-q", "--allow-empty", "-m", "a new head")
    head2 = git(live_land, "rev-parse", "HEAD")
    git(live_land, "push", "-q", "origin", "factory/demo-t01")
    state = _github(fake_gh)
    state["prs"]["factory/demo-t01"].update({"headRefOid": head2, "commits": [{"oid": head2}]})
    fake_gh.write_text(json.dumps(state))
    open_db(home).update("demo-t01", candidate_sha=head2)
    _passing_gates(home, "demo-t01", head2)
    git(live_land, "checkout", "-q", "main")

    refuse()
    code, _ = _pass(monkeypatch, home, capsys)
    assert code == 1
    record = _record(live_land, "demo-t01")
    refused = record.counts.refused
    assert refused["head"] == head2 and refused["passes"] == 1   # the old head's count is gone
    assert record.code == "waits"
    merges = [c for c in _github(fake_gh)["calls"] if c[0] == "api" and "PUT" in c]
    assert len(merges) == 3 and f"sha={head2}" in merges[-1]    # and the merge was retried there

    code, _ = _pass(monkeypatch, home, capsys)           # a successful merge clears it
    assert code == 0
    assert "demo-t01" not in landstate.fetch(live_land).tasks
    assert _github(fake_gh)["prs"]["factory/demo-t01"]["state"] == "MERGED"
    merges = [c for c in _github(fake_gh)["calls"] if c[0] == "api" and "PUT" in c]
    assert len(merges) == 4                              # every pass attempted the merge


def test_missing_checks_need_you_after_ten_minutes(checked_land, home, fake_gh, monkeypatch, capsys):
    """No checks on a PR head or the trunk head: needs you once ten minutes have passed."""
    head, url = _live_pr(checked_land, home, fake_gh, "demo-t01")
    state = _github(fake_gh)
    state["prs"]["factory/demo-t01"]["statusCheckRollup"] = []   # CI never ran on the head
    fake_gh.write_text(json.dumps(state))
    board = claims.board_id(home)

    code, _ = _pass(monkeypatch, home, capsys)
    assert code == 0
    record = _record(checked_land, "demo-t01")
    assert record.code == "waits" and record.since is not None
    instance = _instance(checked_land, board)
    assert (instance.trunk_state, instance.trunk_sha) == ("none", _tip(checked_land, "main"))
    assert instance.trunk_since is not None              # when the trunk first went unchecked
    now = dt.datetime.now(dt.timezone.utc)
    assert [c[0] for c in handoff.board_cases([instance], 1, now)] == []   # too young yet

    aged = _at(11 * 60)                                  # ten minutes have passed since
    _push_record(checked_land, replace(_record(checked_land, "demo-t01"), since=aged),
                 "refs/factory/land/tasks/demo-t01")
    _push_record(checked_land, replace(instance, trunk_since=aged),
                 f"refs/factory/land/boards/{board}")

    code, _ = _pass(monkeypatch, home, capsys)
    assert code == 0
    record = _record(checked_land, "demo-t01")
    assert (record.code, record.state) == ("no_checks", "you")
    match = RECORD_MINUTES.search(record.reason)
    assert match and int(match.group(1)) >= 10 and head[:12] in record.reason
    assert "land.require_checks" in record.reason
    instance = _instance(checked_land, board)
    assert instance.trunk_since == aged                  # the trunk went unchecked then
    cases = {c[0]: c[1] for c in handoff.board_cases([instance], 1, dt.datetime.now(dt.timezone.utc))}
    assert "trunk_no_checks" in cases and "main" in cases["trunk_no_checks"]


def _age_checks_wait(root: Path, tid: str, reason: str = "waiting for checks.") -> str:
    """Another pass's record from an hour ago: the PR was already waiting then, for `reason`."""
    aged = _at(60 * 60)
    record = replace(_record(root, tid), code="waits", state="waits", reason=reason, next_step=None, since=aged)
    _push_record(root, record, f"refs/factory/land/tasks/{tid}")
    return aged


@pytest.mark.parametrize("status", ["building", "reviewing", "verifying"])
def test_a_pr_its_own_run_is_working_on_is_not_missing_checks(checked_land, home, fake_gh, monkeypatch,
                                                              capsys, status):
    """A run puts a `[skip ci]` claim commit on the PR's head, so the head has no checks however long the
    run takes. That is no reason to call for a person; once the run ends, missing checks count again."""
    head, _ = _live_pr(checked_land, home, fake_gh, "demo-t01")
    state = _github(fake_gh)
    state["prs"]["factory/demo-t01"].update({
        "statusCheckRollup": [], "isDraft": True, "headRefOid": "c" * 40, "commits": [{"oid": "c" * 40}]})
    fake_gh.write_text(json.dumps(state))
    db = open_db(home)
    db.update("demo-t01", status=status, pid=os.getpid())        # the run is alive
    assert _pass(monkeypatch, home, capsys)[0] == 0
    _age_checks_wait(checked_land, "demo-t01")

    code, out = _pass(monkeypatch, home, capsys)
    assert code == 0
    record = _record(checked_land, "demo-t01")
    assert (record.code, record.state, record.next_step) == ("waits", "waits", None)
    assert record.reason == f"a factory run is working on it ({status})."
    assert "No CI checks" not in out
    assert not _github(fake_gh)["prs"]["factory/demo-t01"].get("issue_comments")   # nobody was called

    # The run pushed its candidate and ended. CI has ten minutes from now, not from an hour ago.
    state = _github(fake_gh)
    state["prs"]["factory/demo-t01"].update({
        "isDraft": False, "headRefOid": head, "commits": [{"oid": head}]})
    fake_gh.write_text(json.dumps(state))
    db.update("demo-t01", status="pr_open", pid=None)
    for _ in range(2):
        assert _pass(monkeypatch, home, capsys)[0] == 0
        record = _record(checked_land, "demo-t01")
        assert (record.code, record.reason) == ("waits", "waiting for checks.")
    _age_checks_wait(checked_land, "demo-t01")                   # and when CI really never runs, it says so
    assert _pass(monkeypatch, home, capsys)[0] == 0
    assert _record(checked_land, "demo-t01").code == "no_checks"


def test_a_pr_another_board_is_working_on_is_not_missing_checks(checked_land, home, fake_gh, monkeypatch, capsys):
    """Another board's live claim is the same: its run's claim commit has no checks. A claim whose heartbeat
    stopped long ago excuses nothing."""
    _live_pr(checked_land, home, fake_gh, "demo-t01")

    def claimed(heartbeat: str) -> None:
        block = {"board": "another-board", "host": "devbox", "kind": "human_review", "since": heartbeat,
                 "heartbeat": heartbeat}
        state = _github(fake_gh)
        state["prs"]["factory/demo-t01"].update({
            "statusCheckRollup": [], "isDraft": True, "body": f"<!-- factory-claim {json.dumps(block)} -->\n\nBody"})
        fake_gh.write_text(json.dumps(state))

    claimed(_at(60))
    assert _pass(monkeypatch, home, capsys)[0] == 0
    _age_checks_wait(checked_land, "demo-t01")
    assert _pass(monkeypatch, home, capsys)[0] == 0
    record = _record(checked_land, "demo-t01")
    assert (record.code, record.state) == ("waits", "waits")
    assert record.reason == "a factory run on devbox is working on it."

    claimed(_at(claims.TTL + 60))
    _age_checks_wait(checked_land, "demo-t01")
    assert _pass(monkeypatch, home, capsys)[0] == 0
    assert _record(checked_land, "demo-t01").code == "no_checks"


def test_the_ten_minutes_without_checks_start_when_the_checks_go_missing(checked_land, home, fake_gh,
                                                                         monkeypatch, capsys):
    """An hour of waiting for something else at the same head is not an hour without checks."""
    _live_pr(checked_land, home, fake_gh, "demo-t01")
    assert _pass(monkeypatch, home, capsys)[0] == 0
    state = _github(fake_gh)
    state["prs"]["factory/demo-t01"]["statusCheckRollup"] = []   # the checks it waited an hour for are gone
    fake_gh.write_text(json.dumps(state))
    aged = _age_checks_wait(checked_land, "demo-t01", "CI running (1 of 1 checks pending).")
    for _ in range(2):                                           # the second pass must not find the old time
        assert _pass(monkeypatch, home, capsys)[0] == 0
        record = _record(checked_land, "demo-t01")
        assert (record.code, record.reason) == ("waits", "waiting for checks.")
        assert _when(record.since) > _when(aged)


def test_a_failed_or_gone_pr_task_needs_you(live_land, home, fake_gh, monkeypatch, capsys):
    """A PR task whose run failed, or whose run vanished mid-flight, is needs you, and starts no
    fix. The board's `failed` note names what happened; an active status with a dead pid means a
    run was in flight and is gone, so the record names the pid."""
    _live_pr(live_land, home, fake_gh, "demo-t01")
    _live_pr(live_land, home, fake_gh, "demo-t02")
    db = open_db(home)
    db.update("demo-t01", status="failed",
              note="first line of the note\nsecond line of the note")
    db.update("demo-t02", status="building", pid=999999)   # a run in flight, whose process is gone
    assert not pid_alive(999999)
    launched = _launches(monkeypatch)

    code, _ = _pass(monkeypatch, home, capsys)
    assert code == 0
    records = landstate.fetch(live_land).tasks

    failed = records["demo-t01"]
    assert (failed.code, failed.state) == ("failed", "you")
    assert failed.reason == handoff.describe("failed", note="first line of the note")[0]
    assert "factory run demo-t01" in failed.next_step

    gone = records["demo-t02"]
    assert (gone.code, gone.state) == ("gone", "you")
    assert gone.reason == handoff.describe("gone", pid=999999)[0]
    assert gone.next_step == "Run `factory status --refresh`, then `factory run demo-t02`."

    assert launched == []                                # neither starts a fix
    assert open_db(home).task("demo-t02")["pid"] == 999999


def test_a_red_trunk_links_its_failed_checks(checked_land, home, fake_gh, monkeypatch, capsys):
    """A red trunk's instance record holds each failed check's name and its link."""
    head, url = _live_pr(checked_land, home, fake_gh, "demo-t01")
    tip = _tip(checked_land, "main")
    _set_commit_checks(fake_gh, tip, runs=[
        {"name": "factory / tests", "status": "COMPLETED", "conclusion": "FAILURE",
         "html_url": "https://github.test/checks/1/runs/1"}],
        statuses=[{"context": "ci/external", "state": "failure",
                   "target_url": "https://ci.test/status/1"}])
    board = claims.board_id(home)

    code, _ = _pass(monkeypatch, home, capsys)
    assert code == 0
    instance = _instance(checked_land, board)
    assert (instance.trunk_state, instance.trunk_sha) == ("red", tip)
    # each failed check's name and link, from the check run's html_url and the status's target_url.
    # A check the record names `factory / NAME` unless it already says so, whatever API it came from.
    assert set(instance.trunk_failed) == {("factory / tests", "https://github.test/checks/1/runs/1"),
                                          ("factory / ci/external", "https://ci.test/status/1")}
    assert instance.trunk_since is not None and _when(instance.trunk_since) <= \
        dt.datetime.now(dt.timezone.utc)

    cases = {c[0]: c[1] for c in
             handoff.board_cases([instance], 1, dt.datetime.now(dt.timezone.utc))}
    assert "trunk_red" in cases
    assert "factory / tests" in cases["trunk_red"] and "ci/external" in cases["trunk_red"]


def test_a_red_trunk_names_the_commit_that_turned_it_red(checked_land, home, fake_gh, monkeypatch,
                                                          capsys):
    """The instance record names the commit that turned the trunk red: factory-landed, merged by
    a person, or the head's short sha and subject."""
    _live_pr(checked_land, home, fake_gh, "demo-t01")     # an open PR, so the pass judges entries
    db = open_db(home)
    board = claims.board_id(home)

    # a head landed by factory land: its subject ends with the PR number and the board has the
    # task with that PR number and a land merge run for it
    sha = _red_trunk(checked_land, fake_gh, "Fix the widget (#3)")
    db.update("human-t01", status="merged", pr_url="https://github.test/pr/3")
    run_id = db.start_run("human-t01", "land", db.task("human-t01")["attempts"], step="merge")
    db.finish_run(run_id, "merged", "merged by factory land", sha=sha)
    code, _ = _pass(monkeypatch, home, capsys)
    assert code == 0
    instance = _instance(checked_land, board)
    assert instance.trunk_commit == f"{sha[:12]} is #3 (human-t01), landed by factory land"
    first_since = instance.trunk_since
    assert first_since is not None

    # the same PR number without a land merge run: a person merged it, and a new red head restarts
    # the trunk's clock: an old record must not carry its `trunk_since` over to the new head
    sha = _red_trunk(checked_land, fake_gh, "Another change (#4)")
    db.update("demo-t02", status="merged", pr_url="https://github.test/pr/4")
    aged = _at(15 * 60)
    _push_record(checked_land, replace(instance, trunk_since=aged),
                 f"refs/factory/land/boards/{board}")
    code, _ = _pass(monkeypatch, home, capsys)
    assert code == 0
    instance = _instance(checked_land, board)
    assert instance.trunk_commit == f"{sha[:12]} is #4 (demo-t02), merged by a person"
    assert instance.trunk_since is not None and instance.trunk_since != aged
    assert _when(instance.trunk_since) >= _when(first_since)

    # a subject with no PR number: the head's short sha and subject
    sha = _red_trunk(checked_land, fake_gh, "a plain commit by hand")
    code, _ = _pass(monkeypatch, home, capsys)
    assert code == 0
    instance = _instance(checked_land, board)
    assert instance.trunk_commit == f'{sha[:12]} is "a plain commit by hand"'


def test_land_records_the_open_promotion_pr(live_land, home, fake_gh, monkeypatch, capsys):
    """Each pass records the open trunk-to-release PR and its landed-task count."""
    git(live_land, "push", "-q", "origin", "main:refs/heads/release")
    head, url = _live_pr(live_land, home, fake_gh, "demo-t01")
    _passing_gates(home, "demo-t01", head)
    _, url2 = _live_pr(live_land, home, fake_gh, "demo-t02")
    note = _review_request(fake_gh, "demo-t02", "bob")
    open_db(home).update("demo-t02", status="changes_requested", note=note)
    _scripted_lander(monkeypatch, "MERGE")
    board = claims.board_id(home)

    code, _ = _pass(monkeypatch, home, capsys)           # this pass merges, then promotes
    assert code == 0
    promo = _github(fake_gh)["prs"].get("main")          # the promotion PR, from the trunk
    assert promo is not None and promo["state"] == "OPEN" and promo["base"] == "release"
    assert "demo-t01" in promo["body"] and "landed by factory land" in promo["body"]
    assert _instance(live_land, board).promotion_url is None   # this pass wrote nothing yet

    code, _ = _pass(monkeypatch, home, capsys)           # the next pass records it
    assert code == 0
    instance = _instance(live_land, board)
    assert instance.promotion_url == promo["url"]
    assert instance.promotion_tasks == 1

    # when the gh call fails, the previous values are kept: the pass still runs, only its
    # promotion lookup fails (`gh pr list` — the one PR-listing call it makes; the refresh's
    # PR reads are `gh pr view`, the trunk's checks are `gh api`), and its record keeps what
    # the last pass wrote
    real_run = subprocess.run

    def pr_list_down(cmd, *args, **kwargs):
        if cmd[:3] == ["gh", "pr", "list"]:
            return subprocess.CompletedProcess(cmd, 1, "", "GitHub is down")
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", pr_list_down)
    code, text = _pass(monkeypatch, home, capsys)     # the lookup fails; its values must survive
    assert code == 0                                  # the pass itself still completes
    assert "land handoff:" not in text                 # and its instance record was written
    instance = _instance(live_land, board)
    assert (instance.promotion_url, instance.promotion_tasks) == (promo["url"], 1)
