"""Steering a running task (steer): `factory say` stores a message on the board for the run that
is going on now and refuses a task that isn't running; `factory show` lists that run's messages and
what became of each. The t02 tests cover delivery: the pipeline hands the run's waiting messages to
the agent that is running, before its next model call, in every step kind and flow."""

import datetime as dt
import io
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from langchain_core.messages import HumanMessage

from conftest import TASK, plan_text
from factory import agents
from factory.cli import main
from factory.contracts import parse_text
from factory.db import ACTIVE, open_db, pid_alive
from factory.pipeline import Pipeline
from fake_model import ScriptedModel, call, scripts
from test_pipeline import E2E, SANDBOX, SKIP, _flow_config, factory_repo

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


# ------------------------------------------------------------- delivery (steer-t02)
#
# These run the real pipeline end to end: the scripted model on a real board, the message arriving
# through a second board connection, as `factory say`, a separate process, would send it.

HEADING = "# A message from the person running the factory"
GUIDANCE = "It is guidance: your task's contract still decides what is in scope."


def _human(text):
    """The HumanMessage a waiting message becomes in the agent's conversation."""
    return f"{HEADING}\n\n{text}\n\n{GUIDANCE}"


def _rows(db, task_id="demo-t01"):
    """Every message row the task has, oldest first, whatever became of it."""
    return db.conn.execute("SELECT * FROM messages WHERE task_id=? ORDER BY id", (task_id,)).fetchall()


def _events(run):
    """One run's transcript as event dicts."""
    return [json.loads(line) for line in Path(run["transcript"]).read_text().splitlines()]


class SteeredModel(ScriptedModel):
    """The scripted model with a hand on the wheel: it records the request every model call is
    handed, and at one chosen (role, step) it stores a message through a second board connection —
    as `factory say`, a separate process, would. Nothing else about the run changes."""

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        reply = super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)
        plays = self.plays
        who = plays["_calls"][-1]
        plays.setdefault("_requests", []).append((*who, [m.model_copy() for m in messages]))
        note = plays.get("_say")
        if note and not note.get("sent") and who == (note["role"], note["step"]):
            note["sent"] = True
            texts = note["text"] if isinstance(note["text"], list) else [note["text"]]
            board = open_db(note["home"])     # a second board connection, as another process opens
            for i, text in enumerate(texts):
                if i:
                    time.sleep(1.1)            # sent_at has second precision: keep the messages' times apart
                board.add_message(note["task"], text)
            board.close()
        return reply


def _steered(monkeypatch, home, plays, text, at=("BUILDER", 1)):
    """Run every role with SteeredModel; `at` picks the (role, step) whose model call stores the
    message, in the scripted model's 0-based step numbering."""
    plays["_say"] = {"home": home, "task": "demo-t01", "role": at[0], "step": at[1], "text": text}
    monkeypatch.setattr(agents, "build_model", lambda spec: SteeredModel(plays=plays))
    return plays


def _requests(plays, role):
    """One role's requests as (0-based model step, messages) pairs, oldest call first."""
    return [(step, msgs) for r, step, msgs in plays.get("_requests", []) if r == role]


def _steering(messages):
    """The steering HumanMessages one request holds, as plain text."""
    return [m.content for m in messages
            if isinstance(m, HumanMessage) and m.content.startswith(HEADING)]


def _run_of(db, role):
    return next(r for r in db.runs("demo-t01") if r["role"] == role)


def test_a_message_reaches_the_running_agent_before_its_next_model_call(factory_repo, home, fake_gh,
                                                                        monkeypatch):
    """A message another process stores mid-run reaches the running agent's next model call."""
    text = "Don't commit: the factory commits for you."
    plays = _steered(monkeypatch, home, scripts(review_verdicts=["APPROVE"]), text, at=("BUILDER", 1))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0

    # The builder's step 2 stored the message, so step 3's request is the one that reads it.
    build = _requests(plays, "BUILDER")
    assert [step for step, _ in build] == [0, 1, 2, 3, 4, 5]
    assert _steering(build[1][1]) == []                 # it arrived during that call: too late for it
    assert _steering(build[2][1]) == [_human(text)]     # the next model call reads it

    # The board records the delivery against the run that got it, before the model call that read it.
    db = open_db(home)
    assert len(_rows(db)) == 1
    row = _rows(db)[0]
    assert row["text"] == text and row["run_id"] == _run_of(db, "build")["id"]
    assert row["before_step"] == 3 and row["delivered_at"] and not row["dropped_at"]
    assert _as_utc(row["delivered_at"]) >= _as_utc(row["sent_at"])


