"""factory land's stuck cases: the PRs a person must answer (land-handoffs-t06).

A land pass already shares every open PR's record and its own instance record
(tests/test_land_handoff.py). This module pins the cases the contract calls stuck, the ones that
need a person rather than another pass: a reviewer's change request (never the lander's own hold),
a head the lander gave no verdict for twice -- a count every land shares, so no land reviews that
head again, whichever made the reviews -- a merge GitHub refused twice in a row, also shared, while
land keeps trying every pass, a head whose CI checks never appeared while land.require_checks is on
(after ten minutes on the record's own clock, on the PR and on the trunk), a run that failed and a
run whose process is gone (neither starts a fix). A red trunk's instance record links each failed
check to its GitHub page, names the commit that turned it red -- a land merge, a person's merge, or
the head itself -- and says when the trunk first turned red at that head. Each pass also records
the open promotion PR from the trunk into land.release, when one is open, with the landed tasks it
lists, and keeps the last values it could read when GitHub will not answer.

The tests build on the fake gh and land fixtures of tests/test_land.py, the record plumbing of
tests/test_land_handoff.py and the two-board shape of tests/test_land_shared_counts.py: the bare
origin stands in for GitHub's merge side, and the land records are the refs landstate pushes.
"""

import datetime as dt
import json
import os
import re
import subprocess
import time
from dataclasses import replace

import pytest

from conftest import git, plan_text
from factory import claims, cli, handoff, land, landstate, reviews
from factory import config as C
from factory.cli import main
from factory.contracts import parse_text
from factory.db import open_db, pid_alive
from test_land import (_check, _github, _live_pr, _passing_gates, _scripted_lander,
                       _set_commit_checks, _sync_head, _tip)
from test_land_handoff import _at, _push_record, _running_ci, _when

TRUNK = "main"                     # the trunk the land fixtures configure
STAMP = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}"   # the timestamp every event line carries
GONE_PID = 4194303                 # a pid no process has: the board's run is gone


def _contract(tid: str, goal: str) -> str:
    """One task contract, as the plan bodies of tests/test_land.py write them."""
    return (f"- id: {tid}\n"
            f"  goal: \"{goal}\"\n"
            "  spec_refs: []\n"
            "  depends_on: []\n"
            "  non_goals: []\n"
            f"  acceptance: [\"{goal} done\"]\n"
            "  verification: [\"true\"]\n"
            "  risk: low\n")


# One plan whose tasks name the cases a stuck record must tell apart, in the plan's own order.
STUCK_BODY = (_contract("failed-t01", "A run that failed") +
              _contract("gone-t01", "A run whose process is gone") +
              _contract("hold-t01", "A PR the lander holds") +
              _contract("ready-t01", "A PR that is ready to land") +
              _contract("ready-t02", "A second PR that is ready to land") +
              _contract("review-t01", "A PR a reviewer asked changes of") +
              _contract("slow-t01", "A PR whose checks have not appeared"))
TASKS = {task.id: task for task in parse_text(plan_text(STUCK_BODY), "docs/plans/demo/demo.md")}
PLAN_PATH = "docs/plans/demo/demo.md"
NO_SANDBOX = ["--no-sandbox"]


@pytest.fixture
def stuck_land(repo, home, fake_gh, monkeypatch):
    """A real origin and board with this module's own plan, in the shape of tests/test_land.py's
    live_land: each test opens only the PRs its case needs."""
    monkeypatch.chdir(repo)
    (repo / ".factory/config.yaml").write_text(
        "trunk: main\nland:\n  release: release\n  method: squash\n  require_checks: false\n")
    (repo / PLAN_PATH).write_text(plan_text(STUCK_BODY))
    db = open_db(home)
    for task in TASKS.values():
        db.upsert_task(task)
    fake_gh.write_text(json.dumps({"calls": [], "prs": {},
                                   "origin": git(repo, "remote", "get-url", "origin")}))
    return repo


@pytest.fixture
def two_boards(tmp_path, repo, home, fake_gh, monkeypatch):
    """One bare origin and one fake GitHub with two boards (two FACTORY_HOMEs) tracking the same
    plan: a land pass picks its board by pointing FACTORY_HOME at it, as
    tests/test_land_shared_counts.py's boards fixture does."""
    monkeypatch.chdir(repo)
    (repo / ".factory/config.yaml").write_text(
        "trunk: main\nland:\n  release: release\n  method: squash\n  require_checks: false\n")
    (repo / PLAN_PATH).write_text(plan_text(STUCK_BODY))
    second = tmp_path / "factory-home-b"
    second.mkdir()
    for board in (home, second):
        db = open_db(board)
        for task in TASKS.values():
            db.upsert_task(task)
    fake_gh.write_text(json.dumps({"calls": [], "prs": {},
                                   "origin": git(repo, "remote", "get-url", "origin")}))
    return repo, home, second


