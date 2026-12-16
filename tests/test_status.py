"""`factory status`: the compact board and its full listings (compact-status-t01).

Plain status keeps the worker line, prints each unfinished plan's unchanged summary over all its
tasks and only the task lines that need attention — running or dead tasks, open, conflicting,
CI-failing, reworked or failed PRs, and queued tasks a claim holds or whose dependencies are met —
then groups the plans with only merged or abandoned tasks into one trailing `done:` line and
closes with how many task lines it omitted. `factory status -v` (or `--verbose`) and a named plan
keep the previous full listing; `--json` is untouched by both.
"""

import datetime as dt
import json
import os
import subprocess
import sys

import pytest

from factory import claims
from factory.cli import main
from factory.contracts import parse_text
from factory.db import open_db

from conftest import plan_text

HIDDEN = " hidden (merged, held or waiting): factory status -v lists every task"


@pytest.fixture(autouse=True)
def without_land(tmp_path, monkeypatch):
    """These are the no-land board's golden lines, not the developer checkout's land board."""
    monkeypatch.chdir(tmp_path)


WORKER = ("worker: pid {pid} since 09:05 UTC · waiting · $0.00 of $20.00 today · "
          "3 PRs wait for a merge: #87, #89, #93")

ALPHA_HEAD = "alpha  ··✓  1/3 merged · 1 ready · 1 waiting"
BETA_HEAD = ("beta  ◆≠!↺✗▶▶⊘···  0/11 merged · 1 PR open · 1 conflict · 1 CI failing · "
             "1 changes requested · 2 running · 1 failed · 3 waiting · 1 held")
DELTA_HEAD = "delta  ✓⊘  1/2 merged · 1 held"

# every task of _zoo(), in dependency order — the full listing -v and a named plan print
EVERY = ["alpha-t01", "alpha-t02", "alpha-t03",
         "beta-t01", "beta-t02", "beta-t03", "beta-t04", "beta-t05", "beta-t06", "beta-t07",
         "beta-t10", "beta-t09", "beta-t08", "beta-t11",
         "delta-t01", "delta-t02"]
# the ones plain status lists: the waiting, merged, held and finished rows are omitted
ATTENTION = ["alpha-t01",
             "beta-t01", "beta-t02", "beta-t03", "beta-t04", "beta-t05", "beta-t06", "beta-t07",
             "beta-t09", "beta-t08"]


def _task(tid, deps=()):
    """One contract for the plan bodies below."""
    return (f"- id: {tid}\n"
            "  goal: \"Do the thing\"\n"
            "  spec_refs: []\n"
            f"  depends_on: [{', '.join(deps)}]\n"
            "  non_goals: []\n"
            f"  acceptance: [\"{tid} is done\"]\n"
            "  verification: [\"true\"]\n"
            "  risk: low\n")


def _board(home, plans):
    """A board with one plan doc per name -> yaml body, every contract queued."""
    db = open_db(home)
    for name, body in plans.items():
        for t in parse_text(plan_text(body), f"docs/plans/{name}/{name}.md"):
            db.upsert_task(t)
    return db


