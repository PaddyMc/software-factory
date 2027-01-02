"""The worker's light in `factory status`, and the worker's line under `factory top` and on
the web board (devbox-t05).

`$FACTORY_HOME/worker.json`, as `factory start` writes it (factory/worker.py):

    {"pid": 4242, "started_at": "2026-11-22T22:05:44+00:00", "budget": 20.0, "plans": [],
     "state": "waiting", "detail": "3 PRs wait for a merge: #87, #89, #93",
     "updated_at": "2026-11-22T23:10:02+00:00"}

`observe.worker_line(db, home)` renders it: a live pid as

    worker: pid PID since HH:MM UTC · STATE · $SPENT of $BUDGET today · DETAIL

with SPENT from DB.spent_today(), a dead pid as

    worker: pid PID is gone (last update HH:MM UTC); factory start starts a new one

and None with no file or one it can't parse. `factory status` shows the worker as its header
light — up with its age, stopped, or off — next to the spend, `factory top` sits the line
under its header, and the web board shows it above the plans.


The web board shows the worker as a header light with its detail in the title, not a line above the plans."""

import datetime as dt
import json
import os
import re
import subprocess
import sys

from factory import observe
from factory.cli import main
from factory.contracts import parse_text
from factory.db import open_db

from conftest import plan_text


def _db(home):
    db = open_db(home)
    for t in parse_text(plan_text(), "docs/plans/demo/demo.md"):
        db.upsert_task(t)
    return db


def _spend(db, task_id, amount, days_ago=0):
    """One run of task_id that started `days_ago` days ago and cost `amount`."""
    run = db.start_run(task_id, "build", 1, model="m")
    when = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days_ago)
    db.conn.execute("UPDATE runs SET started_at=?, cost_usd=? WHERE id=?",
                    (when.isoformat(timespec="seconds"), amount, run))
    db.conn.commit()


def _worker(home, pid, *, state="waiting", detail="3 PRs wait for a merge: #87, #89, #93",
            started="2026-12-01T09:05:44+00:00", updated="2026-12-01T10:10:02+00:00",
            budget=20.0):
    (home / "worker.json").write_text(json.dumps({
        "pid": pid, "started_at": started, "budget": budget, "plans": [],
        "state": state, "detail": detail, "updated_at": updated}) + "\n")


def _dead_pid():
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait()
    return process.pid


def test_status_and_top_show_the_worker(home, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)                         # assert the no-land board's lines
    db = _db(home)
    _spend(db, "demo-t01", 6.4)
    _spend(db, "demo-t02", 100.0, days_ago=1)        # yesterday's spend doesn't count today

    # `factory status --json` is unchanged by the worker's line
    assert main(["status", "--json"]) == 0
    without_worker = capsys.readouterr().out
    _worker(home, os.getpid())
    assert main(["status", "--json"]) == 0
    assert capsys.readouterr().out == without_worker

    line = (f"worker: pid {os.getpid()} since 09:05 UTC · waiting"
            " · $6.40 of $20.00 today · 3 PRs wait for a merge: #87, #89, #93")
    assert observe.worker_line(db, home) == line

    assert main(["status"]) == 0
    out = capsys.readouterr().out
    # the worker light heads the view, with today's spend
    assert re.search(r"worker ● up \d+[smhd]   \$6\.40 of \$20 today", out)
    assert "Nothing needs you." in out and "Next  1" in out    # the board's sections follow

    screen = observe.render_top(db, home, width=200).splitlines()
    assert screen[0].startswith("factory ·")       # under `factory top`'s header
    assert screen[1] == line


def test_a_dead_worker_is_shown_as_gone(home, capsys):
    db = _db(home)
    gone = _dead_pid()
    _worker(home, gone)

    line = f"worker: pid {gone} is gone (last update 10:10 UTC); factory start starts a new one"
    assert observe.worker_line(db, home) == line

    assert main(["status"]) == 0
    assert "worker ✗ stopped" in capsys.readouterr().out     # the light says the worker is gone

    screen = observe.render_top(db, home, width=200).splitlines()
    assert screen[0].startswith("factory ·")
    assert screen[1] == line


def test_no_worker_means_no_line(home, capsys):
    db = _db(home)
    assert observe.worker_line(db, home) is None          # no worker.json at all
    (home / "worker.json").write_text("{not json")
    assert observe.worker_line(db, home) is None          # one it can't parse

    assert main(["status"]) == 0
    out = capsys.readouterr().out
    assert "worker ○ off" in out                   # the light is off with no worker at all
    assert not any(l.startswith("worker:") for l in out.splitlines())
    assert "worker:" not in observe.render_top(db, home, width=200)
