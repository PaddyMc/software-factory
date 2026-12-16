"""Steering a running task (steer-t01): `factory say` stores a message on the board for the
run that is going on now and refuses a task that isn't running; `factory show` lists that
run's messages and what became of each. Nothing delivers them yet."""

import datetime as dt
import io
import os
import re
import subprocess
import sys

from factory.cli import main
from factory.contracts import parse_text
from factory.db import ACTIVE, open_db, pid_alive
from conftest import TASK, plan_text

PLAN = "docs/plans/demo/demo.md"
LIMIT = 4_000


def _board(home, body=TASK):
    """The demo plan's tasks on the board in FACTORY_HOME, as `factory sync` loads them."""
    db = open_db(home)
    db.sync({t.id: t for t in parse_text(plan_text(body), PLAN)})
    return db


def _running(db, task_id="demo-t01", status="building"):
    """A running task: a board row in an active status whose recorded process is this test."""
    db.update(task_id, status=status)
    db.claim(task_id, os.getpid())
    row = db.task(task_id)
    assert row["status"] in ACTIVE and pid_alive(row["pid"])
    return row


def _dead_pid():
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    assert not pid_alive(proc.pid)
    return proc.pid


def _as_utc(ts):
    """A stored timestamp as an aware UTC datetime, whatever ISO shape it was written in."""
    when = dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    return when if when.tzinfo else when.replace(tzinfo=dt.timezone.utc)


def _said(capsys):
    """Everything the last factory command printed, stdout and stderr together."""
    caught = capsys.readouterr()
    return caught.out + caught.err


