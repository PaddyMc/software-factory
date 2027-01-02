"""Land's hold and fix caps count across every land instance (land-handoffs-t04).

Two boards -- two FACTORY_HOMEs -- track the same open PRs against one bare origin and one fake
GitHub. The counts that decide the caps live in the task's shared land record, so what one land
holds or fixes is seen by every land: each pass first copies the fetched record's counts onto its
own board row (land_holds as the number of held heads, land_fixes as the fix count, each the
larger of the board's and the record's), a lander HOLD adds its head to the record before the hold
is posted, `Fixes.start` counts its fix in the record before it launches and never past
land.max_fixes, and a fresh build of the task deletes the record, as it zeroes the board's counts.
A task with board counts but no record -- a PR from before the shared counts -- gets a record
holding them on the first pass that sees it.
"""

import datetime as dt
import json
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from conftest import git, plan_text
from factory import agents, factory_home, handoff, land, landstate, scheduler
from factory.cli import main
from factory.contracts import parse_text
from factory.db import open_db
from test_land import _github, _live_pr, _passing_gates, _scripted_lander, _sync_head

SANDBOX = [] if shutil.which("bwrap") else ["--no-sandbox"]


def _contract(tid):
    return (f"- id: {tid}\n"
            f"  goal: \"Goal for {tid}\"\n"
            "  spec_refs: []\n"
            "  depends_on: []\n"
            "  non_goals: []\n"
            "  acceptance: [\"Done\"]\n"
            "  verification: [\"true\"]\n"
            "  risk: low\n")


PLAN_BODY = _contract("demo-t01") + _contract("demo-t02")
TASKS = parse_text(plan_text(PLAN_BODY), "docs/plans/demo/demo.md")


def _config(max_holds=2, max_fixes=2):
    """The land config both boards share: the caps under test are its max_holds and max_fixes."""
    return ("trunk: main\n"
            "land:\n"
            "  release: release\n"
            "  require_checks: false\n"
            f"  max_holds: {max_holds}\n"
            f"  max_fixes: {max_fixes}\n"
            "  fix_parallel: 2\n"
            "  fix_max_cost: 3.0\n")


@pytest.fixture
def boards(tmp_path, repo, home, fake_gh, monkeypatch):
    """One bare origin and one fake GitHub, with two boards (two FACTORY_HOMEs) tracking the same
    plan: every land pass a test runs picks its board by pointing FACTORY_HOME at it."""
    monkeypatch.chdir(repo)
    (repo / ".factory/config.yaml").write_text(_config())
    (repo / "docs/plans/demo/demo.md").write_text(plan_text(PLAN_BODY))
    second = tmp_path / "factory-home-b"
    second.mkdir()
    for board in (home, second):
        db = open_db(board)
        for task in TASKS:
            db.upsert_task(task)
    fake_gh.write_text(json.dumps({"calls": [], "prs": {},
                                   "origin": git(repo, "remote", "get-url", "origin")}))
    return repo, home, second


def _mirror(repo, home, tid, url, head, *, status="pr_open", note=None, **fields):
    """The same PR on another board's row, as a second maintainer's `factory status --refresh`
    would have taken it up from GitHub."""
    open_db(home).update(tid, status=status, branch=f"factory/{tid}", pr_url=url,
                         candidate_sha=head, base_ref="main",
                         base_sha=git(repo, "rev-parse", "main"), trunk="main",
                         stacked_on=None, note=note, **fields)
    return open_db(home).task(tid)


def _pass(monkeypatch, board, capsys):
    """One land pass on one board: FACTORY_HOME picks the board whose land runs it."""
    monkeypatch.setenv("FACTORY_HOME", str(board))
    capsys.readouterr()
    code = main(["land", "--no-sandbox"])
    text = capsys.readouterr()
    return code, text.out + text.err


def _launches(monkeypatch, pid=999999):
    """Every fix launch of either board's pass, in order. A launched child claims its own board's
    pid slot, as a real `factory run` child does, and reports itself finished."""
    launched = []

    def default_launch(root):
        def launch(task_id, args):
            open_db(factory_home()).update(task_id, pid=pid)
            launched.append(task_id)
            return SimpleNamespace(returncode=0, pid=pid, poll=lambda: 0)
        return launch

    monkeypatch.setattr(scheduler, "default_launch", default_launch)
    return launched


