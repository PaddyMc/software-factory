"""Recreate the thought-timeline test fixtures and prove they are what the tests assume.

Run: uv run --offline python tests/_thought_timeline_fixture_check.py
        [orders degraded restart follow stopping]

Builds the boards and transcript files the tests/test_observe.py tests build inside pytest -- the
four labelled runs, the historical row with no step name and its pre-thoughts reply, the run whose
transcript file is missing, the finished file that ends mid-write behind a malformed line, the live
file whose complete last record still waits for its newline, the row with no transcript recorded at
all, the restarted build attempt still writing its last record, the foreign task's unparsable
transcript, the half written line a follower must hold back, the review run wired up before its
file exists, and the four tasks a follower has to stop on -- and checks each is the shape the tests
assume: db.runs returns the runs in ID order, the rows carry the role, flow step and attempt the
filters select on, the transcript bytes end where the reader's newline rules need them to, the
appends the scripted steps make land in those bytes, and the secrets the timeline must keep out
are in the files to be kept out. No factory CLI command runs: the reads the timeline performs are
the implementation's, so the checks pass before the change lands as well as after it.
"""

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_observe as T      # noqa: E402  (the fixture builders live in the test module)


def _rows(db, task_id):
    return {row["id"]: row for row in db.runs(task_id)}


def _events(path):
    """The transcript's records: every line is a complete JSON object in these files."""
    return [json.loads(line) for line in path.read_text().splitlines()]


def check_orders(root):
    """test_thoughts_cli_orders_and_filters_runs: four labelled runs, in run ID order."""
    db, ids = T._labelled_board(root)
    rows = _rows(db, "demo-t01")
    assert list(rows) == sorted(ids.values()), "db.runs is not in run ID order"
    for key, role, step, attempt in (("tester", "test", "test", 1), ("builder", "build", "implement", 2),
                                     ("reviewer", "review", "review", 0), ("quiet", "build", "build", 1)):
        row = rows[ids[key]]
        assert (row["role"], row["step"], row["attempt"]) == (role, step, attempt), key
        assert row["outcome"] is not None, key                     # finished: all records complete
        path = Path(row["transcript"])
        assert path.is_file() and path.read_text().endswith("\n"), key
        _events(path)                                            # every line is a complete record

    tester = _events(Path(rows[ids["tester"]]["transcript"]))
    assert [e["type"] for e in tester] == ["system", "human", "ai", "tool", "ai"]
    for secret in ("SECRET-SYSTEM-PROMPT", "SECRET-TASK-MESSAGE", "SECRET-TOOL-ARGS",
                   "SECRET-TOOL-RESULT", "TESTER-REPLY-WITH-TOOLS"):
        assert secret in Path(rows[ids["tester"]]["transcript"]).read_text(), secret
    first, second = tester[2], tester[4]
    assert first["tool_calls"][0]["name"] == "read_file"
    assert second["reasoning"].count("\n\n") == 1 and len(second["reasoning"]) > 160
    assert len(" ".join(second["text"].split())) > 160            # the cap bites the reply, not the thought

    builder = _events(Path(rows[ids["builder"]]["transcript"]))
    assert [e["step"] for e in builder] == [3, 4]
    assert [call["name"] for call in builder[0]["tool_calls"]] == ["read_file", "grep"]
    assert builder[0]["at"] > builder[1]["at"]                    # append order is not timestamp order

    reviewer = _events(Path(rows[ids["reviewer"]]["transcript"]))[0]
    assert reviewer["reasoning"] == "" and reviewer["usage"]["reasoning"] == 121

    quiet = _events(Path(rows[ids["quiet"]]["transcript"]))[0]
    assert quiet["text"] == "" and quiet["tool_calls"] == []

    assert db.task("ghost-t01") is None and db.task("demo-t02")["id"] == "demo-t02"
    print("orders fixture ok")


