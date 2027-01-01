"""One `factory run` per task on this board, from its first second to its last (factory/runlock.py).

A run is `queued` on the board until its first agent starts. `factory start` took a task in that gap for a ready
one and ran it again, and the second run removed the first one's worktree: the first ended in FileNotFoundError.
"""

import signal
import subprocess
import sys

import pytest

from factory import cli, contracts, runlock, scheduler, worker
from factory.cli import main
from factory.db import open_db
from fake_model import scripts
from test_land_fix import _ci_failed, _launches, fix_land  # noqa: F401
from test_pipeline import SANDBOX, SKIP, _use_model, factory_repo  # noqa: F401
from test_scheduler import IDS, _run, db  # noqa: F401
from test_worker import (Clock, Halted, Launcher, _args, _chain, _do_at, _halt_at, _origin_advances, _plans, _sha,
                         _task, board, provider_keys)  # noqa: F401


def test_a_second_run_leaves_a_starting_run_alone(factory_repo, home, fake_gh, monkeypatch, capsys):
    """The collision itself: the second run begins when the first has its worktree but no agent yet."""
    _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))
    run = ["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]
    real, second = cli.S.make, {}

    def make(wt, *args, **kwargs):
        if not second:
            second["status"] = open_db(home).task("demo-t01")["status"]
            second["code"] = main(run)
            second["said"] = capsys.readouterr().err
            second["worktree"] = (wt / ".git").exists()
        return real(wt, *args, **kwargs)

    monkeypatch.setattr(cli.S, "make", make)
    assert main(run) == 0                                     # the first run carries on to its PR
    assert second["status"] == "queued"                       # the board doesn't say it is running
    assert second["code"] == 75 and second["worktree"]
    assert "demo-t01 is already running on this board (pid " in second["said"]
    row = open_db(home).task("demo-t01")
    assert row["status"] == "pr_open" and row["pr_url"]
    assert not runlock.running(home, "demo-t01")              # released when the run ends


def test_the_lock_goes_with_its_process(home):
    """A killed run releases its task; one that is alive names its pid, whatever the board says."""
    hold = ("import sys, time; from pathlib import Path; from factory import runlock\n"
            "with runlock.hold(Path(sys.argv[1]), 't') as holder:\n"
            "    print(repr(holder), flush=True); time.sleep(300)")
    child = subprocess.Popen([sys.executable, "-c", hold, str(home)], stdout=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline().strip() == "''"
        assert runlock.running(home, "t") and not runlock.running(home, "another")
        with runlock.hold(home, "t") as holder:
            assert holder == f"pid {child.pid}"
        assert runlock.running(home, "t")                     # the refused run took nothing from it
    finally:
        child.send_signal(signal.SIGKILL)
        child.wait()
        child.stdout.close()
    assert not runlock.running(home, "t")
    with runlock.hold(home, "t") as holder:
        assert holder == ""


def test_a_look_at_the_lock_never_refuses_a_run(home, monkeypatch):
    """`running` holds the lock for an instant; a run starting in that instant waits it out."""
    with runlock.hold(home, "t"):
        pass
    look = open(home / "locks/run-t")
    runlock.fcntl.flock(look, runlock.fcntl.LOCK_SH)
    monkeypatch.setattr(runlock.time, "sleep", lambda _: look.close())
    with runlock.hold(home, "t") as holder:
        assert holder == ""


def test_the_worker_waits_for_a_run_that_is_still_starting(repo, home, board):
    """`factory run a-t01` in another terminal, still `queued`: the worker starts the rest, then a-t01 only if
    that run ends without a PR."""
    _plans(repo, alpha=_task("a-t01") + _task("a-t02"))
    board.sync(contracts.load_all(repo))
    other = runlock.hold(home, "a-t01")
    assert other.__enter__() == ""
    clock = Clock(on_sleep=_do_at(60.0, lambda: other.__exit__(None, None, None)))
    launcher = Launcher(board, clock, sha=_sha(repo), seconds=10.0)
    assert worker.run(repo, home, _args(budget=100.0), launch=launcher, clock=clock.time, sleep=clock.sleep) == 0
    assert launcher.started == ["a-t02", "a-t01"]
    assert launcher.child("a-t01").launched_at >= 60.0


def test_the_worker_does_not_update_under_a_run_that_is_still_starting(repo, home, board):
    """The checkout moves, and the worker restarts, only when no run is alive."""
    _plans(repo, alpha=_task("a-t01"))
    board.sync(contracts.load_all(repo))
    before = _sha(repo)
    merged = _origin_advances(repo, {"README.md": "moved on\n"})
    other, seen = runlock.hold(home, "a-t01"), []
    other.__enter__()
    clock = Clock(on_sleep=_chain(
        _do_at(60.0, lambda: (seen.append(_sha(repo)), other.__exit__(None, None, None))), _halt_at(120.0)))
    launcher = Launcher(board, clock, sha=merged, seconds=10.0)
    with pytest.raises(Halted):
        worker.run(repo, home, _args(budget=100.0, poll=15.0, until_idle=False), launch=launcher,
                   clock=clock.time, sleep=clock.sleep)
    assert seen == [before] and _sha(repo) == merged


def test_a_plan_run_waits_for_a_run_that_is_still_starting(db):
    """It starts no second run of the task, and its dependents wait for the one that is going."""
    other = runlock.hold(db.path.parent, "demo-t01")
    other.__enter__()

    def finish(n):
        if n == 3:
            db.update("demo-t01", status="pr_open", candidate_sha="sha", pr_url="u")
            other.__exit__(None, None, None)
    _, launched, _ = _run(db, scheduler.Plan(name="demo", tasks=IDS, parallel=3), on_loop=finish)
    assert [t for t, _ in launched] == ["demo-t03", "demo-t02"]


def test_land_spends_no_fix_on_a_pr_whose_run_is_still_starting(fix_land, home, fake_gh, monkeypatch):
    launched = _launches(monkeypatch, home)
    _ci_failed(fix_land, home, fake_gh, "demo-t02")
    with runlock.hold(home, "demo-t02"):
        assert main(["land", "--no-sandbox"]) == 0
        assert launched == [] and open_db(home).task("demo-t02")["land_fixes"] == 0
    assert main(["land", "--no-sandbox"]) == 0
    assert [tid for tid, _ in launched] == ["demo-t02"] and open_db(home).task("demo-t02")["land_fixes"] == 1
