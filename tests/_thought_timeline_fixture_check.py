"""Recreate the thought-timeline-t01 test fixtures and prove they are what the tests assume.

Run: uv run --offline python tests/_thought_timeline_fixture_check.py [orders degraded restart]

Builds the boards and transcript files the three new tests/test_observe.py tests build inside
pytest -- the four labelled runs, the historical row with no step name and its pre-thoughts
reply, the run whose transcript file is missing, the finished file that ends mid-write behind a
malformed line, the live file whose complete last record still waits for its newline, the row
with no transcript recorded at all, the restarted build attempt still writing its last record,
and the foreign task's unparsable transcript -- and checks each is the shape the tests assume:
db.runs returns the runs in ID order, the rows carry the role, flow step and attempt the filters
select on, the transcript bytes end where the reader's newline rules need them to, and the
secrets the timeline must keep out are in the files to be kept out. No factory CLI command runs:
the reads the timeline performs are the implementation's, so the checks pass before the change
lands as well as after it.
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


CHECKS = {"orders": check_orders, "degraded": check_degraded, "restart": check_restart}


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