def test_a_delivered_message_stays_in_the_conversation(factory_repo, home, fake_gh, monkeypatch):
    """A delivered message lives in the agent's conversation state, so the later model calls of that
    run read it, and a resumed attempt carries it along without being handed it again."""
    _flow_config(factory_repo, "flow: steered\nflows:\n  steered:\n"
                                "    - plan\n"
                                "    - {kind: build, loop: [map, trim, nudge, resume]}\n"
                                "    - review\n"
                                "    - gates\n"
                                "    - verify\n")
    text = "Keep the greeting to one line."
    plays = _steered(monkeypatch, home, scripts(review_verdicts=["CHANGES", "APPROVE"]), text,
                     at=("BUILDER", 1))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0

    build = _requests(plays, "BUILDER")
    # Six model calls in the first attempt, then the one the reviewer's CHANGES resumed.
    assert [step for step, _ in build] == [0, 1, 2, 3, 4, 5, 6]
    for _, msgs in build[:2]:
        assert _steering(msgs) == []                  # it was not in the conversation before it was sent
    for _, msgs in build[2:-1]:
        assert _steering(msgs) == [_human(text)]     # it stays in the state: every later call reads it
    assert _steering(build[-1][1]) == [_human(text)]  # the resumed attempt's carried messages hold it, once

    # It was delivered once, to the first attempt, before its 3rd model call.
    db = open_db(home)
    builds = [r for r in db.runs("demo-t01") if r["role"] == "build"]
    assert [r["attempt"] for r in builds] == [1, 2]
    assert len(_rows(db)) == 1
    row = _rows(db)[0]
    assert row["run_id"] == builds[0]["id"] and row["before_step"] == 3 and row["delivered_at"]


def test_a_message_sent_while_no_agent_runs_goes_to_the_next_agent(factory_repo, home, fake_gh,
                                                                    monkeypatch):
    """The gates are no agent: a message stored while they run waits, and the run's next agent —
    here the reviewer — reads it at its first model call."""
    _flow_config(factory_repo, "flow: steered\nflows:\n  steered:\n"
                                "    - {kind: build, loop: [map, trim, nudge]}\n"
                                "    - gates\n"
                                "    - review\n"
                                "    - verify\n")
    text = "The greeting must stay lowercase."
    plays = scripts(review_verdicts=["APPROVE"])
    monkeypatch.setattr(agents, "build_model", lambda spec: SteeredModel(plays=plays))
    real_gates = Pipeline.gates

    def gates_with_a_message(self, s):
        board = open_db(home)      # a second board connection, as factory say opens
        board.add_message("demo-t01", text)
        board.close()
        return real_gates(self, s)

    monkeypatch.setattr(Pipeline, "gates", gates_with_a_message)
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0

    # The builder was already done when it arrived, and no agent runs during the gates.
    assert all(_steering(msgs) == [] for _, msgs in _requests(plays, "BUILDER"))
    # The reviewer's first model call reads it, and it stays in that conversation.
    review = _requests(plays, "REVIEWER")
    assert [step for step, _ in review] == [0, 1]
    assert _steering(review[0][1]) == [_human(text)] and _steering(review[1][1]) == [_human(text)]

    db = open_db(home)
    row = _rows(db)[0]
    assert row["run_id"] == _run_of(db, "review")["id"]
    assert row["before_step"] == 1 and row["delivered_at"] and not row["dropped_at"]


def test_an_agent_at_its_step_limit_leaves_messages_for_the_next(factory_repo, home, fake_gh,
                                                                  monkeypatch):
    """ModelCallLimitMiddleware ends the agent before it can take a waiting message: the message
    the agent's last model call stored stays waiting, and the next agent reads it first."""
    _flow_config(factory_repo, "flow: steered\nflows:\n  steered:\n"
                                "    - plan\n"
                                "    - {kind: build, max_steps: 3, loop: [map, trim, nudge]}\n"
                                "    - review\n"
                                "    - gates\n"
                                "    - verify\n")
    text = "Say why the e2e test is missing."
    plays = scripts(review_verdicts=["APPROVE"])
    plays["BUILDER"] = [
        call("write_file", path="src/greet.txt", content="hello\n"),
        call("write_file", path="crates/e2e/tests/greet.rs", content=E2E),
        call("write_file", path="docs/sessions/2026-10-09.md", content="## [12:00] demo-t01\n"),
    ]
    _steered(monkeypatch, home, plays, text, at=("BUILDER", 2))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0

    # The builder was cut off at its three-call limit, and no model call of its own read the
    # message it stored during its last one.
    build = _requests(plays, "BUILDER")
    assert [step for step, _ in build] == [0, 1, 2] and all(_steering(msgs) == [] for _, msgs in build)
    db = open_db(home)
    assert "(step limit)" in _run_of(db, "build")["outcome"]

    # It waited, and the run's next agent read it at its first model call.
    review = _requests(plays, "REVIEWER")
    assert _steering(review[0][1]) == [_human(text)]
    row = _rows(db)[0]
    assert row["run_id"] == _run_of(db, "review")["id"]
    assert row["before_step"] == 1 and row["delivered_at"] and not row["dropped_at"]