def check_degraded(root):
    """test_thoughts_cli_handles_old_missing_and_partial_records."""
    db, ids = T._degraded_board(root)
    rows = _rows(db, "demo-t01")

    old = rows[ids["old"]]
    assert old["step"] is None and old["outcome"] is not None     # a historical row, finished
    legacy, later = _events(Path(old["transcript"]))
    assert "reasoning" not in legacy and "reasoning" not in legacy["usage"]
    assert legacy["tool_calls"][0]["name"] == "old_tool"
    assert "at" not in later and later["reasoning"] == "The old run's build thought."

    missing = rows[ids["missing"]]
    assert missing["transcript"] and not Path(missing["transcript"]).exists()

    finished = rows[ids["finished"]]
    assert finished["step"] == "verify" and finished["outcome"] is not None
    text = Path(finished["transcript"]).read_text()
    assert not text.endswith("\n") and text.count("\n") == 2      # a final record with no newline
    lines = text.splitlines()
    assert "The verifier's first thought." in json.loads(lines[0])["reasoning"]
    try:
        json.loads(lines[1])
        raise AssertionError("the malformed complete line parses")
    except json.JSONDecodeError:
        pass
    assert "recorded without a final newline" in json.loads(lines[2])["reasoning"]

    live = rows[ids["live"]]
    assert live["outcome"] is None and live["ended_at"] is None   # still running
    text = Path(live["transcript"]).read_text()
    assert not text.endswith("\n") and text.count("\n") == 1      # its last record is unterminated
    last = json.loads(text.splitlines()[-1])                     # but complete JSON all the same
    assert last["reasoning"] == "The live builder's unterminated thought."

    silent = rows[ids["silent"]]
    assert silent["role"] == "plan" and silent["transcript"] is None
    print("degraded fixture ok")


def check_restart(root):
    """test_thoughts_hint_opens_exact_transcript."""
    db, ids = T._restart_board(root)
    mine, theirs = _rows(db, "demo-t01"), _rows(db, "demo-t02")
    first, second = mine[ids["first"]], mine[ids["second"]]
    for row in (first, second):
        assert (row["role"], row["step"], row["attempt"]) == ("build", "build", 1)   # the restart
        assert row["transcript"] and Path(row["transcript"]).is_file()
    assert first["outcome"] is not None and second["outcome"] is None   # the restart is still running
    assert Path(first["transcript"]).read_text().endswith("\n")
    text = Path(second["transcript"]).read_text()
    assert not text.endswith("\n") and text.endswith("PARTIAL-UNFINISHED-RECORD")
    try:
        json.loads(text.splitlines()[-1])
        raise AssertionError("the unfinished record parses")
    except json.JSONDecodeError:
        pass
    foreign = theirs[ids["foreign"]]
    assert foreign["task_id"] == "demo-t02" and ids["foreign"] not in mine
    assert Path(foreign["transcript"]).read_text() == "THIS LINE IS NOT JSON\n"
    print("restart fixture ok")