def _checked_config(repo):
    """The land config with land.require_checks on, as the missing-checks cases need it."""
    (repo / ".factory/config.yaml").write_text(
        "trunk: main\nland:\n  release: release\n  method: squash\n  require_checks: true\n")
    return C.load(repo)


def _mirror(repo, home, tid, url, head, **fields):
    """The same PR on another board's row, as a second maintainer's `factory status --refresh`
    would have taken it up from GitHub."""
    open_db(home).update(tid, status="pr_open", branch=f"factory/{tid}", pr_url=url,
                         candidate_sha=head, base_ref="main",
                         base_sha=git(repo, "rev-parse", "main"), trunk="main",
                         stacked_on=None, note=None, **fields)
    return open_db(home).task(tid)


def _pass(monkeypatch, board, capsys):
    """One land pass on one board: FACTORY_HOME picks the board whose land runs it."""
    monkeypatch.setenv("FACTORY_HOME", str(board))
    capsys.readouterr()
    code = main(["land", *NO_SANDBOX])
    text = capsys.readouterr()
    return code, text.out + text.err


def _land_hold(home, tid, head):
    """The lander's own hold of a head, as `_hold` records one on the board."""
    db = open_db(home)
    run_id = db.start_run(tid, "land", db.task(tid)["attempts"], step="review")
    db.finish_run(run_id, "hold", "src/example.py:1: fix this finding.\n\nVERDICT: HOLD", sha=head)
    db.update(tid, status="changes_requested", land_hold=run_id, land_holds=1,
              note=f"lander holds it at {head[:12]}: `factory run {tid}` addresses it")
    return run_id


def _next_head(repo, fake_gh, tid):
    """The PR's next head: one more commit pushed to its branch, as a finished rework leaves it."""
    branch = f"factory/{tid}"
    git(repo, "checkout", "-q", branch)
    (repo / "src" / f"{tid}.txt").write_text("a new head\n")
    git(repo, "add", f"src/{tid}.txt")
    git(repo, "commit", "-q", "-m", f"rework {tid}")
    head = git(repo, "rev-parse", "HEAD")
    git(repo, "push", "-q", "origin", branch)
    git(repo, "checkout", "-q", "main")
    _sync_head(fake_gh, tid, head)
    return head


def _craft(repo, subject):
    """One commit on the trunk's origin head with GitHub's own merge-commit shape: a subject that
    can end in a PR number, pushed to the trunk the pass judges against."""
    git(repo, "fetch", "-q", "origin", TRUNK)
    git(repo, "checkout", "-q", "-B", TRUNK, f"origin/{TRUNK}")
    (repo / "src").mkdir(exist_ok=True)
    (repo / "src" / "trunk.txt").write_text(subject + "\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", subject)
    git(repo, "push", "-q", "origin", TRUNK)
    return git(repo, "rev-parse", f"origin/{TRUNK}")


def _merge_calls(fake_gh):
    """Every GitHub merge endpoint call the fake gh has seen, in order."""
    return [c for c in _github(fake_gh)["calls"]
            if len(c) > 1 and c[0] == "api" and c[1].endswith("/merge")]


def _needs_you(text, tid, url):
    """The one-shot pass's needs-you block for a task, timestamp and all."""
    return re.search(rf"^{STAMP} NEEDS YOU {tid} {re.escape(url)}$", text, re.M)


# ------------------------------------------------------- setup checks, no stuck case needed


def test_setup_check_the_prs_the_reviews_and_the_crafted_trunk_heads(stuck_land, home, fake_gh):
    """Setup check, independent of the stuck cases: `_live_pr` numbers the PRs in the order it
    opens them, a crafted trunk head carries its GitHub-shaped subject on origin, and the fake gh
    serves the reviews and the check links the stuck records read, as the base reads them too."""
    repo = stuck_land
    head, url = _live_pr(repo, home, fake_gh, "review-t01")
    assert url == "https://github.test/pr/1"
    state = _github(fake_gh)
    state["prs"]["factory/review-t01"]["reviews"] = [
        {"id": 1, "user": {"login": "alice"}, "state": "CHANGES_REQUESTED", "commit_id": head},
        {"id": 2, "user": {"login": "bob"}, "state": "CHANGES_REQUESTED", "commit_id": head},
    ]
    fake_gh.write_text(json.dumps(state))
    snap = reviews.fetch(repo, url)          # the reviews a pass and its record read
    assert {r["user"]["login"] for r in reviews.requests(snap)} == {"alice", "bob"}

    red = _craft(repo, "Add the greeting module (#1)")
    assert git(repo, "log", "-1", "--format=%s", f"origin/{TRUNK}") == \
        "Add the greeting module (#1)"
    _set_commit_checks(fake_gh, red,
                       runs=[dict(_check("factory / build", conclusion="FAILURE"),
                                  html_url="https://github.test/demo/demo/runs/101")],
                       statuses=[{"context": "factory / e2e", "state": "failure",
                                 "target_url": "https://ci.example.test/builds/7"}])
    runs = json.loads(subprocess.run(
        ["gh", "api", "repos/{owner}/{repo}/commits/" + red + "/check-runs"], cwd=repo,
        capture_output=True, text=True, check=True).stdout)["check_runs"]
    assert runs[0]["html_url"] == "https://github.test/demo/demo/runs/101"
    statuses = json.loads(subprocess.run(
        ["gh", "api", "repos/{owner}/{repo}/commits/" + red + "/status"], cwd=repo,
        capture_output=True, text=True, check=True).stdout)["statuses"]
    assert statuses[0]["target_url"] == "https://ci.example.test/builds/7"