def _new_head(repo, fake_gh, tid):
    """The PR's next head: one more commit pushed to its branch, as a finished fix leaves it."""
    branch = f"factory/{tid}"
    git(repo, "checkout", "-q", branch)
    (repo / "src" / f"{tid}.txt").write_text("the fix's head\n")
    git(repo, "add", f"src/{tid}.txt")
    git(repo, "commit", "-q", "-m", f"fix {tid}")
    head = git(repo, "rev-parse", "HEAD")
    git(repo, "push", "-q", "origin", branch)
    git(repo, "checkout", "-q", "main")
    _sync_head(fake_gh, tid, head)
    return head


def _publish(repo, task_id, *, head, holds=(), fixes=0):
    """A task's shared record on origin, as an older land's pass published it."""
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    record = handoff.Handoff(
        task_id=task_id, head=head, state="waits", code="waits", reason="waits on a person",
        next_step=None, link=None, blocks=(), blocked_by=None, since=now, board="older-board",
        checked_at=now, counts=handoff.Counts(holds=tuple(holds), fixes=fixes, no_verdict={},
                                             refused=None))
    return landstate.write_task(repo, task_id, lambda old: record)


def _conflict(repo, home, fake_gh, tid, url, head):
    """A PR the board and GitHub both say conflicts with the trunk."""
    state = _github(fake_gh)
    state["prs"][f"factory/{tid}"]["mergeable"] = "CONFLICTING"
    fake_gh.write_text(json.dumps(state))
    note = f"its PR conflicts with main: `factory run {tid}` resolves it"
    open_db(home).update(tid, status="conflict", note=note)
    return note


# ------------------------------------------------------------- setup checks, no shared counts needed

def test_setup_check_a_published_record_round_trips(boards):
    """Setup check, independent of the shared counts: _publish puts one record on origin that
    landstate.fetch reads back with its counts, on the base implementation as on any other."""
    repo, _home_a, _home_b = boards
    written = _publish(repo, "demo-t01", head="e" * 40, holds=("f" * 40,), fixes=2)
    fetched = landstate.fetch(repo).tasks["demo-t01"]
    assert fetched.task_id == "demo-t01"
    assert fetched.counts == written.counts
    assert fetched.counts.fixes == 2 and fetched.counts.holds == ("f" * 40,)


def test_setup_check_two_boards_see_one_pr(boards, fake_gh, monkeypatch, capsys):
    """Setup check, independent of the shared counts: both boards' rows track one PR at one head
    against one origin, both boards' dry runs report it blocked the same way, and a repo with no
    shared records fetches an empty snapshot."""
    repo, home_a, home_b = boards
    head, url = _live_pr(repo, home_a, fake_gh, "demo-t01")
    note = _conflict(repo, home_a, fake_gh, "demo-t01", url, head)
    _mirror(repo, home_b, "demo-t01", url, head, status="conflict", note=note)
    row_a, row_b = open_db(home_a).task("demo-t01"), open_db(home_b).task("demo-t01")
    assert (row_a["pr_url"], row_a["candidate_sha"], row_a["status"]) == (url, head, "conflict")
    assert (row_b["pr_url"], row_b["candidate_sha"], row_b["status"]) == \
        (row_a["pr_url"], row_a["candidate_sha"], row_a["status"])
    lines = []
    for board in (home_a, home_b):
        monkeypatch.setenv("FACTORY_HOME", str(board))
        capsys.readouterr()
        assert main(["land", "--dry-run"]) == 0
        text = capsys.readouterr().out
        lines.append(next(line for line in text.splitlines() if line.startswith("demo-t01")))
    assert lines[0] == lines[1] and "would fix: a conflict with main" in lines[0]
    assert landstate.fetch(repo) == landstate.Snapshot()