def _zoo(home, finished=False):
    """The state zoo: alpha has a ready, a waiting and a merged task; beta one task per state that
    needs attention — an open, conflicting, CI-failing, reworked and failed PR, a running task, a
    dead one, a live claim held against an unmet dependency and a silent one — plus an abandoned
    task and two more queued tasks waiting on it, which plain status hides. delta, with
    finished=True, is a plan whose every task is done."""
    db = _board(home, {
        "alpha": _task("alpha-t01") + _task("alpha-t02", ["alpha-t01"]) + _task("alpha-t03"),
        "beta": (_task("beta-t01") + _task("beta-t02") + _task("beta-t03") + _task("beta-t04")
                 + _task("beta-t05") + _task("beta-t06") + _task("beta-t07")
                 + _task("beta-t08", ["beta-t09"]) + _task("beta-t09", ["beta-t10"])
                 + _task("beta-t10") + _task("beta-t11", ["beta-t10"])),
    })
    if finished:
        for t in parse_text(plan_text(_task("delta-t01") + _task("delta-t02")),
                            "docs/plans/delta/delta.md"):
            db.upsert_task(t)
        db.update("delta-t01", status="merged")
        db.update("delta-t02", status="abandoned", note="held for now")
    db.update("alpha-t03", status="merged")
    db.update("beta-t01", status="pr_open", candidate_sha="c1", pr_url="https://github.test/pr/1")
    db.update("beta-t02", status="conflict", pr_url="https://github.test/pr/2",
              note="its PR conflicts with main")
    db.update("beta-t03", status="ci_failed", pr_url="https://github.test/pr/3",
              note="CI fails on its head: rust fmt")
    db.update("beta-t04", status="changes_requested", pr_url="https://github.test/pr/4",
              note="a review requests changes (@alice)")
    db.update("beta-t05", status="failed", note="gates failed\nsee the report")
    db.update("beta-t06", status="building")
    db.claim("beta-t06", os.getpid())
    db.update("beta-t07", status="reviewing")
    db.claim("beta-t07", _dead_pid())
    db.update("beta-t08", claim=_claim())                       # live, but beta-t09 is not merged
    db.update("beta-t09", claim=_claim(dt.datetime.now(dt.timezone.utc)
                                       - dt.timedelta(seconds=claims.TTL + 60)))   # silent
    db.update("beta-t10", status="abandoned", note="held for now")
    return db


def _done_board(home):
    """alpha and beta are finished (only merged or abandoned tasks — zz-t02 merged even though its
    readiness check says not ready); gamma is the one unfinished plan."""
    db = _board(home, {
        "alpha": _task("zz-t01") + _task("zz-t02", ["zz-t03"]) + _task("zz-t03"),
        "beta": _task("aa-t01"),
        "gamma": _task("gamma-t01") + _task("gamma-t02", ["gamma-t01"]) + _task("gamma-t03"),
    })
    db.update("zz-t01", status="merged")
    db.update("zz-t02", status="merged")
    db.update("zz-t03", status="abandoned", note="held")
    db.update("aa-t01", status="abandoned", note="held")
    db.update("gamma-t03", status="merged")
    return db


def _claim(when=None, host="devbox-b"):
    """Another board's recorded claim, as a refresh writes it from a claim block on a draft PR."""
    when = dt.datetime.now(dt.timezone.utc) if when is None else when
    stamp = when.isoformat(timespec="seconds")
    return json.dumps({"board": "0ee33bad3f7c", "host": host, "kind": "build", "since": stamp,
                       "heartbeat": stamp, "url": "https://github.test/pr/9"}, separators=(",", ":"))


def _dead_pid():
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait()
    return process.pid


def _worker(home, pid):
    (home / "worker.json").write_text(json.dumps({
        "pid": pid, "started_at": "2026-12-01T09:05:44+00:00", "budget": 20.0, "plans": [],
        "state": "waiting", "detail": "3 PRs wait for a merge: #87, #89, #93",
        "updated_at": "2026-12-01T10:10:02+00:00"}) + "\n")


def _row(tid, status):
    """The leading columns of a task line, as status prints them: id, status, builds."""
    return f"  {tid:<32} {status:<10} builds="


def _status(capsys, *args):
    """status' stdout."""
    assert main(["status", *args]) == 0
    return capsys.readouterr().out


def _plain(capsys, *args):
    return _status(capsys, *args).splitlines()