def test_setup_check_a_seeded_record_and_the_merge_refusal(stuck_land, home, fake_gh):
    """Setup check, independent of the stuck cases: a record seeded with an old clock round-trips
    through origin, and the fake gh refuses a configured merge with GitHub's message, merging
    nothing -- the refusal every pass retries."""
    repo = stuck_land
    head, url = _live_pr(repo, home, fake_gh, "ready-t01")
    seeded = handoff.Handoff(
        task_id="ready-t01", head=head, state="waits", code="waits",
        reason="no CI checks on its head yet.", next_step=None, link=url, blocks=(),
        blocked_by=None, since=_at(11 * 60), board="another-land", checked_at=_at(30),
        counts=handoff.Counts(holds=(), fixes=0, no_verdict={}, refused=None))
    _push_record(repo, seeded, "refs/factory/land/tasks/ready-t01")
    back = landstate.fetch(repo).tasks["ready-t01"]
    assert (back.task_id, back.head, back.since) == ("ready-t01", head, _at(11 * 60))

    state = _github(fake_gh)
    state["refuse_merges"] = [1]
    fake_gh.write_text(json.dumps(state))
    refused = subprocess.run(
        ["gh", "api", "repos/{owner}/{repo}/pulls/1/merge", "-X", "PUT",
         "-f", "merge_method=squash", "-f", f"sha={head}"], cwd=repo, capture_output=True, text=True)
    assert refused.returncode == 1 and "Pull Request is not mergeable" in refused.stdout
    assert _github(fake_gh)["prs"]["factory/ready-t01"]["state"] == "OPEN"


def test_setup_check_two_boards_one_pr_and_a_gone_pid(two_boards, fake_gh):
    """Setup check, independent of the stuck cases: both boards track the same PR at one head, a
    repo with no land records fetches an empty snapshot, and the pid the gone case uses names no
    running process."""
    repo, first, second = two_boards
    head, url = _live_pr(repo, first, fake_gh, "ready-t01")
    row = _mirror(repo, second, "ready-t01", url, head)
    assert (row["pr_url"], row["candidate_sha"], row["branch"]) == \
        (url, head, "factory/ready-t01")
    assert landstate.fetch(repo) == landstate.Snapshot()
    assert pid_alive(GONE_PID) is False


# ------------------------------------------------------------------ the eight stuck cases