def test_setup_check_a_fixed_pr_moves_to_a_new_head(boards, fake_gh):
    """Setup check, independent of the shared counts: _new_head pushes one commit to the PR's
    branch, origin carries it, and the PR state names it green and mergeable -- the finished
    fix the hold-cap tests replay between two heads."""
    repo, home_a, _home_b = boards
    head1, _url = _live_pr(repo, home_a, fake_gh, "demo-t01")
    head2 = _new_head(repo, fake_gh, "demo-t01")
    assert head2 != head1
    assert git(repo, "rev-parse", "factory/demo-t01") == head2      # the branch carries the fix
    pr = _github(fake_gh)["prs"]["factory/demo-t01"]
    assert pr["headRefOid"] == head2 and pr["mergeable"] == "MERGEABLE"
    assert [(c["conclusion"], c["status"]) for c in pr["statusCheckRollup"]] == \
        [("SUCCESS", "COMPLETED")] * 2                              # green at the new head


# ---------------------------------------------------------------- the five shared-count tests

def test_two_boards_share_one_fix_cap(boards, fake_gh, monkeypatch, capsys):
    """One fix cap across two boards: the fix board A starts is counted in the shared record
    before it launches, so board B's pass starts no second fix and the task takes today's
    fix_cap path -- its row carries the shared count, one cap note, one cap comment. A shared
    write that fails starts nothing that pass."""
    repo, home_a, home_b = boards
    (repo / ".factory/config.yaml").write_text(_config(max_fixes=1))
    launched = _launches(monkeypatch)
    head, url = _live_pr(repo, home_a, fake_gh, "demo-t01")
    _conflict(repo, home_a, fake_gh, "demo-t01", url, head)
    _mirror(repo, home_b, "demo-t01", url, head, status="conflict",
            note="its PR conflicts with main: `factory run demo-t01` resolves it")

    code, text = _pass(monkeypatch, home_a, capsys)        # board A starts the one fix allowed
    assert code == 0 and "demo-t01: fixing a conflict with main" in text
    assert launched == ["demo-t01"]
    assert landstate.fetch(repo).tasks["demo-t01"].counts.fixes == 1

    code, text = _pass(monkeypatch, home_b, capsys)        # board B starts none: the cap is shared
    assert code == 0 and "demo-t01: human: fixed 1 times by factory land" in text
    assert launched == ["demo-t01"] and "demo-t01: fixing" not in text
    row_b = open_db(home_b).task("demo-t01")
    assert row_b["land_fixes"] == 1                        # its row carries the shared count
    assert row_b["note"] == land.fix_cap_note(row_b)
    record = landstate.fetch(repo).tasks["demo-t01"]
    assert (record.code, record.state) == ("fix_cap", "you") and record.counts.fixes == 1
    comments = _github(fake_gh)["prs"]["factory/demo-t01"]["issue_comments"]
    assert sum("fixed 1 times by factory land" in c["body"] for c in comments) == 1

    # demo-t02 is below the cap; a shared write that fails starts nothing that pass
    head2, url2 = _live_pr(repo, home_b, fake_gh, "demo-t02")
    _conflict(repo, home_b, fake_gh, "demo-t02", url2, head2)

    def unreachable(root, task_id, update, remote="origin"):
        raise landstate.LandStateError(f"{task_id}'s land record is unreachable")

    monkeypatch.setattr(landstate, "write_task", unreachable)
    code, text = _pass(monkeypatch, home_b, capsys)
    assert code == 0                                       # the pass goes on
    assert launched == ["demo-t01"]                        # nothing started for demo-t02
    assert open_db(home_b).task("demo-t02")["land_fixes"] == 0