def test_plain_status_lists_only_tasks_that_need_attention(home, tmp_path, monkeypatch, capsys):
    # an empty board keeps its message
    assert _plain(capsys) == ["no tasks yet — `factory sync` loads every contract from the plans"]
    db = _zoo(home)
    # the fixtures the listing below turns on: a held row readiness calls ready, a claimed one
    # whose dependency is unmet
    assert db.ready("beta-t10") and db.task("beta-t10")["status"] == "abandoned"
    assert not db.ready("beta-t08") and not db.ready("beta-t09")
    _worker(home, os.getpid())

    lines = _plain(capsys)
    assert lines[0] == WORKER.format(pid=os.getpid())          # the worker line stays first
    assert lines[1] == ALPHA_HEAD                              # the summary covers all of alpha's tasks
    assert lines[2].startswith(_row("alpha-t01", "queued")) and "ready" in lines[2]
    assert lines[3] == BETA_HEAD                               # ...and all of beta's, listed or not
    rows = {l.split()[0]: l for l in lines if l.startswith("  ")}
    assert list(rows) == ATTENTION                             # dependency order, beta-t09 before beta-t08
    assert rows["beta-t01"].startswith(_row("beta-t01", "pr_open")) \
        and "https://github.test/pr/1" in rows["beta-t01"]
    assert rows["beta-t02"].startswith(_row("beta-t02", "conflict"))
    assert rows["beta-t03"].startswith(_row("beta-t03", "ci_failed"))
    assert rows["beta-t04"].startswith(_row("beta-t04", "changes_requested"))
    assert rows["beta-t05"].startswith(_row("beta-t05", "failed")) and "gates failed" in rows["beta-t05"]
    assert rows["beta-t06"].startswith(_row("beta-t06", "building"))
    assert rows["beta-t07"].startswith(_row("beta-t07", "DEAD")) \
        and "factory clean beta-t07" in rows["beta-t07"]
    # claim details are kept, live and silent, even against unmet dependencies
    assert "claimed on devbox-b since" in rows["beta-t08"] and "https://github.test/pr/9" in rows["beta-t08"]
    assert "claim on devbox-b silent since" in rows["beta-t09"] and "a run takes it over" in rows["beta-t09"]

    # merged, held and merely waiting rows are omitted — each counted once, in the last line
    out = "\n".join(lines)
    for tid in ("alpha-t02", "alpha-t03", "beta-t10", "beta-t11"):
        assert tid not in out
    assert lines[-1] == f"4 tasks{HIDDEN}"
    assert "done:" not in out                                  # no plan is finished

    # one omitted task: the singular wording
    solo = tmp_path / "solo-home"
    solo.mkdir()
    monkeypatch.setenv("FACTORY_HOME", str(solo))
    _board(solo, {"solo": _task("solo-t01") + _task("solo-t02", ["solo-t01"])})
    lines = _plain(capsys)
    assert lines[0] == "solo  ··  0/2 merged · 1 ready · 1 waiting"
    assert lines[1].startswith(_row("solo-t01", "queued"))
    assert lines[-1] == f"1 task{HIDDEN}" and len(lines) == 3

    # a plan none of whose tasks qualify still prints its summary
    quiet = tmp_path / "quiet-home"
    quiet.mkdir()
    monkeypatch.setenv("FACTORY_HOME", str(quiet))
    _board(quiet, {"quiet": _task("quiet-t01", ["solo-t01"]) + _task("quiet-t02", ["solo-t01"])})
    assert _plain(capsys) == ["quiet  ··  0/2 merged · 2 waiting", f"2 tasks{HIDDEN}"]

    # nothing omitted: no hidden line at all
    only = tmp_path / "only-home"
    only.mkdir()
    monkeypatch.setenv("FACTORY_HOME", str(only))
    _board(only, {"only": _task("only-t01")})
    lines = _plain(capsys)
    assert lines[0] == "only  ·  0/1 merged · 1 ready" and lines[1].startswith(_row("only-t01", "queued"))
    assert len(lines) == 2 and "hidden" not in "\n".join(lines)


def test_finished_plans_share_one_done_line(home, tmp_path, monkeypatch, capsys):
    db = _done_board(home)
    assert not db.ready("zz-t02")          # merged against an unmet dependency: done, never listed

    lines = _plain(capsys)
    assert lines[0] == "gamma  ··✓  1/3 merged · 1 ready · 1 waiting"
    assert lines[1].startswith(_row("gamma-t01", "queued"))
    assert lines[2] == "done: alpha, beta (2 plans)"          # name order, one trailing line
    assert lines[3] == f"6 tasks{HIDDEN}"                    # finished plans' tasks count once too
    assert len(lines) == 4
    out = "\n".join(lines)
    for tid in ("zz-t01", "zz-t02", "zz-t03", "aa-t01", "gamma-t02", "gamma-t03"):
        assert tid not in out
    assert not any(l.startswith(("alpha  ", "beta  ")) for l in lines)   # no group headers either

    # one finished plan on its own: the singular wording, nothing else to list
    omega = tmp_path / "omega-home"
    omega.mkdir()
    monkeypatch.setenv("FACTORY_HOME", str(omega))
    _board(omega, {"omega": _task("omega-t01")})
    open_db(omega).update("omega-t01", status="merged")
    assert _plain(capsys) == ["done: omega (1 plan)", f"1 task{HIDDEN}"]


