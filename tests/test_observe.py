"""factory top, merged logs, liveness, cost."""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from factory import cli, observe, prices
from factory.cli import main
from factory.contracts import parse_text
from factory.db import open_db, pid_alive
from conftest import plan_text


def _db(home):
    db = open_db(home)
    for t in parse_text(plan_text(), "docs/plans/demo/demo.md"):
        db.upsert_task(t)
    return db


def _dead_pid():
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def test_top_shows_running_task_activity_cost_and_failures(home):
    db = _db(home)
    import os
    db.update("demo-t01", status="building", attempts=1)
    db.claim("demo-t01", os.getpid())
    run = db.start_run("demo-t01", "build", 1)
    db.progress("demo-t01", run, "build#1 step 7/120 · 12k in / 1k out · $0.021", 7, 12000, 1000, 0.021)
    db.heartbeat("demo-t01", "[build#1] → run(command=cargo test -p demo-node)")
    (home / "logs").mkdir()
    (home / "logs/demo-t01.log").write_text("00:00:01 [stage] building (build #1)\n00:00:02 [build#1] → run(command=cargo test)\n")
    screen = observe.render_top(db, home, width=200)
    assert "1 running" in screen and "spent $0.02" in screen
    assert "demo-t01" in screen and "building" in screen and "build#1 step 7/120" in screen and "$0.02" in screen
    assert "↳ [build#1] → run(command=cargo test -p demo-node)" in screen
    assert "recent events" in screen and "demo-t01                       00:00:02 [build#1]" in screen


def test_dead_run_is_flagged_and_refresh_fails_it(home, monkeypatch, capsys):
    db = _db(home)
    db.update("demo-t01", status="building")
    db.claim("demo-t01", _dead_pid())
    assert not pid_alive(db.task("demo-t01")["pid"])
    assert "DEAD: process" in observe.detail(db, db.task("demo-t01"))
    assert main(["status"]) == 0
    out = capsys.readouterr().out
    assert "  ✗ demo-t01" in out                  # the dead run is flagged under Needs you
    assert "Its process ended without a result" in out and "run factory status --refresh" in out
    assert main(["status", "--refresh"]) == 0
    row = open_db(home).task("demo-t01")
    assert row["status"] == "failed" and "exited mid-run" in row["note"]


def test_logs_all_merges_tasks_in_time_order(home, capsys):
    (home / "logs").mkdir()
    (home / "logs/a-t01.log").write_text("10:00:01 [stage] one\n10:00:03 [stage] three\n")
    (home / "logs/b-t01.log").write_text("10:00:02 [stage] two\n")
    assert main(["logs", "--all"]) == 0
    lines = [l.split()[0] + " " + l.split()[-1] for l in capsys.readouterr().out.splitlines()]
    assert lines == ["a-t01 one", "b-t01 two", "a-t01 three"]


def test_cost_from_cached_openrouter_prices(home):
    prices._memo.clear()
    cache = prices.cache_path()
    cache.parent.mkdir(parents=True)
    cache.write_text(json.dumps({"z-ai/glm-5.3": {"prompt": 0.04e-6, "completion": 6e-6}}))
    assert abs(prices.cost("openrouter:z-ai/glm-5.3", 1_000_000, 1_000) - (0.04 + 0.006)) < 1e-9
    assert prices.cost("openrouter:unknown/model", 10, 10) is None
    assert prices.cost("anthropic:claude-opus-5-5", 10, 10) is None
    prices._memo.clear()