def test_two_boards_share_one_hold_cap(boards, fake_gh, monkeypatch, capsys):
    """One hold cap across two boards: board A holds the first head, board B holds the next, and
    every board then carries the shared count -- past land.max_holds, board A's own pass reports
    hold_cap from the record's count of held heads alone, without reviewing again."""
    repo, home_a, home_b = boards
    (repo / ".factory/config.yaml").write_text(_config(max_holds=1))
    head1, url = _live_pr(repo, home_a, fake_gh, "demo-t01")
    _passing_gates(home_a, "demo-t01", head1)
    _mirror(repo, home_b, "demo-t01", url, head1)
    _scripted_lander(monkeypatch, "HOLD", "HOLD")

    code, text = _pass(monkeypatch, home_a, capsys)        # board A holds the first head
    assert code == 0 and "demo-t01: HOLD at" in text
    assert open_db(home_a).task("demo-t01")["land_holds"] == 1
    assert landstate.fetch(repo).tasks["demo-t01"].counts.holds == (head1,)

    head2 = _new_head(repo, fake_gh, "demo-t01")           # the fix the hold started, finished
    for board in (home_a, home_b):
        open_db(board).update("demo-t01", candidate_sha=head2, pid=None)
    for board in (home_a, home_b):
        _passing_gates(board, "demo-t01", head2)

    code, text = _pass(monkeypatch, home_b, capsys)        # board B holds the second head
    assert code == 0 and "demo-t01: HOLD at" in text
    row_b = open_db(home_b).task("demo-t01")
    assert row_b["land_holds"] == 2                       # one hold per board, one shared count
    assert row_b["note"] == ("held 2 times by the lander: merge it, close it, or "
                             "`factory run demo-t01 --force` to rebuild")
    record = landstate.fetch(repo).tasks["demo-t01"]
    assert (record.code, record.state) == ("hold_cap", "you")
    assert tuple(sorted(record.counts.holds)) == tuple(sorted((head1, head2)))

    code, text = _pass(monkeypatch, home_a, capsys)        # board A judges from the shared count
    assert code == 0 and "demo-t01: human: held 2 times by the lander" in text
    assert open_db(home_a).task("demo-t01")["land_holds"] == 2   # board A held once, B's hold reached it
    assert tuple(sorted(landstate.fetch(repo).tasks["demo-t01"].counts.holds)) == \
        tuple(sorted((head1, head2)))


def test_a_hold_at_one_head_counts_once(boards, fake_gh, monkeypatch, capsys):
    """Two lands' HOLDs at the same head are one hold: the head enters the record's holds once,
    and neither board's land_holds rises past the number of heads the record holds."""
    repo, home_a, home_b = boards
    (repo / ".factory/config.yaml").write_text(_config(max_holds=2))
    head, url = _live_pr(repo, home_a, fake_gh, "demo-t01")
    for board in (home_a, home_b):
        _passing_gates(board, "demo-t01", head)
    _mirror(repo, home_b, "demo-t01", url, head)
    _scripted_lander(monkeypatch, "HOLD", "HOLD")

    code, text = _pass(monkeypatch, home_a, capsys)        # board A holds the head
    assert code == 0 and "demo-t01: HOLD at" in text
    assert open_db(home_a).task("demo-t01")["land_holds"] == 1
    assert landstate.fetch(repo).tasks["demo-t01"].counts.holds == (head,)

    code, text = _pass(monkeypatch, home_b, capsys)        # board B holds the same head
    assert code == 0 and "demo-t01: HOLD at" in text
    record = landstate.fetch(repo).tasks["demo-t01"]
    assert record.counts.holds == (head,)                 # one held head, held once
    assert open_db(home_b).task("demo-t01")["land_holds"] == 1   # the second HOLD did not count again

    code, text = _pass(monkeypatch, home_a, capsys)        # no board's count rises past it later
    assert code == 0
    assert open_db(home_a).task("demo-t01")["land_holds"] == 1
    assert landstate.fetch(repo).tasks["demo-t01"].counts.holds == (head,)