def test_a_reviewers_change_request_needs_you(stuck_land, home, fake_gh, monkeypatch, capsys):
    """A PR a reviewer asked changes of needs a person, named by who asked.

    The task is changes_requested with no lander hold -- a reviewer's request, not the lander's
    own -- so its record is the catalogue's `review`: the reviewers' logins in the reason, and a
    next step that says to run the task again or answer on the PR. The lander never reviews it,
    the pass ends with its block, and its PR carries the one land comment and the label. The
    lander's own hold of another PR is not a review: whatever its own case is, it is never `review`.
    """
    repo = stuck_land
    head, url = _live_pr(repo, home, fake_gh, "review-t01")
    _passing_gates(home, "review-t01", head)
    head_hold, _url_hold = _live_pr(repo, home, fake_gh, "hold-t01")
    _passing_gates(home, "hold-t01", head_hold)
    _land_hold(home, "hold-t01", head_hold)          # the lander's own hold, for contrast
    open_db(home).update("hold-t01", pid=os.getpid())   # its rework is already running: land starts none
    state = _github(fake_gh)
    state["prs"]["factory/review-t01"]["reviews"] = [
        {"id": 1, "user": {"login": "alice"}, "state": "CHANGES_REQUESTED", "commit_id": head},
        {"id": 2, "user": {"login": "bob"}, "state": "CHANGES_REQUESTED", "commit_id": head},
    ]
    fake_gh.write_text(json.dumps(state))
    open_db(home).update("review-t01", status="changes_requested", land_hold=None,
                         note="a review requests changes (@alice, @bob): "
                              "`factory run review-t01` addresses them")
    calls = _scripted_lander(monkeypatch, "MERGE")

    assert main(["land", *NO_SANDBOX]) == 0
    assert not calls                     # a reviewer's change request is never the lander's to review

    snap = landstate.fetch(repo)
    record = snap.tasks["review-t01"]
    assert (record.state, record.code) == ("you", "review")
    assert "alice" in record.reason and "bob" in record.reason
    assert record.reason.endswith("requested changes.")
    assert record.next_step == ("Run `factory run review-t01` to address the review, "
                                "or answer it on #1.")

    held = snap.tasks["hold-t01"]        # the lander's hold is its own case, never a review
    assert held.code != "review"

    out = capsys.readouterr()
    lines = (out.out + out.err).rstrip("\n").splitlines()
    tail = [re.sub(rf"^{STAMP} ", "", line) for line in lines[-3:]]
    assert tail == [f"NEEDS YOU review-t01 {url}", f"    why:    {record.reason}",
                    f"    do:     {record.next_step}"]

    pr = _github(fake_gh)["prs"]["factory/review-t01"]
    comments = [c["body"] for c in pr["issue_comments"]]
    assert len(comments) == 1
    assert comments[0].startswith("<!-- factory-land ")
    assert "## factory land: needs you" in comments[0]
    assert record.reason in comments[0] and record.next_step in comments[0]
    assert [label["name"] for label in pr["labels"]] == [landstate.LABEL]


def test_no_verdict_twice_needs_you_on_every_board(two_boards, fake_gh, monkeypatch, capsys):
    """Two verdict-less reviews of one head need a person on every board, whichever land made them.

    Each verdict-less lander review adds 1 to the record's no_verdict for its head, through
    landstate.write_task, so the count is every land's: after one review the PR is not yet a
    person's, after two the record is the catalogue's `no_verdict` -- and the second board's land,
    which never reviewed that head, does not review it either.
    """
    repo, first, second = two_boards
    head, url = _live_pr(repo, first, fake_gh, "ready-t01")
    _passing_gates(first, "ready-t01", head)
    _mirror(repo, second, "ready-t01", url, head)
    _passing_gates(second, "ready-t01", head)
    calls = _scripted_lander(monkeypatch, None)       # the lander never gives a verdict

    code, _ = _pass(monkeypatch, first, capsys)      # board A reviews the head once
    assert code == 0 and [c["head"] for c in calls] == [head]
    record = landstate.fetch(repo).tasks["ready-t01"]
    assert record.state != "you"                     # one review is one retry away
    assert record.counts.no_verdict == {head: 1}

    code, _ = _pass(monkeypatch, first, capsys)      # board A reviews it a second time
    assert code == 0 and len(calls) == 2
    record = landstate.fetch(repo).tasks["ready-t01"]
    assert record.counts.no_verdict == {head: 2}
    why, do = handoff.describe("no_verdict", task_id="ready-t01", head=head, pr_url=url, trunk=TRUNK)
    assert (record.state, record.code, record.reason, record.next_step) == \
        ("you", "no_verdict", why, do)

    # board B never reviewed that head: the shared count says no land reviews it again
    code, text = _pass(monkeypatch, second, capsys)
    assert code == 0 and len(calls) == 2
    assert open_db(second).conn.execute(
        "SELECT COUNT(*) FROM runs WHERE role='land' AND step='review'").fetchone()[0] == 0
    record = landstate.fetch(repo).tasks["ready-t01"]
    assert (record.state, record.code) == ("you", "no_verdict")
    assert record.counts.no_verdict == {head: 2}     # whoever made the reviews, the count is shared
    assert _needs_you(text, "ready-t01", url)