def test_two_waiting_messages_arrive_oldest_first(factory_repo, home, fake_gh, monkeypatch):
    """Messages waiting together are handed over together at the next model call: oldest first,
    each as its own human message, and each recorded and delivered on its own."""
    texts = ["Read the failing output before you edit.", "Then keep the change to one file."]
    plays = _steered(monkeypatch, home, scripts(review_verdicts=["APPROVE"]), texts, at=("BUILDER", 1))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0

    build = _requests(plays, "BUILDER")
    assert _steering(build[2][1]) == [_human(texts[0]), _human(texts[1])]   # oldest first, each its own
    assert _steering(build[3][1]) == [_human(texts[0]), _human(texts[1])]  # and both stay in the state

    db = open_db(home)
    rows = _rows(db)
    assert [r["text"] for r in rows] == texts                          # oldest first on the board too
    assert [_as_utc(r["sent_at"]) for r in rows] == sorted(_as_utc(r["sent_at"]) for r in rows)
    assert all(r["run_id"] == _run_of(db, "build")["id"] and r["before_step"] == 3
               and r["delivered_at"] and not r["dropped_at"] for r in rows)
    said = [e for e in _events(_run_of(db, "build")) if e["type"] == "said"]
    assert [(e["text"], e["before_step"]) for e in said] == [(texts[0], 3), (texts[1], 3)]


def test_an_earlier_runs_message_never_reaches_this_run(factory_repo, home, fake_gh, monkeypatch):
    """A waiting message belongs to the run it was sent to: one left over from an earlier run
    waits on — no agent of this run reads it, and none marks it delivered."""
    db = open_db(home)
    db.conn.execute("INSERT INTO messages (task_id, run_started, text, sent_at) "
                    "VALUES ('demo-t01', '2026-01-01T10:00:00+00:00', 'left over from the run before', "
                    "'2026-01-01T10:00:05+00:00')")
    db.conn.commit()
    db.close()

    text = "This one is for the run going on now."
    plays = _steered(monkeypatch, home, scripts(review_verdicts=["APPROVE"]), text, at=("BUILDER", 1))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0

    # This run's message reached the builder; the earlier run's shows in no request at all.
    build = _requests(plays, "BUILDER")
    assert _steering(build[2][1]) == [_human(text)]
    assert all(_steering(msgs) in ([], [_human(text)]) for _, _, msgs in plays["_requests"])

    db = open_db(home)
    rows = {r["text"]: r for r in _rows(db)}
    assert rows["left over from the run before"]["delivered_at"] is None
    assert rows[text]["delivered_at"] and rows[text]["run_id"] == _run_of(db, "build")["id"]


def test_without_messages_the_agent_runs_as_before(factory_repo, home, fake_gh, monkeypatch):
    """Ctx's inbox defaults to handing back nothing, and a run with no message on the board makes
    the same requests, transcript and log it made before steering existed."""
    ctx = agents.Ctx(task=None, worktree=Path(factory_repo), base_sha="fake", attempt=0, sandbox=None)
    assert callable(ctx.inbox) and ctx.inbox(1) == [] and ctx.inbox(99) == []

    plays = scripts(review_verdicts=["APPROVE"])
    monkeypatch.setattr(agents, "build_model", lambda spec: SteeredModel(plays=plays))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0

    # No steering HumanMessage in any role's conversation.
    assert not [msgs for _, _, msgs in plays["_requests"] if _steering(msgs)]
    # No said event in any transcript, no `you said:` line in the run log.
    db = open_db(home)
    events = [e for r in db.runs("demo-t01") if r["transcript"] and Path(r["transcript"]).is_file()
              for e in _events(r)]
    assert not [e for e in events if e["type"] == "said"]
    assert "you said:" not in (home / "logs/demo-t01.log").read_text()
    # ... and the run still ends where it always did.
    assert db.task("demo-t01")["status"] == "pr_open"
    assert [(r["role"], r["outcome"]) for r in db.runs("demo-t01")] == [
        ("plan", "done"), ("build", "committed"), ("review", "APPROVE"),
        ("verify", "pass"), ("verify", "report"), ("pr", "opened")]


def test_said_events_show_in_the_transcript_and_the_log(factory_repo, home, fake_gh, monkeypatch,
                                                        capsys):
    """The agent's transcript records the delivery, the run log shows it under the agent's tag
    (clipped to 240 characters), and `factory transcript` prints it."""
    text = "w" * 300          # long enough that the log line has to clip it
    _steered(monkeypatch, home, scripts(review_verdicts=["APPROVE"]), text, at=("BUILDER", 1))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0

    db = open_db(home)
    row = _rows(db)[0]
    said = [e for e in _events(_run_of(db, "build")) if e["type"] == "said"]
    assert len(said) == 1
    assert {k: said[0][k] for k in ("type", "text", "sent_at", "before_step")} == {
        "type": "said", "text": text, "sent_at": row["sent_at"], "before_step": 3}

    # The run log shows it under the agent's tag, clipped to 240 characters.
    log = (home / "logs/demo-t01.log").read_text()
    assert re.search(rf"^\d\d:\d\d:\d\d \[build#1\] you said: {text[:239]}…$", log, re.M), log

    # `factory transcript` prints it as its own line, then the text.
    assert main(["transcript", "demo-t01", "--role", "build", "--full"]) == 0
    out = capsys.readouterr().out
    assert re.search(r"^\d\d:\d\d:\d\d \[you said, before step 3\]$", out, re.M), out
    assert f"[you said, before step 3]\n{text}" in out, out