def test_a_fresh_build_resets_the_shared_counts(boards, monkeypatch, capsys):
    """A fresh build of the task deletes its shared record before its first agent runs, as it
    zeroes the board's land_holds and land_fixes today; a delete that fails is printed as a
    warning and the run goes on."""
    repo, home_a, _home_b = boards
    open_db(home_a).update("demo-t01", status="failed", land_holds=3, land_fixes=2, note=None,
                          pid=None, pr_url=None)
    _publish(repo, "demo-t01", head="e" * 40, holds=("f" * 40,), fixes=2)
    ref = "refs/factory/land/tasks/demo-t01"

    seen, ran = [], []

    class Agents:
        """The run's agents: they must start only after the shared record is gone."""

        def __init__(self, *args, **kwargs):
            pass

        def run(self):
            seen.append(subprocess.run(["git", "ls-remote", "origin", ref], cwd=repo,
                                       capture_output=True, text=True).stdout.strip())
            ran.append(1)
            return {"outcome": "verified"}

    monkeypatch.setattr("factory.pipeline.Pipeline", Agents)
    monkeypatch.setenv("FAKE_API_KEY", "1")
    monkeypatch.setitem(agents.PROVIDER_KEYS, "fake", "FAKE_API_KEY")

    capsys.readouterr()
    assert main(["run", "demo-t01", "--model", "fake:reset", *SANDBOX]) == 0
    row = open_db(home_a).task("demo-t01")
    assert row["land_holds"] == 0 and row["land_fixes"] == 0    # today's reset, unchanged
    assert seen == [""]                                         # the record was gone before the first agent
    assert landstate.fetch(repo).tasks == {}                    # and it is still gone after the run

    # a record that cannot be deleted is a warning; the fresh build still runs and still resets
    _publish(repo, "demo-t01", head="e" * 40, holds=("f" * 40,), fixes=2)

    def refuse(root, task_id, remote="origin"):
        raise landstate.LandStateError(f"origin refused the delete of {task_id}")

    monkeypatch.setattr(landstate, "delete_task", refuse)
    capsys.readouterr()
    assert main(["run", "demo-t01", "--force", "--no-pr", "--model", "fake:reset", *SANDBOX]) == 0
    text = "".join(capsys.readouterr())
    assert "warning" in text.lower()
    assert ran == [1, 1]                                        # both runs reached their agents
    row = open_db(home_a).task("demo-t01")
    assert row["land_holds"] == 0 and row["land_fixes"] == 0
    assert landstate.fetch(repo).tasks["demo-t01"].counts.fixes == 2   # the delete failed; it stayed


def test_board_counts_seed_a_missing_shared_record(boards, fake_gh, monkeypatch, capsys):
    """A task with counts on the board and no shared record -- a PR from before the shared counts
    -- gets a record holding them on the first pass that sees it, so a second board's pass starts
    from them too."""
    repo, home_a, home_b = boards
    (repo / ".factory/config.yaml").write_text(_config())
    launched = _launches(monkeypatch)
    head, url = _live_pr(repo, home_a, fake_gh, "demo-t01")
    _conflict(repo, home_a, fake_gh, "demo-t01", url, head)
    db = open_db(home_a)
    held = db.start_run("demo-t01", "land", db.task("demo-t01")["attempts"], step="review")
    db.finish_run(held, "hold", "src/example.py:1: an older lander hold.", sha=head)
    db.update("demo-t01", status="conflict", land_holds=1, land_fixes=2, land_hold=None, pid=None)

    code, text = _pass(monkeypatch, home_a, capsys)       # the first pass that sees it
    assert code == 0
    record = landstate.fetch(repo).tasks["demo-t01"]
    assert record.counts.fixes == 2                        # the board's fix count
    assert record.counts.holds == (head,)                  # the board's one held head
    assert (record.code, record.state) == ("fix_cap", "you")   # already at the cap, as the board says
    row_a = open_db(home_a).task("demo-t01")
    assert row_a["note"] == land.fix_cap_note(row_a)
    assert launched == []                                   # at the cap: today's fix_cap path

    _mirror(repo, home_b, "demo-t01", url, head, status="conflict",
            note="its PR conflicts with main: `factory run demo-t01` resolves it")
    code, text = _pass(monkeypatch, home_b, capsys)         # a second board starts from the record
    assert code == 0 and launched == []
    row_b = open_db(home_b).task("demo-t01")
    assert (row_b["land_fixes"], row_b["land_holds"]) == (2, 1)   # the seeded counts reached it
    assert row_b["note"] == land.fix_cap_note(row_b)