def test_a_merge_refused_twice_needs_you_and_land_keeps_retrying(two_boards, fake_gh, monkeypatch,
                                                                 capsys):
    """A merge GitHub refuses twice in a row needs a person, and land keeps trying it.

    A refused merge sets the record's refused to the head, GitHub's message and the passes in a
    row that refused it -- the count every land shares, so one land's refusal and another's are
    two. At one pass the record waits with the message; at two it is the catalogue's `refused`. A
    new head clears the count, a successful merge ends the case, and every pass tried the merge.
    """
    repo, first, second = two_boards
    head, url = _live_pr(repo, first, fake_gh, "ready-t01")
    _passing_gates(first, "ready-t01", head)
    _mirror(repo, second, "ready-t01", url, head)
    _passing_gates(second, "ready-t01", head)
    calls = _scripted_lander(monkeypatch, "MERGE")

    state = _github(fake_gh)                 # GitHub refuses board A's land its merge
    state["refuse_merges"] = [1]
    fake_gh.write_text(json.dumps(state))
    code, text = _pass(monkeypatch, first, capsys)
    assert code == 1 and "Pull Request is not mergeable" in text
    record = landstate.fetch(repo).tasks["ready-t01"]
    assert (record.state, record.code, record.next_step) == ("waits", "waits", None)
    assert "Pull Request is not mergeable" in record.reason
    refused = record.counts.refused
    assert (refused["head"], refused["passes"]) == (head, 1)
    assert "Pull Request is not mergeable" in refused["message"]

    state = _github(fake_gh)                 # board B's land tries the same merge: refused again
    state["refuse_merges"] = [1]
    fake_gh.write_text(json.dumps(state))
    code, text = _pass(monkeypatch, second, capsys)
    assert code == 1 and "Pull Request is not mergeable" in text
    record = landstate.fetch(repo).tasks["ready-t01"]
    assert (record.state, record.code) == ("you", "refused")
    assert record.reason.startswith(f"GitHub refused to merge {head[:12]} twice: ")
    assert "Pull Request is not mergeable" in record.reason
    assert record.next_step == ("Check #1 and main's branch protection on GitHub, "
                                "and merge it yourself once GitHub allows it.")
    refused = record.counts.refused
    assert (refused["head"], refused["passes"]) == (head, 2)
    assert "Pull Request is not mergeable" in refused["message"]
    assert _needs_you(text, "ready-t01", url)
    assert len(_github(fake_gh)["prs"]["factory/ready-t01"]["issue_comments"]) == 1

    merges = _merge_calls(fake_gh)           # land tried the merge on every pass so far
    assert len(merges) == 2 and all(f"sha={head}" in c for c in merges)

    # a new head clears the count: the next refusal there is that head's first
    new_head = _next_head(repo, fake_gh, "ready-t01")
    for board in (first, second):
        open_db(board).update("ready-t01", candidate_sha=new_head, pid=None)
        _passing_gates(board, "ready-t01", new_head)
    state = _github(fake_gh)
    state["refuse_merges"] = [1]
    fake_gh.write_text(json.dumps(state))
    code, text = _pass(monkeypatch, first, capsys)
    assert code == 1 and "Pull Request is not mergeable" in text
    refused = landstate.fetch(repo).tasks["ready-t01"].counts.refused
    assert (refused["head"], refused["passes"]) == (new_head, 1)

    # GitHub allows it again: land merges, and the merged PR carries no record
    code, _ = _pass(monkeypatch, second, capsys)
    assert code == 0
    assert _github(fake_gh)["prs"]["factory/ready-t01"]["state"] == "MERGED"
    assert "ready-t01" not in landstate.fetch(repo).tasks
    merges = _merge_calls(fake_gh)           # one merge try per pass, on every board
    assert len(merges) == 4
    assert all(f"sha={head}" in c for c in merges[:2])
    assert all(f"sha={new_head}" in c for c in merges[2:])