def test_top_and_status_group_tasks_by_plan_with_a_task_counter(home, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)                         # assert the no-land board's lines
    import os
    from conftest import TASK
    db = _db(home)
    for t in parse_text(plan_text(TASK.replace("demo-", "other-")), "docs/plans/x/other.md"):
        db.upsert_task(t)
    db.update("demo-t01", status="pr_open", candidate_sha="c1", pr_url="https://github.test/pr/1")
    db.update("demo-t02", status="building", stacked_on="demo-t01")
    db.claim("demo-t02", os.getpid())
    screen = observe.render_top(db, home, width=200)
    assert "demo  ◆▶  0/2 merged · 1 PR open · 1 running · $0.00" in screen
    lines = screen.splitlines()
    assert lines.index(next(l for l in lines if l.startswith("demo  "))) < \
        lines.index(next(l for l in lines if l.startswith("  demo-t01")))
    assert "other plans" in screen and "other" in screen.split("other plans")[1]
    assert "0/2 merged · 1 ready · 1 waiting" in screen.split("other plans")[1]
    only = observe.render_top(db, home, width=200, plan="other")
    assert "other  ··  0/2 merged · 1 ready · 1 waiting" in only and "demo-t01" not in only

    assert main(["status", "demo"]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "demo  ◆▶  0/2 merged · 1 PR open · 1 running" and "other-t01" not in out
    assert "https://github.test/pr/1" in out


def test_transcript_shows_each_steps_thoughts_first(tmp_path):
    reasoning = "Compare the header per step, then read the report module."
    long_reasoning = "t" * 3000
    events = [
        {"at": "2026-11-16T09:00:03.000+00:00", "type": "ai", "step": 1,
         "text": "The compare header is missing the step's prompt hash.", "reasoning": reasoning,
         "usage": {"in": 18204, "out": 210, "reasoning": 318}, "cost_usd": 0.004,
         "tool_calls": [{"name": "read_file", "args": {"path": "factory/bench/report.py"}}]},
        {"at": "2026-11-16T09:00:04.000+00:00", "type": "ai", "step": 2, "text": "The plan is ready.",
         "reasoning": long_reasoning, "usage": {"in": 19000, "out": 40, "reasoning": 0},
         "cost_usd": None, "tool_calls": []},
    ]
    path = tmp_path / "run.jsonl"
    path.write_text("\n".join(json.dumps(e) for e in events))

    rendered = observe.render_transcript(path)
    lines = rendered.splitlines()
    header = next(line for line in lines if "[agent step 1]" in line)
    assert header.endswith("18204 in / 210 out (318 thinking) $0.0040")
    assert lines.index(header) < lines.index(f"thinks: {reasoning}") \
        < lines.index("The compare header is missing the step's prompt hash.") \
        < lines.index('  → read_file {"path": "factory/bench/report.py"}')
    assert "thinks: " + "t" * 2000 in rendered
    assert "… (1000 more chars; --full)" in rendered
    assert "[agent step 2] 19000 in / 40 out\nthinks: " in rendered

    full = observe.render_transcript(path, full=True)
    assert "thinks: " + long_reasoning in full
    assert "… (1000 more chars; --full)" not in full


def test_a_model_that_did_not_share_its_thoughts_is_said_so(tmp_path):
    events = [
        {"at": "2026-11-16T09:00:03.000+00:00", "type": "ai", "step": 1, "text": "Done.",
         "reasoning": "", "usage": {"in": 100, "out": 30, "reasoning": 121}, "tool_calls": []},
        {"at": "2026-11-16T09:00:04.000+00:00", "type": "ai", "step": 2, "text": "No thought.",
         "reasoning": "", "usage": {"in": 120, "out": 10, "reasoning": None}, "tool_calls": []},
    ]
    path = tmp_path / "run.jsonl"
    path.write_text("\n".join(json.dumps(e) for e in events))

    lines = observe.render_transcript(path).splitlines()
    header = "09:00:03 [agent step 1] 100 in / 30 out (121 thinking)"
    thinks = "thinks: (121 tokens; the model didn't share its reasoning)"
    assert lines.index(header) < lines.index(thinks) < lines.index("Done.")
    assert sum(line.startswith("thinks:") for line in lines) == 1
    assert "09:00:04 [agent step 2] 120 in / 10 out" in lines


def test_trace_counts_thinking_tokens(tmp_path):
    events = [
        {"at": "2026-11-16T09:00:00.000+00:00", "type": "system", "model": "fake:x", "max_steps": 5,
         "content": "S" * 20},
        {"at": "2026-11-16T09:00:01.000+00:00", "type": "human", "content": "go"},
        {"at": "2026-11-16T09:00:03.000+00:00", "type": "ai", "step": 1, "text": "",
         "usage": {"in": 1000, "out": 210, "cache_read": 0, "reasoning": 152}, "cost_usd": 0.004,
         "tool_calls": [{"name": "read_file", "args": {"path": "src/a.rs"}}]},
        {"at": "2026-11-16T09:00:04.000+00:00", "type": "tool", "name": "read_file", "content": "contents"},
        {"at": "2026-11-16T09:00:05.000+00:00", "type": "ai", "step": 2, "text": "next",
         "usage": {"in": 1200, "out": 40, "cache_read": 0}, "cost_usd": None, "tool_calls": []},
        {"at": "2026-11-16T09:00:06.000+00:00", "type": "ai", "step": 3, "text": "done",
         "usage": {"in": 1300, "out": 300, "cache_read": 0, "reasoning": None}, "cost_usd": 0.002,
         "tool_calls": []},
    ]
    path = tmp_path / "run.jsonl"
    path.write_text("\n".join(json.dumps(e) for e in events))

    assert [r["thinking"] for r in observe.trace_rows(events)] == [152, None, None]
    rendered = observe.render_trace(path, width=200)
    lines = rendered.splitlines()
    head = lines[2].split()
    assert head[head.index("out"):head.index("out") + 3] == ["out", "think", "cost"]
    step1 = next(line for line in lines if line.startswith("   1 "))
    step2 = next(line for line in lines if line.startswith("   2 "))
    assert f"{210:>6} {152:>6}" in step1
    assert f"{40:>6} {'-':>6}" in step2
    tokens = next(line for line in lines if line.lstrip().startswith("tokens "))
    assert tokens.endswith("output 550 (152 thinking)")

    for event in events:
        if event["type"] == "ai":
            event["usage"].pop("reasoning", None)
    path.write_text("\n".join(json.dumps(e) for e in events))
    without_counts = observe.render_trace(path, width=200)
    old_lines = without_counts.splitlines()
    for step, output in ((1, 210), (2, 40), (3, 300)):
        row = next(line for line in old_lines if line.startswith(f"{step:>4} "))
        assert f"{output:>6} {'-':>6}" in row
    old_tokens = next(line for line in old_lines if line.lstrip().startswith("tokens "))
    assert old_tokens.endswith("output 550")
    assert "thinking" not in without_counts


def test_transcripts_without_thoughts_print_as_before(tmp_path):
    events = [
        {"at": "2026-11-16T09:00:00.000+00:00", "type": "system", "model": "fake:x", "max_steps": 5,
         "content": "system prompt"},
        {"at": "2026-11-16T09:00:01.000+00:00", "type": "human", "content": "Plan the work"},
        {"at": "2026-11-16T09:00:02.000+00:00", "type": "ai", "step": 1, "text": "Read the file.",
         "usage": {"in": 100, "out": 20}, "cost_usd": 0.001,
         "tool_calls": [{"name": "read_file", "args": {"path": "src/a.rs"}}]},
        {"at": "2026-11-16T09:00:03.000+00:00", "type": "tool", "name": "read_file", "content": "contents"},
    ]
    path = tmp_path / "old-run.jsonl"
    path.write_text("\n".join(json.dumps(e) for e in events))

    assert observe.render_transcript(path) == "\n".join([
        "09:00:00 [system] model=fake:x max_steps=5 (13 chars; --full to show)",
        "09:00:01 [task message]",
        "Plan the work",
        "09:00:02 [agent step 1] 100 in / 20 out $0.0010",
        "Read the file.",
        '  → read_file {"path": "src/a.rs"}',
        "09:00:03 [tool read_file]",
        "contents",
    ])

    trace = observe.render_trace(path, width=200)
    row = next(line for line in trace.splitlines() if line.startswith("   1 "))
    assert f"{20:>6} {'-':>6}" in row
    tokens = next(line for line in trace.splitlines() if line.lstrip().startswith("tokens "))
    assert tokens.endswith("output 20")
    assert "thinking" not in trace


# ------------------------------------------------------- thoughts (thought-timeline-t01)
#
# The boards and transcript files the three timeline tests build are shared with
# tests/_thought_timeline_fixture_check.py, which rebuilds them outside pytest and checks they are
# the shape the assertions below assume. Transcripts are written the way Pipeline.role writes them:
# one JSON object per line under FACTORY_HOME, newline-terminated, except where a test means to
# catch a run mid-write.


def _ai(step, text="", reasoning=None, thinking=None, tools=(),
        at="2026-12-02T09:15:17.000+00:00"):
    """One transcript `ai` event. reasoning or thinking left as None records no key at all, the
    shape a reply from before thoughts were recorded has; thinking is the positive thinking-token
    count of a reply that shared no text; tools is the turn's recorded (name, args) calls."""
    event = {"at": at, "type": "ai", "step": step, "text": text, "cost_usd": 0.004,
             "usage": {"in": 18204, "out": 210},
             "tool_calls": [{"name": name, "args": args} for name, args in tools]}
    if reasoning is not None:
        event["reasoning"] = reasoning
    if thinking is not None:
        event["usage"]["reasoning"] = thinking
    return event


def _jsonl(events):
    """Transcript text: one JSON object per line, each newline-terminated as the writer appends."""
    return "".join(json.dumps(e) + "\n" for e in events)


def _transcript(home, task_id, run_id, role, attempt, text):
    """A run's transcript file, placed and named as Pipeline.role places and names it."""
    directory = home / "transcripts" / task_id
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{run_id:05d}-{role}-{attempt}.jsonl"
    path.write_text(text)
    return path


def _wire(db, run_id, path):
    """Point a board run at its transcript file, as Pipeline.role records it."""
    db.conn.execute("UPDATE runs SET transcript=? WHERE id=?", (str(path), run_id))
    db.conn.commit()


def _entry(out, later, earlier=None):
    """The output lines from the entry before the one holding `earlier` through the line holding
    `later`: one entry, with any labels the command prints above its thought."""
    lines = out.splitlines()
    start = -1 if earlier is None else next(i for i, l in enumerate(lines) if earlier in l)
    end = next(i for i in range(start + 1, len(lines)) if later in lines[i])
    return "\n".join(lines[start + 1:end + 1])


def _labelled_board(home):
    """One task's four finished runs: the strict flow's tester, a build retry on a named flow
    step, a reviewer on attempt zero that shared no text, and a build turn with no action at all."""
    db = _db(home)
    t = "demo-t01"
    long_thought = "The tester's second thought opens the long way.\n\n" + "z" * 400
    long_reply = "Start of the tester's reply.\n   with   folded\n\nspaces\n" + "y" * 190

    tester = db.start_run(t, "test", 1, model="fake:x", flow="strict", step="test")
    _wire(db, tester, _transcript(home, t, tester, "test", 1, _jsonl([
        {"at": "2026-12-02T09:00:00.000+00:00", "type": "system", "model": "fake:x",
         "max_steps": 5, "content": "SECRET-SYSTEM-PROMPT"},
        {"at": "2026-12-02T09:00:01.000+00:00", "type": "human", "content": "SECRET-TASK-MESSAGE"},
        _ai(1, "TESTER-REPLY-WITH-TOOLS", reasoning="The tester's first thought reads the failing test.",
            thinking=152, tools=[("read_file", {"path": "SECRET-TOOL-ARGS"})],
            at="2026-12-02T09:00:03.000+00:00"),
        {"at": "2026-12-02T09:00:04.000+00:00", "type": "tool", "name": "read_file",
         "content": "SECRET-TOOL-RESULT"},
        _ai(2, long_reply, reasoning=long_thought, at="2026-12-02T09:00:05.000+00:00"),
    ])))
    db.finish_run(tester, "committed")

    builder = db.start_run(t, "build", 2, model="fake:x", flow="two-pass", step="implement")
    _wire(db, builder, _transcript(home, t, builder, "build", 2, _jsonl([
        _ai(3, "I'll fix the parser.",
            reasoning="The builder's turn-three thought, first paragraph.\n\n"
                      "Its second paragraph follows.",
            thinking=318, tools=[("read_file", {"path": "SECRET-TOOL-ARGS"}),
                                 ("grep", {"pattern": "SECRET-TOOL-ARGS"})]),
        _ai(4, "Done for this turn.", reasoning="The builder's turn-four thought was appended last.",
            at="2026-12-02T09:05:00.000+00:00"),        # earlier timestamp, later line
    ])))
    db.finish_run(builder, "committed")

    reviewer = db.start_run(t, "review", 0, model="fake:x", flow="default", step="review")
    _wire(db, reviewer, _transcript(home, t, reviewer, "review", 0, _jsonl([
        _ai(1, "The reviewer's reply.", reasoning="", thinking=121,
            at="2026-12-02T09:20:00.000+00:00"),
    ])))
    db.finish_run(reviewer, "APPROVE")

    quiet = db.start_run(t, "build", 1, model="fake:x", flow="default", step="build")
    _wire(db, quiet, _transcript(home, t, quiet, "build", 1, _jsonl([
        _ai(1, "", reasoning="The quiet run's thought had no action to show.",
            at="2026-12-02T09:25:00.000+00:00"),
    ])))
    db.finish_run(quiet, "committed")

    return db, {"tester": tester, "builder": builder, "reviewer": reviewer, "quiet": quiet}


def test_thoughts_cli_orders_and_filters_runs(home, capsys):
    db, ids = _labelled_board(home)
    t = "demo-t01"

    assert main(["thoughts", t]) == 0
    out = capsys.readouterr().out

    # every entry of every run: run ID order first, then the transcript's own order
    marks = ["The tester's first thought", "The tester's second thought",
             "The builder's turn-three thought", "The builder's turn-four thought",
             "The reviewer's reply.", "The quiet run's thought"]
    found = [out.index(mark) for mark in marks]
    assert found == sorted(found), "the timeline is not in run ID then transcript order"

    # the builder's entry is labelled with its run ID, role, flow step, attempt, reply number
    # and recorded time
    labels = _entry(out, "The builder's turn-three thought", earlier="The tester's second thought")
    for label in (rf"\brun\W{{0,2}}{ids['builder']}\b", r"\bbuild\b",
                  r"flow\W{0,2}step\W{0,2}implement", r"attempt\W{0,2}2\b",
                  r"\b(?:turn|reply)\W{0,2}3\b"):
        assert re.search(label, labels, re.I), f"the entry is missing its {label} label"
    assert "09:15:17" in labels

    # the whole saved thought shows, paragraphs and all, whatever the excerpt cap does to replies
    assert "The tester's second thought opens the long way." in out and "z" * 400 in out
    assert "\n" in out[out.index("the long way."):out.index("z" * 400)]

    # a turn that called tools shows the tool names in their recorded order, and not its reply
    tools = next(l for l in out.splitlines() if "grep" in l)
    assert tools.index("read_file") < tools.index("grep")

    # a turn with no tool calls shows a one-line reply excerpt instead: whitespace-collapsed and
    # capped at 160 characters with the ellipsis counted
    line = next(l for l in out.splitlines() if "Start of the tester's reply." in l)
    excerpt = line[line.index("Start of the tester's reply."):]
    assert "Start of the tester's reply. with folded spaces" in excerpt
    assert len(excerpt) <= 160 and (excerpt.endswith("…") or excerpt.endswith("..."))

    # a reply that shared no text shows its positive thinking-token count, and explains why
    assert re.search(r"121 thinking tokens", out)
    assert re.search(r"(?i)didn.{0,2}t share|did not share", out)

    # the reviewer's attempt zero is labelled too
    review = _entry(out, "The reviewer's reply.", earlier="The builder's turn-four thought")
    assert re.search(r"attempt\W{0,2}0\b", review, re.I)

    # a turn that called no tools and said nothing shows no action at all
    quiet = _entry(out, f"factory transcript {t} --run-id {ids['quiet']} --full",
                   earlier="The reviewer's reply.")
    assert "read_file" not in quiet and "grep" not in quiet
    assert not any(re.fullmatch(r"\s*\w+:?\s*", l) for l in quiet.splitlines()), \
        "an empty action line shows"

    # prompts, call arguments and tool results stay out of the view, and a turn that called
    # tools shows its tool names instead of its reply
    for secret in ("SECRET-SYSTEM-PROMPT", "SECRET-TASK-MESSAGE", "SECRET-TOOL-ARGS",
                   "SECRET-TOOL-RESULT", "TESTER-REPLY-WITH-TOOLS"):
        assert secret not in out, secret

    # one copyable transcript command per displayed run, naming the real task and run ID
    for rid in ids.values():
        hint = f"factory transcript {t} --run-id {rid} --full"
        assert out.count(hint) == 1, hint

    # --role test: the strict flow's tester
    assert main(["thoughts", t, "--role", "test"]) == 0
    one = capsys.readouterr().out
    assert "The tester's first thought" in one and "The tester's second thought" in one
    assert "The builder's turn-three thought" not in one and "The reviewer's reply." not in one
    assert "The quiet run's thought" not in one
    assert f"--run-id {ids['tester']}" in one and f"--run-id {ids['builder']}" not in one

    # --step implement: a named flow step
    assert main(["thoughts", t, "--step", "implement"]) == 0
    one = capsys.readouterr().out
    assert "The builder's turn-three thought" in one and "The builder's turn-four thought" in one
    assert "The tester's first thought" not in one and "The reviewer's reply." not in one
    assert "The quiet run's thought" not in one

    # --attempt 0: attempt zero is selectable
    assert main(["thoughts", t, "--attempt", "0"]) == 0
    one = capsys.readouterr().out
    assert "The reviewer's reply." in one
    assert "The tester's first thought" not in one and "The builder's turn-three thought" not in one
    assert "The quiet run's thought" not in one

    # the three filters intersect
    assert main(["thoughts", t, "--role", "build", "--step", "implement", "--attempt", "2"]) == 0
    one = capsys.readouterr().out
    assert "The builder's turn-three thought" in one and "The builder's turn-four thought" in one
    assert "The tester's first thought" not in one and "The reviewer's reply." not in one
    assert "The quiet run's thought" not in one

    # --role build on its own keeps both build runs
    assert main(["thoughts", t, "--role", "build"]) == 0
    one = capsys.readouterr().out
    assert "The builder's turn-three thought" in one and "The quiet run's thought" in one
    assert "The tester's first thought" not in one

    # both commands are documented in the reference
    reference = (Path(__file__).resolve().parents[1] / "docs" / "reference.md").read_text()
    assert "factory thoughts" in reference, "docs/reference.md does not document `factory thoughts`"
    assert "--run-id" in reference, "docs/reference.md does not document `--run-id`"


def _degraded_board(home):
    """The runs the timeline has to survive: a historical row with no step name and a
    pre-thoughts reply, a run whose transcript file is missing, a finished file ending
    mid-write behind a malformed line, a live file whose complete last record still waits for
    its newline, and a row with no transcript recorded at all."""
    db = _db(home)
    t = "demo-t01"

    old = db.start_run(t, "build", 1, model="fake:x")
    _wire(db, old, _transcript(home, t, old, "build", 1, _jsonl([
        _ai(1, "Legacy reply with neither a thought nor a count.",
            tools=[("old_tool", {"path": "x"})]),
        {"type": "ai", "step": 2, "text": "Still working.", "reasoning": "The old run's build thought.",
         "usage": {"in": 100, "out": 20}, "cost_usd": 0.001, "tool_calls": []},   # no recorded time
    ])))
    db.finish_run(old, "committed")

    missing = db.start_run(t, "review", 1, model="fake:x")
    _wire(db, missing, home / "transcripts" / t / f"{missing:05d}-review-1.jsonl")  # never written
    db.finish_run(missing, "APPROVE")

    finished = db.start_run(t, "verify", 1, model="fake:x", flow="default", step="verify")
    _wire(db, finished, _transcript(home, t, finished, "verify", 1,
                                    _jsonl([_ai(1, "Checking.",
                                                reasoning="The verifier's first thought.",
                                                at="2026-12-02T09:20:00.000+00:00")])
                                    + '{"type": "ai", "step": 2, "text": "MALFORMED-LINE-FRAGMENT\n'
                                    + json.dumps(_ai(3, "Done.",
                                                    reasoning="The verifier's thought after the bad "
                                                              "line, recorded without a final newline.",
                                                    at="2026-12-02T09:20:05.000+00:00"))))
    db.finish_run(finished, "pass")

    live = db.start_run(t, "build", 2, model="fake:x", flow="default", step="build")
    _wire(db, live, _transcript(home, t, live, "build", 2,
                                _jsonl([_ai(1, "Building.",
                                            reasoning="The live builder's recorded thought.",
                                            at="2026-12-02T09:30:00.000+00:00")])
                                + json.dumps(_ai(2, "Still writing.",
                                                 reasoning="The live builder's unterminated thought.",
                                                 at="2026-12-02T09:30:05.000+00:00"))))

    silent = db.start_run(t, "plan", 0, model="fake:x")          # no transcript recorded at all
    return db, {"old": old, "missing": missing, "finished": finished, "live": live, "silent": silent}


def test_thoughts_cli_handles_old_missing_and_partial_records(home, capsys):
    db, ids = _degraded_board(home)
    t = "demo-t01"

    assert main(["thoughts", t]) == 0
    out = capsys.readouterr().out

    # a historical row without a step name shows its thought, the flow step falling back to its role
    assert "The old run's build thought." in out
    assert re.search(r"flow\W{0,2}step\W{0,2}build",
                     _entry(out, "The old run's build thought."), re.I)

    # a reply from before thoughts were recorded contributes nothing, not even its tool call
    assert "Legacy reply" not in out and "old_tool" not in out

    # the run whose file is missing is identified as unavailable, and the other runs still read
    assert re.search(rf"(?i)\brun\W{{0,2}}{ids['missing']}\b", out)
    assert re.search(r"(?i)missing|unavailable|absent|not found|unreadable|gone", out)
    for thought in ("The old run's build thought.", "The verifier's first thought.",
                    "The live builder's recorded thought."):
        assert thought in out, thought

    # a malformed complete line is skipped, and a finished file's last record needs no newline
    assert "The verifier's thought after the bad line" in out
    assert "MALFORMED-LINE-FRAGMENT" not in out

    # a live file's complete last record still waits for its newline
    assert "The live builder's unterminated thought." not in out

    # the old row's flow step falls back to its role for filtering as well
    assert main(["thoughts", t, "--step", "build"]) == 0
    one = capsys.readouterr().out
    assert "The old run's build thought." in one and "The live builder's recorded thought." in one
    assert "The verifier's first thought." not in one

    # a run with no recorded transcript contributes nothing, and no run at all matches the
    # other role: both explain the empty result and succeed
    for role in ("plan", "select"):
        assert main(["thoughts", t, "--role", role]) == 0
        said = capsys.readouterr()
        text = said.out + said.err
        assert re.search(r"(?i)thought", text), role
        assert re.search(r"(?i)\b(no|none|nothing|empty|zero|0)\b", text), role

    # a known task with no matching thoughts says so and succeeds
    assert main(["thoughts", "demo-t02"]) == 0
    said = capsys.readouterr()
    text = said.out + said.err
    assert re.search(r"(?i)thought", text)
    assert re.search(r"(?i)\b(no|none|nothing|empty|zero|0)\b", text)

    # an unknown task fails instead
    assert main(["thoughts", "ghost-t01"]) != 0
    said = capsys.readouterr()
    assert "ghost-t01" in said.out + said.err


def _restart_board(home):
    """Two build attempts with the same role, flow step and attempt (a restart), a review run
    between them, the restart still writing its last record, and another task's run whose
    transcript file breaks any reader that opens it."""
    db = _db(home)
    t, other = "demo-t01", "demo-t02"

    first = db.start_run(t, "build", 1, model="fake:x", flow="default", step="build")
    _wire(db, first, _transcript(home, t, first, "build", 1, _jsonl([
        _ai(1, "FIRST BUILD REPLY", reasoning="The first build attempt's thought.",
            at="2026-12-02T09:00:00.000+00:00")])))
    db.finish_run(first, "committed")

    review = db.start_run(t, "review", 0, model="fake:x")
    _wire(db, review, _transcript(home, t, review, "review", 0, _jsonl([
        _ai(1, "The review reply.", reasoning="The review run's thought.",
            at="2026-12-02T09:05:00.000+00:00")])))
    db.finish_run(review, "APPROVE")

    second = db.start_run(t, "build", 1, model="fake:x", flow="default", step="build")
    _wire(db, second, _transcript(home, t, second, "build", 1,
                                  _jsonl([_ai(1, "SECOND BUILD REPLY",
                                              reasoning="The second build attempt's thought.",
                                              at="2026-12-02T09:10:00.000+00:00")])
                                  + '{"type": "ai", "step": 2, "text": "PARTIAL-UNFINISHED-RECORD'))

    foreign = db.start_run(other, "review", 0, model="fake:x")
    _wire(db, foreign, _transcript(home, other, foreign, "review", 0, "THIS LINE IS NOT JSON\n"))
    return db, {"first": first, "review": review, "second": second, "foreign": foreign}


def test_thoughts_hint_opens_exact_transcript(home, capsys):
    db, ids = _restart_board(home)
    t = "demo-t01"

    # every displayed run ends with a copyable command that selects exactly that run
    assert main(["thoughts", t]) == 0
    out = capsys.readouterr().out
    for key in ("first", "review", "second"):
        assert out.count(f"factory transcript {t} --run-id {ids[key]} --full") == 1
    assert "The second build attempt's thought." in out
    assert "PARTIAL-UNFINISHED-RECORD" not in out       # the run is still writing that record

    # the hinted command opens exactly the run it names
    assert main(["transcript", t, "--run-id", str(ids["first"]), "--full"]) == 0
    one = capsys.readouterr().out
    assert "FIRST BUILD REPLY" in one and "SECOND BUILD REPLY" not in one

    # ... including the restarted attempt, while its transcript has an unfinished last record
    assert main(["transcript", t, "--run-id", str(ids["second"]), "--full"]) == 0
    one = capsys.readouterr().out
    assert "SECOND BUILD REPLY" in one and "FIRST BUILD REPLY" not in one
    assert "PARTIAL-UNFINISHED-RECORD" not in one

    assert main(["transcript", t, "--run-id", str(ids["review"]), "--full"]) == 0
    assert "The review run's thought." in capsys.readouterr().out

    # a foreign run ID belongs to another task: rejected without opening that run's file
    assert main(["transcript", t, "--run-id", str(ids["foreign"]), "--full"]) != 0
    said = capsys.readouterr()
    assert "THIS LINE IS NOT JSON" not in said.out + said.err
    assert "FIRST BUILD REPLY" not in said.out + said.err

    # a run ID that matches nothing is rejected too
    assert main(["transcript", t, "--run-id", "999", "--full"]) != 0
    said = capsys.readouterr()
    assert "FIRST BUILD REPLY" not in said.out + said.err

    # exact selection plus a filter that excludes the run reports no match
    assert main(["transcript", t, "--run-id", str(ids["first"]), "--role", "review", "--full"]) != 0
    assert "FIRST BUILD REPLY" not in capsys.readouterr().out

    # without --run-id the command keeps its old selections: the latest run, --all, and filters
    assert main(["transcript", t, "--full"]) == 0
    one = capsys.readouterr().out
    assert "SECOND BUILD REPLY" in one and "FIRST BUILD REPLY" not in one
    assert "The review run's thought." not in one              # one run, not all of them

    assert main(["transcript", t, "--all", "--full"]) == 0
    one = capsys.readouterr().out
    assert "FIRST BUILD REPLY" in one and "SECOND BUILD REPLY" in one
    assert "The review run's thought." in one

    assert main(["transcript", t, "--role", "review", "--full"]) == 0
    one = capsys.readouterr().out
    assert "The review run's thought." in one and "SECOND BUILD REPLY" not in one


# ------------------------------------------------ following a task (thought-timeline-t02)
#
# A follower is driven through the real CLI, and the board changes between its polls: the wait
# it sleeps between two polls is the only place a test can act, so every wait runs the next
# scripted step instead of sleeping. Nothing measures wall-clock time, so the tests stay
# deterministic. tests/_thought_timeline_fixture_check.py rebuilds the boards and the transcript
# bytes those steps change, outside pytest, and checks they are the shape the assertions assume.

# The thoughts the scripted replies carry; each test matches them to see what its follower printed.
_FIRST = "The first attempt's recorded thought."
_RETRY = "The retry's first thought."
_SPLIT = "The retry's second thought completes a line written in two parts."
_BOUNDARY = "The boundary reply's thought lands after the snapshot was read."
_HANDOFF = "The reviewer's thought, from a run whose file appeared after the run started."
_NEW_RETRY = "The third attempt's thought, from a run the follower had not seen."
_DRAIN = "The last reply's thought, appended as the task finished."
_LIVE_FIRST = "The live task's first thought."
_LIVE_SECOND = "The live task's second thought."
_LIVE_LAST = "The live task's last thought, appended as its worker was recorded dead."
_BUILD = "The builder's thought, which a review follower shows none of."
_REVIEWED = "The reviewer's thought, printed once its run starts."
_REVIEW_LAST = "The reviewer's last thought, drained after the task finished."
_DONE = "The finished task's recorded thought."
_RUNNING = "The interrupted task's first thought."
_RUNNING_SECOND = "The interrupted task's second thought."

_POLL_ALLOWANCE = 8
# Waits a follower may spend without progress before the scripted wait fails the test, so a
# follower that never stops -- or never prints the reply a step waits for -- cannot hang it.


class _FollowerScript:
    """The board mutations a follow should observe, applied one step per wait between polls.

    A step is `(after, actions)`: its callables run at the first wait whose collected output
    already holds `after` (`None` runs at the next wait whatever was printed), so a follower
    that needs more than one poll to notice a mutation is not miscounted. Every wait collects
    what the poll before it printed, and a step can mark the next poll as one that must print
    nothing because the board did not change. A follower that makes no progress for
    `_POLL_ALLOWANCE` waits fails the test instead of hanging it.
    """

    def __init__(self, capsys, steps, allowance=_POLL_ALLOWANCE):
        self.capsys, self.steps, self.allowance = capsys, list(steps), allowance
        self.waited = 0            # waits the follower has taken
        self.step_waits = []        # the wait each step ran at
        self.chunks = []            # what each poll printed, one entry per wait
        self.quiet = []             # what polls printed while the board was quiet
        self.out = ""               # everything the follower printed, its final drain included
        self._quiet_next = False

    def note_quiet(self):
        """Mark the next poll as one that must print nothing: the board did not change."""
        self._quiet_next = True

    def collect(self):
        """What the follower printed after its last wait -- its final drain -- added to `out`."""
        chunk = self.capsys.readouterr().out
        self.chunks.append(chunk)
        self.out += chunk
        return chunk

    def wait(self, _secs=None):
        chunk = self.capsys.readouterr().out
        self.chunks.append(chunk)
        self.out += chunk
        self.waited += 1
        if self._quiet_next:
            self.quiet.append(chunk)
            self._quiet_next = False
        last = self.step_waits[-1] if self.step_waits else 0
        if self.waited - last > self.allowance:
            stuck = f", still waiting for {self.steps[0][0]!r}" if self.steps and self.steps[0][0] else ""
            # pytest.fail raises BaseException, so a follower that swallows errors cannot hide it
            pytest.fail(f"the follower is still polling after {self.waited} waits{stuck}")
        if not self.steps:
            return
        after, actions = self.steps[0]
        if after is not None and after not in self.out:
            return
        self.steps.pop(0)
        self.step_waits.append(self.waited)
        for action in actions:
            action()


def _following(monkeypatch, capsys, steps, allowance=_POLL_ALLOWANCE):
    """A follower whose waits between polls run the scripted board mutations.

    Whatever module the follower waits in, its sleep runs the next step instead, so the tests
    change the board between two polls without sleeping.
    """
    script = _FollowerScript(capsys, steps, allowance)
    monkeypatch.setattr(time, "sleep", script.wait)                     # `import time` + time.sleep(...)
    monkeypatch.setattr(observe, "sleep", script.wait, raising=False)   # `from time import sleep`
    monkeypatch.setattr(cli, "sleep", script.wait, raising=False)
    return script


class _FlushCount:
    """sys.stdout with counted flushes, so a test can tell when an entry reached the terminal."""

    def __init__(self, stream):
        self.stream, self.flushes = stream, 0

    def write(self, *args):
        return self.stream.write(*args)

    def flush(self):
        self.flushes += 1
        return self.stream.flush()

    def __getattr__(self, name):
        return getattr(self.stream, name)


def _interrupt():
    """Ctrl-C: the wait between polls is where a real interrupt reaches the follower."""
    raise KeyboardInterrupt


def _append(path, text):
    """Append to a transcript the way the pipeline's writer does: one open, one write."""
    with path.open("a") as f:
        f.write(text)


def _planned(home, task_id, run_id, role, attempt):
    """The transcript path the pipeline wires into a run before the file exists."""
    return home / "transcripts" / task_id / f"{run_id:05d}-{role}-{attempt}.jsonl"


def _run_path(db, run_id):
    """The transcript path a run's own board row records."""
    row = db.conn.execute("SELECT transcript FROM runs WHERE id=?", (run_id,)).fetchone()
    return Path(row["transcript"])


def _split_line(record):
    """(whole line, first write, second write) of one record, as a writer interrupted mid-line.

    The pipeline writes each record with one write of `json.dumps(record) + "\n"`, so a follower
    reading the file between the two halves of a split write must hold the unfinished line back
    until its newline arrives.
    """
    line = json.dumps(record)
    cut = len(line) // 2
    return line, line[:cut], line[cut:]


def _append_after_snapshot(monkeypatch, path, line):
    """Make a reply land at the snapshot-to-follow boundary, and tell the test when it did.

    The snapshot's own reader returns first and the reply is appended then, so a follower that
    resumes from what the snapshot read delivers the reply with its next poll, while one that
    resumes from the file's current size never prints it. The returned callable says whether the
    reply landed, so a follower that snapshots another way still gets it at its first wait.
    """
    real = observe.thought_timeline
    landed = []

    def reader(*args, **kwargs):
        groups = real(*args, **kwargs)
        if not landed:
            landed.append(True)
            _append(path, line)
        return groups

    monkeypatch.setattr(observe, "thought_timeline", reader)

    def appended():
        return bool(landed)

    return appended


def _follow_board(home):
    """One task for a follower to watch: a live worker, a first build attempt with one reply, a
    second attempt whose last line is only half written, and a review run the pipeline wired up
    before its transcript file existed.

    Returns the board, the three run ids, and the reply texts the scripted steps append: the
    boundary reply, the second half of the split line, the reviewer's reply, the new retry's
    first reply, and its last reply.
    """
    db = _db(home)
    t = "demo-t01"
    db.update(t, status="building")
    db.claim(t, os.getpid())               # a live worker, so the follower keeps observing

    first = db.start_run(t, "build", 1, model="fake:x", flow="two-pass", step="implement")
    _wire(db, first, _transcript(home, t, first, "build", 1, _jsonl([
        _ai(1, "The first attempt's reply.", reasoning=_FIRST,
            at="2026-12-02T09:00:00.000+00:00")])))

    _, head, tail = _split_line(_ai(2, "The retry's second reply.", reasoning=_SPLIT,
                                    at="2026-12-02T09:10:05.000+00:00"))
    split = db.start_run(t, "build", 2, model="fake:x", flow="two-pass", step="implement")
    _wire(db, split, _transcript(home, t, split, "build", 2, _jsonl([
        _ai(1, "The retry's first reply.", reasoning=_RETRY,
            at="2026-12-02T09:10:00.000+00:00")]) + head))

    late = db.start_run(t, "review", 0, model="fake:x", flow="default", step="review")
    _wire(db, late, _planned(home, t, late, "review", 0))     # wired, but not written yet
    return db, {"first": first, "split": split, "late": late}, {
        "boundary": json.dumps(_ai(2, "The boundary reply.", reasoning=_BOUNDARY,
                                   at="2026-12-02T09:20:00.000+00:00")) + "\n",
        "tail": tail + "\n",
        "review": _jsonl([_ai(1, "The reviewer's reply.", reasoning=_HANDOFF,
                              at="2026-12-02T09:30:00.000+00:00")]),
        "retry": _jsonl([_ai(1, "The third attempt's reply.", reasoning=_NEW_RETRY,
                             at="2026-12-02T09:40:00.000+00:00")]),
        "drain": _jsonl([_ai(2, "The third attempt's last reply.", reasoning=_DRAIN,
                             at="2026-12-02T09:50:00.000+00:00")]),
    }


def test_thoughts_follow_emits_split_reply_and_next_attempt_once(home, capsys, monkeypatch):
    db, ids, texts = _follow_board(home)
    t = "demo-t01"
    paths = {key: _run_path(db, rid) for key, rid in ids.items()}
    landed = _append_after_snapshot(monkeypatch, paths["first"], texts["boundary"])
    flushed = []

    def append_boundary():
        """The boundary reply, unless the snapshot's own read already made it land."""
        if not landed():
            _append(paths["first"], texts["boundary"])

    def start_retry():
        """A new build attempt starts while the task is being followed."""
        run = db.start_run(t, "build", 3, model="fake:x", flow="two-pass", step="implement")
        _wire(db, run, _transcript(home, t, run, "build", 3, texts["retry"]))
        ids["retry"] = run

    def finish_task():
        """The last reply lands, every run ends and the task finishes."""
        _append(_run_path(db, ids["retry"]), texts["drain"])
        for rid in (ids["first"], ids["split"], ids["late"], ids["retry"]):
            db.finish_run(rid, "committed")
        db.update(t, status="merged")

    split_done = []            # the waits already collected when the split line was completed
    counter = _FlushCount(sys.stdout)
    monkeypatch.setattr(sys, "stdout", counter)
    script = _following(monkeypatch, capsys, [
        (None, [append_boundary]),                      # a reply lands at the snapshot-to-follow boundary
        (_BOUNDARY, [lambda: _append(paths["split"], texts["tail"]),      # ... then the split line
                     lambda: split_done.append(len(script.chunks))]),     #     is completed
        (_SPLIT, [lambda: script.note_quiet()]),       # quiet polls: the board did not change
        (None, [lambda: script.note_quiet()]),
        (None, [lambda: script.note_quiet()]),
        (None, [lambda: setattr(counter, "flushes", 0),          # the next entry is flushed as it prints
                lambda: _append(paths["late"], texts["review"])]),   # the review run's file appears
        (_HANDOFF, [start_retry, lambda: flushed.append(counter.flushes)]),   # a new attempt starts
        (_NEW_RETRY, [finish_task]),                    # the task ends with one more reply in it
    ])
    assert main(["thoughts", t, "--follow"]) == 0
    script.collect()
    out = script.out

    # every reply is printed once, in the order it arrived: the snapshot's two, then the boundary
    # reply, the completed split line, the reviewer's, the new retry's and the drained last one
    marks = [_FIRST, _RETRY, _BOUNDARY, _SPLIT, _HANDOFF, _NEW_RETRY, _DRAIN]
    for thought in marks:
        assert out.count(thought) == 1, thought
    assert _FIRST in script.chunks[0] and _RETRY in script.chunks[0], \
        "the snapshot is not printed before the first poll"
    assert [out.index(thought) for thought in marks] == sorted(out.index(thought) for thought in marks), \
        "the follower did not print its replies in the order they arrived"

    # the half-written line is held back until its newline arrives, and is then printed once
    assert split_done, "the step that completes the split line never ran"
    held = "".join(script.chunks[:split_done[0]])            # printed before that line was completed
    assert _SPLIT not in held, "an incomplete trailing line was consumed before its newline"
    assert _SPLIT in "".join(script.chunks[split_done[0]:])

    # idle polls reread nothing: while the board is quiet no entry and no hint is printed again
    quiet = "".join(script.quiet)
    assert not any(thought in quiet for thought in marks)
    assert "factory transcript" not in quiet

    # the entries printed while following reuse the snapshot's labels
    for thought, rid, labels, at in (
        (_BOUNDARY, ids["first"], (r"\bbuild\b", r"flow\W{0,2}step\W{0,2}implement",
                                  r"attempt\W{0,2}1\b", r"\b(?:turn|reply)\W{0,2}2\b"), "09:20:00"),
        (_HANDOFF, ids["late"], (r"\breview\b", r"attempt\W{0,2}0\b", r"\b(?:turn|reply)\W{0,2}1\b"), None),
        (_NEW_RETRY, ids["retry"], (r"\bbuild\b", r"flow\W{0,2}step\W{0,2}implement",
                                    r"attempt\W{0,2}3\b", r"\b(?:turn|reply)\W{0,2}1\b"), "09:40:00"),
    ):
        block = _entry(next(c for c in script.chunks if thought in c), thought)
        for label in (rf"\brun\W{{0,2}}{rid}\b", *labels):
            assert re.search(label, block, re.I), label
        if at:
            assert at in block

    # every displayed run keeps its copyable exact-run transcript command
    for rid in ids.values():
        assert f"factory transcript {t} --run-id {rid} --full" in out

    # a new entry is flushed as it is printed, not buffered until the follower stops
    assert flushed and flushed[0] > 0, "the follower buffered a new entry instead of flushing it"


def _stopping_board(home):
    """Four tasks a follower has to stop on: one queued with no run yet, one whose live worker
    is recorded dead while it is followed, one already finished, and one that is interrupted."""
    from conftest import TASK

    db = _db(home)
    for task in parse_text(plan_text(TASK.replace("demo-", "other-")), "docs/plans/x/other.md"):
        db.upsert_task(task)

    db.update("demo-t01", status="queued")            # no runs yet: a follower waits for one

    live = "demo-t02"
    db.update(live, status="building")
    db.claim(live, os.getpid())
    worker = db.start_run(live, "build", 1, model="fake:x", flow="default", step="build")
    _wire(db, worker, _transcript(home, live, worker, "build", 1, _jsonl([
        _ai(1, "The live task's first reply.", reasoning=_LIVE_FIRST,
            at="2026-12-02T09:00:00.000+00:00")])))

    done = "other-t01"
    db.update(done, status="merged")
    finished = db.start_run(done, "build", 1, model="fake:x", flow="default", step="build")
    _wire(db, finished, _transcript(home, done, finished, "build", 1, _jsonl([
        _ai(1, "The finished task's reply.", reasoning=_DONE,
            at="2026-12-02T09:00:00.000+00:00")])))
    db.finish_run(finished, "committed")

    running = "other-t02"
    db.update(running, status="building")
    db.claim(running, os.getpid())
    interrupted = db.start_run(running, "build", 1, model="fake:x", flow="default", step="build")
    _wire(db, interrupted, _transcript(home, running, interrupted, "build", 1, _jsonl([
        _ai(1, "The interrupted task's first reply.", reasoning=_RUNNING,
            at="2026-12-02T09:00:00.000+00:00")])))
    return db, {"worker": worker, "finished": finished, "interrupted": interrupted}


def test_thoughts_follow_waits_drains_and_stops(home, capsys, monkeypatch):
    db, ids = _stopping_board(home)
    t, live, done, running = "demo-t01", "demo-t02", "other-t01", "other-t02"

    def start_build():
        """The worker picks the queued task up and the builder replies."""
        run = db.start_run(t, "build", 1, model="fake:x", flow="default", step="build")
        db.update(t, status="building")
        db.claim(t, os.getpid())
        _wire(db, run, _transcript(home, t, run, "build", 1, _jsonl([
            _ai(1, "The builder's reply.", reasoning=_BUILD,
                at="2026-12-02T09:10:00.000+00:00")])))
        ids["build"] = run

    def start_review():
        """The reviewer returns a thought; the review follower starts printing."""
        run = db.start_run(t, "review", 0, model="fake:x", flow="default", step="review")
        _wire(db, run, _transcript(home, t, run, "review", 0, _jsonl([
            _ai(1, "The reviewer's reply.", reasoning=_REVIEWED,
                at="2026-12-02T09:20:00.000+00:00")])))
        ids["review"] = run

    def finish_task():
        """The reviewer's last reply lands, both runs end and the task finishes."""
        _append(_run_path(db, ids["review"]), _jsonl([
            _ai(2, "The reviewer's last reply.", reasoning=_REVIEW_LAST,
                at="2026-12-02T09:30:00.000+00:00")]))
        for rid in (ids["build"], ids["review"]):
            db.finish_run(rid, "committed")
        db.update(t, status="merged")

    # a queued task is waited for, the same filter holds across the handoff, and the task's last
    # reply is drained before the follower stops
    script = _following(monkeypatch, capsys, [
        (None, [lambda: script.note_quiet()]),   # a queued task: the follower waits, printing nothing
        (None, [lambda: script.note_quiet()]),
        (None, [start_build]),                   # the builder replies; the review filter shows none of it
        (None, [lambda: script.note_quiet()]),
        (None, [start_review]),                   # ... until the reviewer returns a thought
        (_REVIEWED, [finish_task]),              # the task ends with one more reply in the review run
    ])
    assert main(["thoughts", t, "--follow", "--role", "review"]) == 0
    script.collect()
    out = script.out
    assert out.count(_REVIEWED) == 1 and out.count(_REVIEW_LAST) == 1
    assert _BUILD not in out, "a filtered follower printed a reply it was filtered out of"
    assert f"--run-id {ids['build']}" not in out
    assert f"factory transcript {t} --run-id {ids['review']} --full" in out
    assert script.waited >= 6, "the follower did not wait for a run"
    block = _entry(next(c for c in script.chunks if _REVIEWED in c), _REVIEWED)
    for label in (rf"\brun\W{{0,2}}{ids['review']}\b", r"\breview\b", r"attempt\W{0,2}0\b"):
        assert re.search(label, block, re.I), label
    quiet = "".join(script.quiet)
    assert _BUILD not in quiet and "factory transcript" not in quiet

    # a follower whose active worker is recorded dead drains the reply that landed with that
    # news and stops, leaving the board alone
    worker_path = _run_path(db, ids["worker"])
    dead = _dead_pid()
    script = _following(monkeypatch, capsys, [
        (None, [lambda: _append(worker_path, _jsonl([
            _ai(2, "The live task's second reply.", reasoning=_LIVE_SECOND,
                at="2026-12-02T09:10:00.000+00:00")]))]),
        (_LIVE_SECOND, [lambda: db.update(live, pid=dead),      # the worker is recorded dead
                        lambda: _append(worker_path, _jsonl([
                            _ai(3, "The live task's last reply.", reasoning=_LIVE_LAST,
                                at="2026-12-02T09:20:00.000+00:00")]))]),
    ])
    assert main(["thoughts", live, "--follow"]) == 0
    script.collect()
    out = script.out
    assert out.count(_LIVE_FIRST) == 1 and out.count(_LIVE_SECOND) == 1
    assert out.count(_LIVE_LAST) == 1, "the reply that landed with the dead worker was dropped"
    row = open_db(home).task(live)
    assert row["status"] == "building" and not pid_alive(row["pid"])
    assert [r["outcome"] for r in open_db(home).runs(live)] == [None]

    # an already finished task prints its snapshot and returns promptly, through both spellings
    for flag in ("--follow", "-f"):
        script = _following(monkeypatch, capsys, [], allowance=3)
        assert main(["thoughts", done, flag]) == 0
        script.collect()
        assert script.out.count(_DONE) == 1, flag
        assert script.waited <= 3, "a finished task has nothing to wait for"

    # Ctrl-C lands in the wait between polls: the follower exits cleanly and leaves the worker,
    # its run and its transcript exactly as they were
    path = _run_path(db, ids["interrupted"])
    second = _jsonl([_ai(2, "The interrupted task's second reply.", reasoning=_RUNNING_SECOND,
                         at="2026-12-02T09:10:00.000+00:00")])
    script = _following(monkeypatch, capsys, [
        (None, [lambda: _append(path, second)]),       # a reply arrives while it is followed
        (_RUNNING_SECOND, [_interrupt]),               # Ctrl-C reaches it in its wait
    ])
    assert main(["thoughts", running, "--follow"]) == 0      # the CLI's followers return 0 on Ctrl-C
    script.collect()
    said = capsys.readouterr()
    out = script.out
    assert out.count(_RUNNING) == 1 and out.count(_RUNNING_SECOND) == 1
    assert "Traceback" not in out + said.err
    row = open_db(home).task(running)
    assert row["status"] == "building" and row["pid"] == os.getpid()
    assert [r["outcome"] for r in open_db(home).runs(running)] == [None]
    assert path.read_text().endswith(second)

    # following is documented beside the snapshot command it reuses
    reference = (Path(__file__).resolve().parents[1] / "docs" / "reference.md").read_text()
    rows = [line for line in reference.splitlines() if "factory thoughts" in line]
    assert rows and any("--follow" in line for line in rows), \
        "docs/reference.md does not document following a task's thoughts"