def test_verbose_status_lists_every_task(home, tmp_path, monkeypatch, capsys):
    _zoo(home, finished=True)
    _worker(home, os.getpid())

    assert _plain(capsys, "-v")[0] == WORKER.format(pid=os.getpid())   # the worker line, first
    verbose = _status(capsys, "-v")
    assert _status(capsys, "--verbose") == verbose                      # either flag, one listing
    lines = verbose.splitlines()
    assert ALPHA_HEAD in lines and BETA_HEAD in lines and DELTA_HEAD in lines
    assert [l.split()[0] for l in lines if l.startswith("  ")] == EVERY
    assert "done:" not in verbose and "hidden" not in verbose

    # plain status prints those task lines verbatim, and one done line for the finished plan
    plain = _status(capsys)
    assert all(l in lines for l in plain.splitlines() if l.startswith("  "))
    assert "done: delta (1 plan)" in plain.splitlines()
    assert plain.splitlines()[-1] == f"6 tasks{HIDDEN}"

    # an empty board keeps its message under -v too
    empty = tmp_path / "empty-home"
    empty.mkdir()
    monkeypatch.setenv("FACTORY_HOME", str(empty))
    assert _plain(capsys, "-v") == ["no tasks yet — `factory sync` loads every contract from the plans"]


def test_a_named_plan_and_json_list_every_task(home, capsys):
    db = _board(home, {
        "alpha": _task("alpha-t01") + _task("alpha-t02", ["alpha-t01"]) + _task("alpha-t03"),
        "beta": _task("beta-t01") + _task("beta-t02"),
        "delta": _task("delta-t01"),
    })
    db.update("alpha-t03", status="merged")
    db.update("beta-t01", status="pr_open", candidate_sha="c1", pr_url="https://github.test/pr/1")
    db.update("beta-t02", status="abandoned", note="held")
    db.update("delta-t01", status="merged")
    _worker(home, os.getpid())
    worker = WORKER.format(pid=os.getpid())

    # a plan name always prints the full listing of that plan — even a finished one
    named = _plain(capsys, "delta")
    assert named[0] == worker and named[1] == "delta  ✓  1/1 merged"
    assert named[2].startswith(_row("delta-t01", "merged"))
    assert len(named) == 3 and "done:" not in named and "hidden" not in named
    assert _plain(capsys, "delta", "-v") == named

    # so does a plan path, and the name selects the same listing
    by_path = _plain(capsys, "docs/plans/alpha/alpha.md")
    assert by_path[0] == worker and by_path[1] == ALPHA_HEAD
    assert [l.split()[0] for l in by_path if l.startswith("  ")] == ["alpha-t01", "alpha-t02",
                                                                     "alpha-t03"]
    selected = "\n".join(by_path)
    assert "beta-t01" not in selected and "delta-t01" not in selected
    assert _plain(capsys, "alpha") == by_path

    # an unknown plan keeps its message, with or without -v
    assert _plain(capsys, "nosuchplan") == [worker, "no tasks in nosuchplan"]
    assert _plain(capsys, "nosuchplan", "-v") == [worker, "no tasks in nosuchplan"]

    # --json returns the same complete rows with or without -v, and no text lines
    board = _status(capsys, "--json")
    rows = json.loads(board)                                  # the whole output is the JSON
    assert [r["id"] for r in rows] == ["alpha-t01", "alpha-t02", "alpha-t03",
                                       "beta-t01", "beta-t02", "delta-t01"]
    assert all("detail" in r for r in rows)
    assert next(r for r in rows if r["id"] == "beta-t02")["detail"] == "held"
    assert _status(capsys, "--json", "-v") == board

    # a named plan selects the same complete rows
    beta = _status(capsys, "beta", "--json")
    assert [r["id"] for r in json.loads(beta)] == ["beta-t01", "beta-t02"]
    assert _status(capsys, "beta", "--json", "-v") == beta