def test_say_stores_a_message_for_the_running_task(repo, home, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    db = _board(home)
    started = _running(db)["started_at"]

    assert main(["say", "demo-t01", "Don't", "commit:", "the", "factory", "commits", "for", "you."]) == 0
    assert ("sent to demo-t01: the agent gets it before its next model call"
            in capsys.readouterr().out)

    # the row: for this run, waiting, sent now
    rows = db.run_messages("demo-t01")
    assert len(rows) == 1
    row = rows[0]
    assert row["task_id"] == "demo-t01"
    assert row["text"] == "Don't commit: the factory commits for you."
    assert row["run_started"] == started
    assert abs(dt.datetime.now(dt.timezone.utc) - _as_utc(row["sent_at"])) < dt.timedelta(minutes=10)
    assert row["run_id"] is None and row["before_step"] is None
    assert row["delivered_at"] is None and row["dropped_at"] is None

    # every active status takes a message, and a message's surrounding whitespace is stripped
    for status in ACTIVE:
        db.update("demo-t01", status=status)
        assert main(["say", "demo-t01", f"  a note while {status}  "]) == 0
        assert "sent to demo-t01:" in capsys.readouterr().out
    assert [r["text"] for r in db.run_messages("demo-t01")] == \
        ["Don't commit: the factory commits for you."] + [f"a note while {s}" for s in ACTIVE]

    # add_message returns the new row's id, and run_messages is oldest first
    last = db.add_message("demo-t01", "from the board itself")
    stored = db.conn.execute("SELECT * FROM messages WHERE id=?", (last,)).fetchone()
    assert stored["text"] == "from the board itself" and stored["run_started"] == started
    assert [r["id"] for r in db.run_messages("demo-t01")][-1] == last


def test_say_reads_the_message_from_stdin(repo, home, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    db = _board(home)
    started = _running(db)["started_at"]

    monkeypatch.setattr(sys, "stdin", io.StringIO("  keep the header\nand the footer  \n\n"))
    assert main(["say", "demo-t01", "-"]) == 0
    assert ("sent to demo-t01: the agent gets it before its next model call"
            in capsys.readouterr().out)

    rows = db.run_messages("demo-t01")
    assert [r["text"] for r in rows] == ["keep the header\nand the footer"]
    assert rows[0]["run_started"] == started


def test_say_refuses_a_task_that_isnt_running(repo, home, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    db = _board(home)

    def say(*words):
        return main(["say", *words]), _said(capsys)

    # an unknown task
    rc, why = say("nope-t99", "anyone there?")
    assert rc == 1 and "nope-t99 isn't on the board" in why, why

    # a task whose status isn't active: queued straight from sync, then finished states
    for status in ("queued", "failed", "merged", "pr_open"):
        if status != "queued":
            db.update("demo-t01", status=status)
        rc, why = say("demo-t01", "you there?")
        assert rc == 1, why
        assert f"demo-t01 isn't running ({status}); there's nothing to tell" in why, why

    # an active task whose recorded process is gone
    db.update("demo-t01", status="building")
    db.claim("demo-t01", _dead_pid())
    rc, why = say("demo-t01", "you there?")
    assert rc == 1 and "demo-t01 isn't running (building); there's nothing to tell" in why, why

    # no refusal stored anything
    assert db.conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0


def test_say_refuses_empty_and_oversized_messages(repo, home, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    db = _board(home)
    _running(db)

    def say(*words):
        return main(["say", *words]), _said(capsys)

    # empty after stripping, from words and from stdin
    rc, why = say("demo-t01", "   ")
    assert rc == 1 and "the message is empty" in why, why
    monkeypatch.setattr(sys, "stdin", io.StringIO(" \n\t "))
    rc, why = say("demo-t01", "-")
    assert rc == 1 and "the message is empty" in why, why

    # over the limit
    rc, why = say("demo-t01", "x" * (LIMIT + 1))
    assert rc == 1, why
    assert re.search(r"the message is 4,?001 characters; the limit is 4,000", why), why

    # nothing was stored by any refusal
    assert db.conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0

    # the limit is a real one: exactly 4,000 characters go through
    assert main(["say", "demo-t01", "x" * LIMIT]) == 0
    assert "sent to demo-t01:" in capsys.readouterr().out
    assert [r["text"] for r in db.run_messages("demo-t01")] == ["x" * LIMIT]


def test_messages_belong_to_the_run_they_were_sent_to(repo, home, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    db = _board(home)
    _running(db)
    db.conn.execute("UPDATE tasks SET started_at='2026-01-01T10:00:00+00:00' WHERE id='demo-t01'")
    db.conn.commit()

    assert main(["say", "demo-t01", "first run's message"]) == 0
    capsys.readouterr()
    assert [(r["text"], r["run_started"]) for r in db.run_messages("demo-t01")] == \
        [("first run's message", "2026-01-01T10:00:00+00:00")]

    # the run ends and the task is claimed again: a new started_at starts a new run
    db.claim("demo-t01", os.getpid())
    second = db.task("demo-t01")["started_at"]
    assert main(["say", "demo-t01", "second run's message"]) == 0
    capsys.readouterr()

    # run_messages returns only the messages sent since the task was claimed again
    assert [(r["text"], r["run_started"]) for r in db.run_messages("demo-t01")] == \
        [("second run's message", second)]

    # the first message stays on the board, tied to the run it was sent to
    stored = db.conn.execute(
        "SELECT text, run_started FROM messages WHERE task_id='demo-t01' ORDER BY id").fetchall()
    assert [(r["text"], r["run_started"]) for r in stored] == [
        ("first run's message", "2026-01-01T10:00:00+00:00"),
        ("second run's message", second),
    ]


def test_show_lists_this_runs_messages_and_their_fate(repo, home, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    db = _board(home)
    _running(db)
    build = db.start_run("demo-t01", "build", 1, flow="strict", step="fix-build")
    review = db.start_run("demo-t01", "review", 0)

    # a run with no messages has no messages section
    assert main(["show", "demo-t01"]) == 0
    assert "## Messages this run" not in capsys.readouterr().out

    waiting = db.add_message("demo-t01", "don't commit: the factory commits for you")
    delivered = db.add_message("demo-t01", "fix the compare header first")
    to_role = db.add_message("demo-t01", "and mind the edge case")
    dropped = db.add_message("demo-t01", "never mind")
    db.conn.execute("UPDATE messages SET run_id=?, before_step=9, "
                    "delivered_at='2026-01-01T10:05:00+00:00' WHERE id=?", (build, delivered))
    db.conn.execute("UPDATE messages SET run_id=?, before_step=1, "
                    "delivered_at='2026-01-01T10:06:00+00:00' WHERE id=?", (review, to_role))
    db.conn.execute("UPDATE messages SET dropped_at='2026-01-01T10:07:00+00:00' WHERE id=?",
                    (dropped,))
    db.conn.execute("INSERT INTO messages (task_id, run_started, text, sent_at) VALUES (?, ?, ?, ?)",
                    ("demo-t01", "2025-06-01T09:00:00+00:00", "a message from an earlier run",
                     "2025-06-01T09:00:05+00:00"))
    db.conn.commit()

    def hhmmss(message_id):
        sent_at = db.conn.execute("SELECT sent_at FROM messages WHERE id=?",
                                 (message_id,)).fetchone()[0]
        return f"{_as_utc(sent_at):%H:%M:%S}"

    assert main(["show", "demo-t01"]) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()

    # the section sits after the task's fields and before its runs
    section = next(i for i, line in enumerate(lines) if "## Messages this run" in line)
    fields = next(i for i, line in enumerate(lines) if line.startswith("- process:"))
    first_run = next(i for i, line in enumerate(lines) if line.startswith("## build #1 — "))
    assert fields < section < first_run

    def line_with(text):
        return next(line for line in lines[section:] if text in line)

    # each line is the sent time, the message's fate and its text
    waiting_line = line_with("don't commit: the factory commits for you")
    assert hhmmss(waiting) in waiting_line and "waiting" in waiting_line
    delivered_line = line_with("fix the compare header first")
    assert hhmmss(delivered) in delivered_line
    assert "fix-build#1 got it before step 9" in delivered_line
    role_line = line_with("and mind the edge case")
    assert hhmmss(to_role) in role_line and "review#0 got it before step 1" in role_line
    dropped_line = line_with("never mind")
    assert hhmmss(dropped) in dropped_line
    assert "not delivered: the run ended first" in dropped_line

    # oldest first, and only this run's messages: an earlier run's never show
    shown = [lines.index(line) for line in (waiting_line, delivered_line, role_line, dropped_line)]
    assert shown == sorted(shown)
    assert "a message from an earlier run" not in out