def test_missing_checks_need_you_after_ten_minutes(stuck_land, home, fake_gh, monkeypatch, capsys):
    """A head with no CI checks waits ten minutes, then needs a person -- the PR's record and the
    trunk's board case alike.

    While land.require_checks is on, a PR head with no checks waits on a clock that starts with
    its record, and keeps waiting on that same clock; once the clock is ten or more minutes old
    the record is the catalogue's `no_checks`, saying how long. The trunk's own head without
    checks never blocks a merge in this pass, but its instance record clocks it, and after ten
    minutes on that clock `handoff.board_cases` reports `trunk_no_checks`.
    """
    repo = stuck_land
    _checked_config(repo)
    _set_commit_checks(fake_gh, _tip(repo, TRUNK), runs=[_check("tests")])  # the trunk is green
    head, url = _live_pr(repo, home, fake_gh, "slow-t01")
    _sync_head(fake_gh, "slow-t01", head, rollup=[])       # no CI checks on its head
    _scripted_lander(monkeypatch, "MERGE")

    assert main(["land", *NO_SANDBOX]) == 0               # under ten minutes: it waits
    record = landstate.fetch(repo).tasks["slow-t01"]
    assert (record.state, record.code, record.next_step) == ("waits", "waits", None)
    assert record.reason.endswith("no CI checks on its head yet.")
    started = record.since
    assert (dt.datetime.now(dt.timezone.utc) - _when(started)).total_seconds() < 120

    assert main(["land", *NO_SANDBOX]) == 0               # still under ten minutes: the same clock
    record = landstate.fetch(repo).tasks["slow-t01"]
    assert (record.state, record.code) == ("waits", "waits")
    assert record.since == started

    was = landstate.fetch(repo).tasks["slow-t01"]         # ten minutes on the record's own clock
    _push_record(repo, replace(was, since=_at(11 * 60)), "refs/factory/land/tasks/slow-t01")
    assert main(["land", *NO_SANDBOX]) == 0
    record = landstate.fetch(repo).tasks["slow-t01"]
    why, do = handoff.describe("no_checks", task_id="slow-t01", head=head, pr_url=url,
                               trunk=TRUNK, minutes=11)
    assert (record.state, record.code, record.reason, record.next_step) == \
        ("you", "no_checks", why, do)
    assert record.since == _at(11 * 60)                   # the same clock, not a new one
    out = capsys.readouterr()
    assert _needs_you(out.out + out.err, "slow-t01", url)

    # a ready PR lands; its merge commit has no checks, so the trunk's own head has none either
    head_ready, _url_ready = _live_pr(repo, home, fake_gh, "ready-t01")
    _passing_gates(home, "ready-t01", head_ready)
    assert main(["land", *NO_SANDBOX]) == 0
    instance = landstate.fetch(repo).instances[claims.board_id(home)]
    trunk = _tip(repo, TRUNK)
    assert (instance.trunk_state, instance.trunk_sha) == ("none", trunk)
    went_dark = instance.trunk_since
    assert (dt.datetime.now(dt.timezone.utc) - _when(went_dark)).total_seconds() < 120
    out = capsys.readouterr()
    assert f"has no checks at {trunk[:7]}" in out.out + out.err

    assert main(["land", *NO_SANDBOX]) == 0               # a later pass at the same head
    instance = landstate.fetch(repo).instances[claims.board_id(home)]
    assert instance.trunk_since == went_dark              # the clock of the head's first pass

    # the board's case, on the same ten-minute rule, from the instance record's trunk_since
    assert handoff.board_cases([instance], 1, dt.datetime.now(dt.timezone.utc)) == []
    cases = handoff.board_cases([instance], 1, _when(went_dark) + dt.timedelta(minutes=12))
    why, do = handoff.describe("trunk_no_checks", trunk=TRUNK, trunk_sha=trunk, minutes=12)
    assert cases == [("trunk_no_checks", why, do)]


def test_a_failed_or_gone_pr_task_needs_you(stuck_land, home, fake_gh, monkeypatch, capsys):
    """A PR task whose run failed, and one whose run is gone, need a person -- and no fix starts.

    A failed run's record is the catalogue's `failed`, carrying the first line of its note; a task
    in an active status whose process no longer exists is `gone`, carrying the pid. Neither is
    ever a fix for land to start: the pass starts no run of any kind.
    """
    repo = stuck_land
    head_failed, url_failed = _live_pr(repo, home, fake_gh, "failed-t01")
    head_gone, url_gone = _live_pr(repo, home, fake_gh, "gone-t01")
    db = open_db(home)
    db.update("failed-t01", status="failed", pid=None,
              note="The run failed: the gates did not pass\n\nThe detail follows")
    db.update("gone-t01", status="building", pid=GONE_PID)
    before = {tid: len(db.conn.execute("SELECT * FROM runs WHERE task_id=?", (tid,)).fetchall())
              for tid in ("failed-t01", "gone-t01")}

    # the judgement a pass and a dry run both make, read straight from the board
    rows = {tid: open_db(home).task(tid) for tid in ("failed-t01", "gone-t01")}
    entries = [(TASKS[tid], rows[tid], cli._pr_state(rows[tid]["pr_url"]))
               for tid in ("failed-t01", "gone-t01")]
    records = land.handoff_records(open_db(home), C.load(repo), entries, {}, board="this-board")
    failed = records["failed-t01"]
    why, do = handoff.describe("failed", task_id="failed-t01", head=head_failed, pr_url=url_failed,
                               trunk=TRUNK, note="The run failed: the gates did not pass")
    assert (failed.state, failed.code, failed.reason, failed.next_step) == ("you", "failed", why, do)
    gone = records["gone-t01"]
    why, do = handoff.describe("gone", task_id="gone-t01", head=head_gone, pr_url=url_gone,
                               trunk=TRUNK, pid=GONE_PID)
    assert (gone.state, gone.code, gone.reason, gone.next_step) == ("you", "gone", why, do)

    # the live pass shares the failed record, and starts no fix for either task
    _scripted_lander(monkeypatch, "MERGE")
    assert main(["land", *NO_SANDBOX]) == 0
    record = landstate.fetch(repo).tasks["failed-t01"]
    assert (record.state, record.code, record.reason, record.next_step) == \
        ("you", "failed", failed.reason, failed.next_step)
    db = open_db(home)
    after = {tid: len(db.conn.execute("SELECT * FROM runs WHERE task_id=?", (tid,)).fetchall())
             for tid in ("failed-t01", "gone-t01")}
    assert after == before                  # neither a fix nor any other run was started
    assert all(db.task(tid)["land_fixes"] == 0 for tid in ("failed-t01", "gone-t01"))

    out = capsys.readouterr()
    text = out.out + out.err
    assert _needs_you(text, "failed-t01", url_failed)
    assert f"    why:    {failed.reason}" in text
    assert f"    do:     {failed.next_step}" in text
    comments = [c["body"] for c in _github(fake_gh)["prs"]["factory/failed-t01"]["issue_comments"]
                if c["body"].startswith("<!-- factory-land ")]
    assert len(comments) == 1
    assert "## factory land: needs you" in comments[0] and failed.reason in comments[0]