def check_follow(root):
    """test_thoughts_follow_emits_split_reply_and_next_attempt_once: a task mid-follow."""
    db, ids, texts = T._follow_board(root)
    rows = _rows(db, "demo-t01")
    task = db.task("demo-t01")
    assert task["status"] == "building" and T.pid_alive(task["pid"])   # a live worker to follow
    assert list(rows) == sorted(ids.values()), "db.runs is not in run ID order"

    first = rows[ids["first"]]
    assert (first["role"], first["step"], first["attempt"]) == ("build", "implement", 1)
    path = Path(first["transcript"])
    assert T._run_path(db, ids["first"]) == path            # the lookup uses the id the board made
    assert path.read_text().endswith("\n")
    assert [e["reasoning"] for e in _events(path)] == [T._FIRST]

    split = rows[ids["split"]]
    assert (split["role"], split["step"], split["attempt"]) == ("build", "implement", 2)
    path = Path(split["transcript"])
    assert T._run_path(db, ids["split"]) == path
    text = path.read_text()
    assert not text.endswith("\n")                           # its last line is half written
    lines = text.splitlines()
    assert lines[0].endswith("}") and json.loads(lines[0])["reasoning"] == T._RETRY
    try:
        json.loads(lines[-1])
        raise AssertionError("the half written line parses on its own")
    except json.JSONDecodeError:
        pass
    # ... and the step that completes it turns those bytes into the record the test matches
    before = len(text)
    T._append(path, texts["tail"])
    text = path.read_text()
    assert len(text) > before and text.endswith("\n")
    assert [e["reasoning"] for e in _events(path)] == [T._RETRY, T._SPLIT]

    late = rows[ids["late"]]
    assert (late["role"], late["step"], late["attempt"]) == ("review", "review", 0)
    path = Path(late["transcript"])
    assert path == T._planned(root, "demo-t01", ids["late"], "review", 0)
    assert not path.exists()                                 # wired up, but not written yet
    # ... and the step that starts the reviewer writing creates it where the row points
    T._append(path, texts["review"])
    assert [e["reasoning"] for e in _events(path)] == [T._HANDOFF]

    for key, thought in (("boundary", T._BOUNDARY), ("retry", T._NEW_RETRY), ("drain", T._DRAIN)):
        assert [e["reasoning"] for e in
                (json.loads(line) for line in texts[key].splitlines())] == [thought], key
    print("follow fixture ok")


def check_stopping(root):
    """test_thoughts_follow_waits_drains_and_stops: the tasks a follower has to stop on."""
    db, ids = T._stopping_board(root)
    assert db.task("demo-t01")["status"] == "queued"
    assert db.runs("demo-t01") == []                        # nothing to follow yet: it must wait

    live = db.task("demo-t02")
    assert live["status"] == "building" and T.pid_alive(live["pid"])
    worker = _rows(db, "demo-t02")[ids["worker"]]
    assert worker["outcome"] is None                        # its run is still open
    path = Path(worker["transcript"])
    assert [e["reasoning"] for e in _events(path)] == [T._LIVE_FIRST]
    # ... the step that adds its next reply lands in the bytes the follower reads
    second = T._ai(2, "The live task's second reply.", reasoning=T._LIVE_SECOND,
                   at="2026-12-02T09:10:00.000+00:00")
    T._append(path, T._jsonl([second]))
    assert [e["reasoning"] for e in _events(path)] == [T._LIVE_FIRST, T._LIVE_SECOND]
    # ... and recording the worker dead changes exactly the liveness a follower checks
    dead = T._dead_pid()
    assert not T.pid_alive(dead)
    db.update("demo-t02", pid=dead)
    row = db.task("demo-t02")
    assert row["status"] == "building" and not T.pid_alive(row["pid"])

    done = db.task("other-t01")
    assert done["status"] == "merged"                       # already finished: snapshot only
    finished = _rows(db, "other-t01")[ids["finished"]]
    assert finished["outcome"] is not None
    assert [e["reasoning"] for e in _events(Path(finished["transcript"]))] == [T._DONE]

    running = db.task("other-t02")
    assert running["status"] == "building" and T.pid_alive(running["pid"])
    interrupted = _rows(db, "other-t02")[ids["interrupted"]]
    assert interrupted["outcome"] is None
    assert [e["reasoning"] for e in
            _events(Path(interrupted["transcript"]))] == [T._RUNNING]
    print("stopping fixture ok")


CHECKS = {"orders": check_orders, "degraded": check_degraded, "restart": check_restart,
          "follow": check_follow, "stopping": check_stopping}


def main() -> int:
    wanted = sys.argv[1:] or list(CHECKS)
    for name in wanted:
        assert name in CHECKS, name
    with tempfile.TemporaryDirectory(prefix="thought-timeline-fixture-") as tmp:
        for name in wanted:
            home = Path(tmp) / name
            home.mkdir()
            CHECKS[name](home)
    print("fixture check ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