def test_a_red_trunk_links_its_failed_checks(stuck_land, home, fake_gh, monkeypatch, capsys):
    """A red trunk's instance record links each failed check to its GitHub page.

    The failed checks come from both places GitHub reports them -- a check run's html_url and a
    status's target_url -- and the board's trunk case names them, so a person can click through
    to the failure. A red trunk is never the pass's to review or merge.
    """
    repo = stuck_land
    head, _url = _live_pr(repo, home, fake_gh, "slow-t01")
    _sync_head(fake_gh, "slow-t01", head, rollup=[])
    trunk = _tip(repo, TRUNK)
    _set_commit_checks(fake_gh, trunk,
                       runs=[dict(_check("factory / build", conclusion="FAILURE"),
                                  html_url="https://github.test/demo/demo/runs/101")],
                       statuses=[{"context": "factory / e2e", "state": "failure",
                                  "target_url": "https://ci.example.test/builds/7"}])
    calls = _scripted_lander(monkeypatch, "MERGE")

    assert main(["land", *NO_SANDBOX]) == 0
    out = capsys.readouterr()
    text = out.out + out.err
    assert re.search(rf"{TRUNK} is red at {trunk[:7]}\w*", text)
    assert "factory / build" in text and "factory / e2e" in text
    assert not calls                              # a red trunk is not the pass's to review

    instance = landstate.fetch(repo).instances[claims.board_id(home)]
    assert (instance.trunk_state, instance.trunk_sha) == ("red", trunk)
    assert set(instance.trunk_failed) == {
        ("factory / build", "https://github.test/demo/demo/runs/101"),
        ("factory / e2e", "https://ci.example.test/builds/7")}

    cases = handoff.board_cases([instance], 1, dt.datetime.now(dt.timezone.utc))
    why, do = handoff.describe("trunk_red", trunk=TRUNK, trunk_sha=trunk,
                               trunk_failed=instance.trunk_failed,
                               trunk_commit=instance.trunk_commit)
    assert cases == [("trunk_red", why, do)]
    assert "factory / build" in why and "factory / e2e" in why


def test_a_red_trunk_names_the_commit_that_turned_it_red(stuck_land, home, fake_gh, monkeypatch,
                                                         capsys):
    """A red trunk's instance record names the commit that turned it red, and when it did.

    A head whose subject ends in a PR number is that PR's task: `landed by factory land` when the
    board's task for that PR has a land merge run, `merged by a person` when it does not. Any
    other head is its own short sha and subject. trunk_since says when the trunk first turned red
    at that head: a later pass at the same head keeps it, a new head starts a new clock.
    """
    repo = stuck_land
    head_ready, _url_ready = _live_pr(repo, home, fake_gh, "ready-t01")
    _passing_gates(home, "ready-t01", head_ready)
    head_review, _url_review = _live_pr(repo, home, fake_gh, "review-t01")
    _sync_head(fake_gh, "review-t01", head_review, rollup=_running_ci())   # never in land's way
    _scripted_lander(monkeypatch, "MERGE")

    assert main(["land", *NO_SANDBOX]) == 0        # pass 1: land merges ready-t01 (PR #1)
    assert _github(fake_gh)["prs"]["factory/ready-t01"]["state"] == "MERGED"
    assert len(open_db(home).conn.execute(
        "SELECT * FROM runs WHERE task_id='ready-t01' AND role='land' AND outcome='merged'"
    ).fetchall()) == 1                            # ... so its task has a land merge run

    # a GitHub-shaped merge commit for a PR factory land merged, red at its head
    red_a = _craft(repo, "Add the greeting module (#1)")
    _set_commit_checks(fake_gh, red_a, runs=[_check("tests", conclusion="FAILURE")])
    assert main(["land", *NO_SANDBOX]) == 0
    instance = landstate.fetch(repo).instances[claims.board_id(home)]
    assert (instance.trunk_state, instance.trunk_sha) == ("red", red_a)
    assert instance.trunk_commit == f"{red_a[:12]} is #1 (ready-t01), landed by factory land"
    first_red = instance.trunk_since
    assert (dt.datetime.now(dt.timezone.utc) - _when(first_red)).total_seconds() < 120

    assert main(["land", *NO_SANDBOX]) == 0        # the same red head again
    instance = landstate.fetch(repo).instances[claims.board_id(home)]
    assert instance.trunk_since == first_red       # when the trunk FIRST turned red at that head

    # a merge commit for a PR no land merged: a person merged it, and the clock restarts
    time.sleep(1.1)                    # the new head's clock is a later second than the old one's
    red_b = _craft(repo, "A change a person merged (#2)")
    _set_commit_checks(fake_gh, red_b, runs=[_check("tests", conclusion="FAILURE")])
    assert main(["land", *NO_SANDBOX]) == 0
    instance = landstate.fetch(repo).instances[claims.board_id(home)]
    assert (instance.trunk_state, instance.trunk_sha) == ("red", red_b)
    assert instance.trunk_commit == f"{red_b[:12]} is #2 (review-t01), merged by a person"
    assert _when(instance.trunk_since) > _when(first_red)

    # a head no PR number names: the short sha and the subject themselves
    red_c = _craft(repo, "hotfix: quiet a flaky test")
    _set_commit_checks(fake_gh, red_c, runs=[_check("tests", conclusion="FAILURE")])
    assert main(["land", *NO_SANDBOX]) == 0
    instance = landstate.fetch(repo).instances[claims.board_id(home)]
    assert (instance.trunk_state, instance.trunk_sha) == ("red", red_c)
    assert instance.trunk_commit == f'{red_c[:12]} is "hotfix: quiet a flaky test"'

    # the board's trunk case carries the commit that turned it red
    cases = handoff.board_cases([instance], 1, dt.datetime.now(dt.timezone.utc))
    why, do = handoff.describe("trunk_red", trunk=TRUNK, trunk_sha=red_c,
                               trunk_failed=instance.trunk_failed,
                               trunk_commit=instance.trunk_commit)
    assert cases == [("trunk_red", why, do)]
    assert f'{red_c[:12]} is "hotfix: quiet a flaky test"' in why


def test_land_records_the_open_promotion_pr(stuck_land, home, fake_gh, monkeypatch):
    """Each pass records the open promotion PR from the trunk into land.release, when one is open.

    The pass that merges opens the promotion PR only after its own record is written, so that
    pass records none; the next pass records the PR's url and the landed tasks it lists, with one
    gh call to find it. When GitHub will not answer, the previous values stand.
    """
    repo = stuck_land
    git(repo, "push", "-q", "origin", f"{TRUNK}:refs/heads/release")   # the release branch
    head_first, _ = _live_pr(repo, home, fake_gh, "ready-t01")
    head_second, _ = _live_pr(repo, home, fake_gh, "ready-t02")
    _passing_gates(home, "ready-t01", head_first)
    _passing_gates(home, "ready-t02", head_second)
    _scripted_lander(monkeypatch, "MERGE", "MERGE")

    assert main(["land", *NO_SANDBOX]) == 0        # pass 1: both PRs land, promote opens the PR
    assert _github(fake_gh)["prs"]["factory/ready-t01"]["state"] == "MERGED"
    assert _github(fake_gh)["prs"]["factory/ready-t02"]["state"] == "MERGED"
    promotion = _github(fake_gh)["prs"][TRUNK]
    assert (promotion["state"], promotion["base"]) == ("OPEN", "release")
    instance = landstate.fetch(repo).instances[claims.board_id(home)]
    assert (instance.promotion_url, instance.promotion_tasks) == (None, 0)   # not open yet

    before = len(_github(fake_gh)["calls"])       # pass 2 merges nothing, and records the PR
    assert main(["land", *NO_SANDBOX]) == 0
    listings = [c for c in _github(fake_gh)["calls"][before:] if c[:2] == ["pr", "list"]]
    assert len(listings) <= 2                      # the refresh's own listing, and one lookup
    instance = landstate.fetch(repo).instances[claims.board_id(home)]
    assert instance.promotion_url == promotion["url"]
    assert instance.promotion_tasks == 2           # it lists both landed tasks

    state = _github(fake_gh)                       # GitHub will not answer the lookup
    state["prs"] = None
    fake_gh.write_text(json.dumps(state))
    assert main(["land", *NO_SANDBOX]) == 0
    instance = landstate.fetch(repo).instances[claims.board_id(home)]
    assert (instance.promotion_url, instance.promotion_tasks) == (promotion["url"], 2)
