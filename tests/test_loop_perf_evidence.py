"""Bench evidence for the agent-loop workstream (docs/plans/agent-loop-perf.md#evidence-per-run).

`factory.bench.loop_evidence.read(run_dir)` joins a bench run's results.json with each
recorded cell's closed factory.db into one portable record:

    run       the run identity from results.json (id, factory, sandbox, repeat, ...)
    variants  the resolved per-step settings per arm: model, prompt_sha, max_steps, loop
    cases     the case digests (kind, base, fixture_sha)
    cells     one record per cell, carrying the results.json fields (variant, case, repeat,
              outcome, seconds, attempts, cost_usd) plus

              role_runs     every role invocation of the cell: step, role, model, attempt,
                            outcome, seconds, calls, tokens_in, tokens_out, cost_usd
              step_totals   {step: {seconds, calls, cost_usd, times}} summed across retries
              role_seconds  the summed role time, distinct from the cell's wall seconds
              warnings      missing or conflicting model attribution

Unknown values -- a missing cell database, a run that never ended, an unpriced call, a
role that never recorded its model -- are None, never zero. Reading never modifies a cell
database, and the record carries no report text, prompts, transcripts, patches,
credentials or model reasoning.

The reader is imported inside each acceptance test so the fixture builders below stay
runnable before agent-loop-perf-t02 lands.
"""

import datetime as dt
import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from factory.contracts import Task
from factory.db import open_db

DAY = dt.datetime(2026, 12, 15, 9, 0, 0, tzinfo=dt.timezone.utc)
ROLE_RUN_FIELDS = ("step", "role", "model", "attempt", "outcome", "seconds", "calls",
                   "tokens_in", "tokens_out", "cost_usd")
STEP_TOTAL_FIELDS = ("seconds", "calls", "cost_usd", "times")

# Only lives inside a planted database; the evidence record must never carry it.
_SECRET_REPORT = ("builder report: prompt text 'SECRET-PROMPT-WORDS', key sk-SECRET-credential, "
                  "reasoning 'SECRET-REASONING', patch +++ b/SECRET-PATCH")

STRICT_STEPS = (
    {"name": "test", "kind": "test", "model": "fake:tester", "max_steps": 40,
     "prompt_sha": "a" * 64, "loop": ["map", "trim", "nudge"], "prove": False, "candidates": 1},
    {"name": "build", "kind": "build", "model": "fake:builder", "max_steps": 30,
     "prompt_sha": "b" * 64, "loop": ["map", "trim", "nudge", "resume"], "prove": False, "candidates": 1},
    {"name": "review", "kind": "review", "model": "fake:reviewer", "max_steps": 20,
     "prompt_sha": "c" * 64, "loop": ["trim"], "prove": True, "candidates": 1},
    {"name": "verify", "kind": "verify", "model": "fake:verifier", "max_steps": 20,
     "prompt_sha": "d" * 64, "loop": [], "prove": False, "candidates": 1},
)
DEFAULT_STEPS = (
    {"name": "plan", "kind": "plan", "model": "fake:planner", "max_steps": 15,
     "prompt_sha": "e" * 64, "loop": [], "prove": False, "candidates": 1},
    {"name": "build", "kind": "build", "model": "fake:default-builder", "max_steps": 30,
     "prompt_sha": "f" * 64, "loop": ["map", "trim"], "prove": False, "candidates": 1},
    {"name": "review", "kind": "review", "model": "fake:reviewer", "max_steps": 20,
     "prompt_sha": "g" * 64, "loop": ["trim"], "prove": True, "candidates": 1},
    {"name": "verify", "kind": "verify", "model": "fake:verifier", "max_steps": 20,
     "prompt_sha": "h" * 64, "loop": [], "prove": False, "candidates": 1},
)


# --------------------------------------------------------------- fixture builders


def _at(seconds: float) -> str:
    """A run-row timestamp in factory.db's format (isoformat, seconds)."""
    return (DAY + dt.timedelta(seconds=seconds)).isoformat(timespec="seconds")


def _task(task_id: str) -> Task:
    return Task(id=task_id, goal=f"Goal of {task_id}", spec_refs=(), depends_on=(), non_goals=(),
                acceptance=("The worked example passes",), verification=("uv run --offline pytest -q",),
                risk="low", plan="docs/plans/agent-loop-perf.md")


def _run(step: str, role: str, attempt: int, model: str | None, start: float, end: float | None, *,
         flow: str = "strict", calls: int = 0, tokens: tuple[int, int] = (0, 0),
         cost: float | None = None, outcome: str | None = None, report: str = "",
         sha: str | None = None, transcript: str | None = None) -> dict:
    """One planted runs row; `end` None means the run was interrupted before it ended."""
    return {"step": step, "role": role, "attempt": attempt, "model": model, "start": start,
            "end": end, "flow": flow, "calls": calls, "tokens": tokens, "cost": cost,
            "outcome": outcome, "report": report, "sha": sha, "transcript": transcript}


def _write_cell_db(directory: Path, task: Task, rows: list[dict], *, attempts: int = 1,
                   cost: float = 0.0, status: str = "merged", candidate: str = "c" * 40,
                   base: str = "b" * 40, seal: bool = False, lock: bool = False) -> Path:
    """A closed cell database with `rows` under `task.id`, the way run_cell leaves one behind.

    `seal` leaves the database on a rollback journal: a reader that opens it for writing
    flips the file header to WAL and so leaves the bytes changed, while a read-only reader
    leaves it untouched. `lock` additionally drops the file's write permission.
    """
    directory.mkdir(parents=True, exist_ok=True)
    db = open_db(directory)
    db.upsert_task(task)
    db.update(task.id, status=status, attempts=attempts, candidate_sha=candidate,
              base_sha=base, cost_usd=cost)
    for row in rows:
        run_id = db.start_run(task.id, row["role"], row["attempt"], model=row["model"],
                              flow=row["flow"], step=row["step"])
        if row["calls"] or row["cost"] is not None:
            db.progress(task.id, run_id, f"{row['step']} progress", row["calls"],
                        row["tokens"][0], row["tokens"][1], row["cost"])
        if row["outcome"] is not None:
            db.finish_run(run_id, row["outcome"], row["report"], sha=row["sha"])
        db.conn.execute("UPDATE runs SET started_at=?, ended_at=?, transcript=? WHERE id=?",
                        (_at(row["start"]), None if row["end"] is None else _at(row["end"]),
                         row["transcript"], run_id))
    db.conn.commit()
    db.close()
    if seal:
        db_path = directory / "factory.db"
        conn = sqlite3.connect(db_path)
        mode = conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
        conn.close()
        assert mode == "delete", mode
        if lock:
            db_path.chmod(0o444)
    return directory


def _write_results(run_dir: Path, results: dict) -> Path:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "results.json").write_text(json.dumps(results))
    return run_dir


def _cell_record(variant: str, case: str, repeat: int, outcome: str, *, attempts: int,
                 cost: float, seconds: float, dir_: str | None, **extra) -> dict:
    record = {"variant": variant, "case": case, "repeat": repeat, "outcome": outcome,
              "attempts": attempts, "cost_usd": cost, "seconds": seconds, "model_calls": 0,
              "tokens_in": 0, "tokens_out": 0, "review_changes": 0, "step_limit_stops": 0,
              "failed_gates": [], "dir": dir_, "transcripts": None if dir_ is None else f"{dir_}/transcripts"}
    record.update(extra)
    return record


def _evidence_run(home: Path, run_id: str) -> Path:
    """A complete two-arm bench run; the strict cell needed both tester passes.

    Strict wall seconds 900.0 cover 765.0 s of summed role time (120 + 60 tester passes,
    300 build, 30 gates, 45 review, 210 verifier report); the default arm covers 340.0 s.
    """
    run_dir = home / "bench" / run_id
    _write_cell_db(
        run_dir / "cells/strict/loop-pytest/r1", _task("loop-pytest-t01"), [
            _run("test", "test", 1, "fake:tester", 0, 120, calls=6, tokens=(500, 200), cost=0.30,
                 outcome="committed", report="Locked the acceptance test."),
            _run("test", "test", 2, "fake:tester", 120, 180, calls=3, tokens=(200, 80), cost=0.15,
                 outcome="committed", report="Retry pass locked the same test."),
            _run("build", "build", 1, "fake:builder", 180, 480, calls=9, tokens=(900, 300), cost=0.25,
                 outcome="committed", report="Implemented the loop step.", sha="c1" * 20),
            _run("gates", "verify", 1, None, 480, 510, outcome="pass", report="unit_tests: pass"),
            _run("review", "review", 1, "fake:reviewer", 510, 555, calls=2, tokens=(300, 120), cost=0.05,
                 outcome="APPROVE", report="APPROVE"),
            _run("verify", "verify", 1, "fake:verifier", 555, 765, calls=2, tokens=(250, 150), cost=0.05,
                 outcome="report", report="Report written.", sha="c1" * 20),
        ], attempts=1, cost=0.8, status="merged", candidate="c1" * 20, base="b1" * 20)
    _write_cell_db(
        run_dir / "cells/default/loop-pytest/r1", _task("loop-pytest-t01"), [
            _run("plan", "plan", 1, "fake:planner", 0, 30, flow="default", calls=2, tokens=(250, 90),
                 cost=0.04, outcome="plan written", sha="p1" * 20),
            _run("build", "build", 1, "fake:default-builder", 30, 270, flow="default", calls=8,
                 tokens=(850, 280), cost=0.21, outcome="committed", sha="c2" * 20,
                 report="Implemented the planned change."),
            _run("gates", "verify", 1, None, 270, 280, flow="default", outcome="pass"),
            _run("review", "review", 1, "fake:reviewer", 280, 300, flow="default", calls=1,
                 tokens=(150, 60), cost=0.03, outcome="APPROVE"),
            _run("verify", "verify", 1, "fake:verifier", 300, 340, flow="default", calls=2,
                 tokens=(200, 110), cost=0.05, outcome="report", sha="c2" * 20),
        ], attempts=1, cost=0.33, status="merged", candidate="c2" * 20, base="b2" * 20)
    return _write_results(run_dir, {
        "run": {"id": run_id, "started_at": _at(0), "ended_at": _at(1800), "factory": "0.1.0",
                "sandbox": True, "max_cost": 5.0, "max_attempts": 3, "repeat": 1,
                "split": 1, "baseline": None},
        "variants": {
            "strict": {"flow": "strict", "model": None, "steps": list(STRICT_STEPS),
                       "fingerprint": "strict-fp"},
            "default": {"flow": "default", "model": None, "steps": list(DEFAULT_STEPS),
                        "fingerprint": "default-fp"},
        },
        "cases": {"loop-pytest": {"kind": "pytest", "base": "origin/main", "fixture_sha": "1" * 64}},
        "cells": [
            _cell_record("strict", "loop-pytest", 1, "solved", attempts=1, cost=0.8, seconds=900.0,
                         dir_="cells/strict/loop-pytest/r1", model_calls=22, tokens_in=2150,
                         tokens_out=850, tampered=False, failure=None),
            _cell_record("default", "loop-pytest", 1, "solved", attempts=1, cost=0.33, seconds=420.0,
                         dir_="cells/default/loop-pytest/r1", model_calls=13, tokens_in=1450,
                         tokens_out=540, tampered=False, failure=None),
        ],
    })


def _baseline_run(home: Path, run_id: str) -> Path:
    """A solved strict cell from an earlier run, reused by a later run as repeat 2."""
    run_dir = home / "bench" / run_id
    _write_cell_db(
        run_dir / "cells/strict/loop-pytest/r2", _task("loop-pytest-t01"), [
            _run("test", "test", 1, "fake:tester", 0, 100, calls=3, tokens=(250, 80), cost=0.20,
                 outcome="committed", report="Locked the acceptance test."),
            _run("build", "build", 1, "fake:builder", 100, 250, calls=5, tokens=(600, 200), cost=0.20,
                 outcome="committed", report="Implemented the loop step.", sha="c0" * 20),
        ], attempts=1, cost=0.4, status="merged", candidate="c0" * 20, base="b0" * 20, seal=True)
    return _write_results(run_dir, {
        "run": {"id": run_id, "started_at": _at(0), "ended_at": _at(600), "factory": "0.1.0",
                "sandbox": True, "max_cost": 5.0, "max_attempts": 3, "repeat": 2,
                "split": 1, "baseline": None},
        "variants": {"strict": {"flow": "strict", "model": None, "steps": list(STRICT_STEPS),
                                "fingerprint": "strict-fp"}},
        "cases": {"loop-pytest": {"kind": "pytest", "base": "origin/main", "fixture_sha": "1" * 64}},
        "cells": [_cell_record("strict", "loop-pytest", 2, "solved", attempts=1, cost=0.4,
                               seconds=300.0, dir_="cells/strict/loop-pytest/r2", model_calls=8,
                               tokens_in=850, tokens_out=280, tampered=False, failure=None)],
    })


def _unknowns_run(home: Path, run_id: str) -> Path:
    """An interrupted run reusing a baseline cell: unknowns, attribution gaps and secrets.

    Cells: an interrupted cell (one run never ended, one call unpriced, one model in
    conflict with the manifest, one model never recorded), a cell whose database never
    materialized, a skipped cell with no directory, and a reused baseline cell.
    """
    baseline_id = "20261215-000000"
    _baseline_run(home, baseline_id)
    run_dir = home / "bench" / run_id
    cell = _write_cell_db(
        run_dir / "cells/strict/loop-pytest/r1", _task("loop-pytest-t01"), [
            _run("test", "test", 1, "fake:tester", 0, 60, calls=2, tokens=(200, 60), cost=0.10,
                 outcome="committed", report="Locked the failing acceptance test.",
                 transcript="transcripts/loop-pytest-t01/00001-test-1.jsonl"),
            _run("build", "build", 1, "fake:other", 60, 360, calls=8, tokens=(800, 250),
                 outcome="committed", report=_SECRET_REPORT, sha="c3" * 20),
            _run("gates", "verify", 1, None, 360, 390, outcome="pass", report="unit_tests: pass"),
            _run("verify", "verify", 1, None, 390, None, calls=4, tokens=(300, 100), cost=0.04),
        ], attempts=1, cost=0.14, status="verifying", candidate="c3" * 20, base="b3" * 20,
        seal=True, lock=True)
    (cell / "transcripts/loop-pytest-t01").mkdir(parents=True)
    (cell / "transcripts/loop-pytest-t01/00001-test-1.jsonl").write_text(
        '{"event": "model", "text": "SECRET-TRANSCRIPT-EVENT"}\n')
    (cell / "repo").mkdir()
    (cell / "repo/secret.patch").write_text("+++ SECRET-PATCH\n")
    (run_dir / "cells/strict/loop-spec/r1").mkdir(parents=True)  # crashed before the database
    return _write_results(run_dir, {
        "run": {"id": run_id, "started_at": _at(0), "ended_at": _at(3540), "factory": "0.1.0",
                "sandbox": True, "max_cost": 5.0, "max_attempts": 3, "repeat": 2,
                "split": 1, "baseline": baseline_id},
        "variants": {"strict": {"flow": "strict", "model": None, "steps": list(STRICT_STEPS),
                                "fingerprint": "strict-fp"}},
        "cases": {
            "loop-pytest": {"kind": "pytest", "base": "origin/main", "fixture_sha": "1" * 64},
            "loop-spec": {"kind": "spec", "base": "origin/main", "fixture_sha": "2" * 64},
            "loop-prbody": {"kind": "prbody", "base": "origin/main", "fixture_sha": "3" * 64},
        },
        "cells": [
            _cell_record("strict", "loop-pytest", 1, "error", attempts=1, cost=0.14, seconds=400.0,
                         dir_="cells/strict/loop-pytest/r1", model_calls=14, tokens_in=1300,
                         tokens_out=410, tampered=False, failure="KeyboardInterrupt"),
            _cell_record("strict", "loop-spec", 1, "error", attempts=0, cost=0.0, seconds=12.5,
                         dir_="cells/strict/loop-spec/r1", tampered=False,
                         failure="KeyboardInterrupt"),
            _cell_record("strict", "loop-prbody", 1, "skipped", attempts=0, cost=0.0, seconds=0.0,
                         dir_=None, tampered=False, failure="max_cost"),
            _cell_record("strict", "loop-pytest", 2, "solved", attempts=1, cost=0.4, seconds=300.0,
                         dir_="cells/strict/loop-pytest/r2", model_calls=8, tokens_in=850,
                         tokens_out=280, tampered=False, failure=None, reused_from=baseline_id),
        ],
    })


def _legacy_run(home: Path, run_id: str) -> Path:
    """An older bench run that a kill interrupted: pre-split fields, no fingerprints,
    ended_at never recorded, and only the first of two planned repeats."""
    run_dir = home / "bench" / run_id
    _write_cell_db(
        run_dir / "cells/default/adder/r1", _task("adder-t01"), [
            _run("plan", "plan", 1, "fake:planner", 0, 30, flow="default", calls=2, tokens=(200, 70),
                 cost=0.02, outcome="plan written", sha="p0" * 20),
            _run("build", "build", 1, "fake:default-builder", 30, 120, flow="default", calls=4,
                 tokens=(300, 90), cost=0.16, outcome="committed", report="First pass.", sha="c9" * 20),
            _run("review", "review", 1, "fake:reviewer", 120, 150, flow="default", calls=1,
                 tokens=(120, 40), cost=0.02, outcome="CHANGES?"),
            _run("build", "build", 2, "fake:default-builder", 150, 240, flow="default", calls=4,
                 tokens=(310, 92), cost=0.15, outcome="committed", report="Second pass.", sha="c8" * 20),
            _run("review", "review", 2, "fake:reviewer", 240, 270, flow="default", calls=1,
                 tokens=(130, 45), cost=0.02, outcome="APPROVE"),
            _run("verify", "verify", 1, "fake:verifier", 270, 300, flow="default", calls=2,
                 tokens=(180, 60), cost=0.13, outcome="failed",
                 report="verify report SECRET-LEGACY"),
        ], attempts=2, cost=0.5, status="failed", candidate="c8" * 20, base="b9" * 20, seal=True)
    return _write_results(run_dir, {
        "run": {"id": run_id, "started_at": _at(0), "ended_at": None, "factory": "0.1.0",
                "sandbox": False, "max_cost": 4.0, "max_attempts": 3, "repeat": 2},
        "variants": {"default": {"flow": "default", "model": None, "steps": list(DEFAULT_STEPS)}},
        "cases": {"adder": {"kind": "pytest", "base": "origin/main", "fixture_sha": "9" * 64}},
        "cells": [_cell_record("default", "adder", 1, "failed", attempts=2, cost=0.5, seconds=360.0,
                               dir_="cells/default/adder/r1", model_calls=14, tokens_in=1240,
                               tokens_out=397, review_changes=1, failed_gates=["unit_tests"])],
    })


# --------------------------------------------------------------- assertion helpers


def _cell(record: dict, variant: str, case: str, repeat: int) -> dict:
    hits = [c for c in record["cells"]
            if (c["variant"], c["case"], c["repeat"]) == (variant, case, repeat)]
    assert len(hits) == 1, f"expected one {variant}/{case}/r{repeat} cell, found {len(hits)}"
    return hits[0]


def _steps(record: dict, variant: str) -> dict:
    return {s["name"]: s for s in record["variants"][variant]["steps"]}


def _by_step(role_runs: list[dict], step: str) -> list[dict]:
    return sorted((r for r in role_runs if r["step"] == step), key=lambda r: r["attempt"])


def _assert_role_run(entry: dict, **expected) -> None:
    missing = [f for f in ROLE_RUN_FIELDS if f not in entry]
    assert not missing, f"role invocation is missing {missing}: {sorted(entry)}"
    for field, want in expected.items():
        got = entry[field]
        if want is None:
            assert got is None, f"{field}: {got!r} should be unknown (None)"
        elif isinstance(want, float):
            assert got == pytest.approx(want), f"{field}: {got!r} != {want!r}"
        else:
            assert got == want, f"{field}: {got!r} != {want!r}"


def _assert_step_total(total: dict, *, seconds: float | None, calls: int, cost_usd: float | None,
                       times: int) -> None:
    missing = [f for f in STEP_TOTAL_FIELDS if f not in total]
    assert not missing, f"step total is missing {missing}: {sorted(total)}"
    if seconds is None:
        assert total["seconds"] is None, f"seconds: {total['seconds']!r} should be unknown (None)"
    else:
        assert total["seconds"] == pytest.approx(seconds)
    assert total["calls"] == calls
    if cost_usd is None:
        assert total["cost_usd"] is None, f"cost_usd: {total['cost_usd']!r} should be unknown (None)"
    else:
        assert total["cost_usd"] == pytest.approx(cost_usd)
    assert total["times"] == times


# --------------------------------------------------------------- tests


def test_role_time_includes_every_tester_pass(home: Path) -> None:
    """Every role invocation of a cell is enumerated -- both tester passes included --
    and totals per step are summed across those retries."""
    from factory.bench import loop_evidence

    record = loop_evidence.read(_evidence_run(home, "20261215-010000"))

    assert record["run"]["id"] == "20261215-010000"
    assert record["run"]["repeat"] == 1
    assert record["run"]["max_attempts"] == 3
    assert record["run"]["sandbox"] is True
    assert record["run"]["factory"] == "0.1.0"
    assert record["cases"]["loop-pytest"]["fixture_sha"] == "1" * 64

    cell = _cell(record, "strict", "loop-pytest", 1)
    # outcome, end-to-end seconds, attempts and spend
    assert cell["outcome"] == "solved"
    assert cell["seconds"] == 900.0
    assert cell["attempts"] == 1
    assert cell["cost_usd"] == pytest.approx(0.8)

    # every role invocation, not just the latest pass of a step
    assert sorted((r["step"], r["attempt"]) for r in cell["role_runs"]) == [
        ("build", 1), ("gates", 1), ("review", 1), ("test", 1), ("test", 2), ("verify", 1)]
    for run in cell["role_runs"]:
        assert set(ROLE_RUN_FIELDS) <= set(run), sorted(run)

    passes = _by_step(cell["role_runs"], "test")
    assert [p["attempt"] for p in passes] == [1, 2]
    _assert_role_run(passes[0], step="test", role="test", model="fake:tester", attempt=1,
                     outcome="committed", seconds=120.0, calls=6, tokens_in=500,
                     tokens_out=200, cost_usd=0.30)
    _assert_role_run(passes[1], step="test", role="test", model="fake:tester", attempt=2,
                     outcome="committed", seconds=60.0, calls=3, tokens_in=200, tokens_out=80,
                     cost_usd=0.15)

    # totals by step across retries
    _assert_step_total(cell["step_totals"]["test"], seconds=180.0, calls=9, cost_usd=0.45, times=2)
    _assert_step_total(cell["step_totals"]["build"], seconds=300.0, calls=9, cost_usd=0.25, times=1)
    _assert_step_total(cell["step_totals"]["review"], seconds=45.0, calls=2, cost_usd=0.05, times=1)
    # spend joins with the priced calls; the gates pass made no priced calls
    priced = [r["cost_usd"] for r in cell["role_runs"] if r["cost_usd"] is not None]
    assert sum(priced) == pytest.approx(cell["cost_usd"])

    # the resolved per-step settings are joined from the run manifest, per arm
    strict_steps = _steps(record, "strict")
    assert record["variants"]["strict"]["flow"] == "strict"
    assert strict_steps["test"]["model"] == "fake:tester"
    assert strict_steps["build"]["model"] == "fake:builder"
    assert strict_steps["build"]["prompt_sha"] == "b" * 64
    assert strict_steps["build"]["max_steps"] == 30
    assert strict_steps["build"]["loop"] == ["map", "trim", "nudge", "resume"]
    assert strict_steps["review"]["prove"] is True
    default_steps = _steps(record, "default")
    assert default_steps["plan"]["model"] == "fake:planner"
    assert default_steps["build"]["model"] == "fake:default-builder"
    assert default_steps["build"]["model"] != strict_steps["build"]["model"]
    assert default_steps["build"]["prompt_sha"] == "f" * 64

    # the other arm's cell is enumerated too, with its own roles
    other = _cell(record, "default", "loop-pytest", 1)
    assert sorted(r["step"] for r in other["role_runs"]) == ["build", "gates", "plan", "review", "verify"]
    assert other["role_seconds"] == pytest.approx(340.0)

    # nothing is missing or conflicting in a coherent cell
    assert cell["warnings"] == []


def test_gate_is_distinct_from_verifier_report(home: Path) -> None:
    """Gate time and verifier-report time are two steps of the same role and stay
    distinct; the cell's wall time stays distinct from the summed role time."""
    from factory.bench import loop_evidence

    run_dir = _evidence_run(home, "20261215-010000")
    before = {p: hashlib.sha256(p.read_bytes()).hexdigest()
             for p in sorted(run_dir.glob("cells/*/*/r*/factory.db"))}
    record = loop_evidence.read(run_dir)
    cell = _cell(record, "strict", "loop-pytest", 1)

    # both invocations have role "verify": only the flow step tells gate from report
    gates, reports = _by_step(cell["role_runs"], "gates"), _by_step(cell["role_runs"], "verify")
    assert len(gates) == 1 and len(reports) == 1
    assert gates[0]["role"] == "verify" and reports[0]["role"] == "verify"
    assert gates[0]["seconds"] == 30.0
    assert reports[0]["seconds"] == 210.0
    _assert_step_total(cell["step_totals"]["gates"], seconds=30.0, calls=0, cost_usd=None, times=1)
    _assert_step_total(cell["step_totals"]["verify"], seconds=210.0, calls=2, cost_usd=0.05, times=1)

    # the wall seconds are the whole cell; the summed role time is its own number
    assert cell["seconds"] == 900.0
    assert cell["role_seconds"] == pytest.approx(765.0)
    assert cell["seconds"] != cell["role_seconds"]
    assert cell["role_seconds"] == pytest.approx(sum(r["seconds"] for r in cell["role_runs"]))
    assert sum(t["seconds"] for t in cell["step_totals"].values()) == pytest.approx(cell["role_seconds"])

    # reading the closed cell databases left them untouched
    assert before, "fixture should have planted two cell databases"
    for path, digest in before.items():
        assert hashlib.sha256(path.read_bytes()).hexdigest() == digest, path


def test_missing_evidence_is_unknown_and_read_only(home: Path) -> None:
    """Missing records, unknown elapsed time and unpriced calls are None (never zero),
    attribution gaps are exposed, older and interrupted runs stay readable, and reading
    never modifies a cell database or exports private content."""
    from factory.bench import loop_evidence

    run_dir = _unknowns_run(home, "20261215-020000")
    legacy_dir = _legacy_run(home, "20261214-230000")
    sealed = [run_dir / "cells/strict/loop-pytest/r1" / "factory.db",
              home / "bench/20261215-000000/cells/strict/loop-pytest/r2" / "factory.db",
              legacy_dir / "cells/default/adder/r1" / "factory.db"]
    digests = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in sealed}
    listing = sorted(p.name for p in (run_dir / "cells/strict/loop-pytest/r1").iterdir())

    record = loop_evidence.read(run_dir)
    legacy = loop_evidence.read(legacy_dir)

    # a run that never ended has unknown elapsed time and outcome, never zero
    interrupted = _cell(record, "strict", "loop-pytest", 1)
    assert interrupted["outcome"] == "error"
    assert interrupted["seconds"] == 400.0
    assert interrupted["attempts"] == 1
    assert interrupted["cost_usd"] == pytest.approx(0.14)
    verify = _by_step(interrupted["role_runs"], "verify")[0]
    _assert_role_run(verify, step="verify", role="verify", model=None, attempt=1, outcome=None,
                     seconds=None, calls=4, tokens_in=300, tokens_out=100, cost_usd=0.04)
    assert _by_step(interrupted["role_runs"], "test")[0]["seconds"] == 60.0
    _assert_step_total(interrupted["step_totals"]["test"], seconds=60.0, calls=2, cost_usd=0.10, times=1)
    _assert_step_total(interrupted["step_totals"]["verify"], seconds=None, calls=4, cost_usd=0.04,
                       times=1)
    assert interrupted["step_totals"]["verify"]["seconds"] is None
    # the summed role time is unknown while any part of it is unknown
    assert interrupted["role_seconds"] is None
    # an unpriced call is unknown, and the recorded spend still joins with the priced ones
    build = _by_step(interrupted["role_runs"], "build")[0]
    assert build["cost_usd"] is None
    assert sum(r["cost_usd"] for r in interrupted["role_runs"] if r["cost_usd"] is not None) == \
        pytest.approx(interrupted["cost_usd"])

    # conflicting and missing model attribution are exposed, not silently accepted
    warnings = interrupted["warnings"]
    assert any("build" in w and "fake:other" in w and "fake:builder" in w for w in warnings), warnings
    assert any("verify" in w and "fake:verifier" in w for w in warnings), warnings

    # a cell whose database never materialized and a skipped cell are unknown, not empty
    for case, outcome in (("loop-spec", "error"), ("loop-prbody", "skipped")):
        cell = _cell(record, "strict", case, 1)
        assert cell["outcome"] == outcome
        assert cell["role_runs"] is None
        assert cell["step_totals"] is None
        assert cell["role_seconds"] is None
        assert isinstance(cell["warnings"], list)

    # a reused cell's runs are read from the baseline run's database
    reused = _cell(record, "strict", "loop-pytest", 2)
    assert reused["reused_from"] == "20261215-000000"
    assert reused["outcome"] == "solved" and reused["cost_usd"] == pytest.approx(0.4)
    assert sorted(r["seconds"] for r in reused["role_runs"]) == [100.0, 150.0]

    # an older, interrupted run stays readable
    assert legacy["run"]["ended_at"] is None
    assert legacy["run"]["id"] == "20261214-230000"
    old = _cell(legacy, "default", "adder", 1)
    assert old["outcome"] == "failed" and old["attempts"] == 2
    assert old["seconds"] == 360.0 and old["cost_usd"] == pytest.approx(0.5)
    assert sorted((r["step"], r["attempt"]) for r in old["role_runs"]) == [
        ("build", 1), ("build", 2), ("plan", 1), ("review", 1), ("review", 2), ("verify", 1)]
    _assert_step_total(old["step_totals"]["build"], seconds=180.0, calls=8, cost_usd=0.31, times=2)
    assert old["role_seconds"] == pytest.approx(300.0)
    assert _steps(legacy, "default")["build"]["model"] == "fake:default-builder"

    # the export is plain JSON data and carries no prompts, transcripts, patches,
    # credentials or model reasoning
    blob = json.dumps(record) + json.dumps(legacy)
    assert "SECRET" not in blob
    assert "00001-test-1.jsonl" not in blob
    assert json.loads(json.dumps(record)) == record

    # reading left every sealed cell database untouched
    for path, digest in digests.items():
        assert hashlib.sha256(path.read_bytes()).hexdigest() == digest, path
    assert sorted(p.name for p in (run_dir / "cells/strict/loop-pytest/r1").iterdir()) == listing


def test_fixture_check_cell_rows_durations_and_unknowns(home: Path) -> None:
    """The planted cell databases hold exactly the runs the tests above assert about.

    Runs without the reader (it is not imported here): this checks the fixtures, not
    agent-loop-perf-t02's feature.
    """
    run_dir = _evidence_run(home, "20261215-010000")
    db = open_db(run_dir / "cells/strict/loop-pytest/r1", readonly=True)
    rows = db.runs("loop-pytest-t01")
    assert [(r["step"], r["attempt"]) for r in rows] == [
        ("test", 1), ("test", 2), ("build", 1), ("gates", 1), ("review", 1), ("verify", 1)]
    spans = [dt.datetime.fromisoformat(r["ended_at"]) - dt.datetime.fromisoformat(r["started_at"])
             for r in rows]
    assert [s.total_seconds() for s in spans] == [120.0, 60.0, 300.0, 30.0, 45.0, 210.0]
    assert (db.task("loop-pytest-t01")["attempts"], db.task("loop-pytest-t01")["cost_usd"]) == \
        (1, pytest.approx(0.8))
    db.close()

    # the manifest declares the model each recorded run used (gates have none)
    results = json.loads((run_dir / "results.json").read_text())
    declared = {s["name"]: s["model"] for s in results["variants"]["strict"]["steps"]}
    assert declared == {"test": "fake:tester", "build": "fake:builder",
                       "review": "fake:reviewer", "verify": "fake:verifier"}
    assert all(r["model"] == declared[r["step"]] for r in rows if r["step"] != "gates")
    assert [r["model"] for r in rows if r["step"] == "gates"] == [None]

    unknowns = _unknowns_run(home, "20261215-020000")
    sealed = unknowns / "cells/strict/loop-pytest/r1"
    assert ((sealed / "factory.db").stat().st_mode & 0o444) == 0o444  # sealed against writers
    db = open_db(sealed, readonly=True)  # a read-only reader can still open it
    assert db.conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    rows = db.runs("loop-pytest-t01")
    assert [(r["step"], r["attempt"]) for r in rows] == [
        ("test", 1), ("build", 1), ("gates", 1), ("verify", 1)]
    assert rows[0]["transcript"] == "transcripts/loop-pytest-t01/00001-test-1.jsonl"
    assert rows[1]["model"] == "fake:other" and rows[1]["cost_usd"] is None  # conflicting, unpriced
    assert rows[3]["ended_at"] is None and rows[3]["model"] is None and rows[3]["outcome"] is None
    assert "SECRET" in rows[1]["report"]  # the secret only lives inside the database
    db.close()
    assert not (unknowns / "cells/strict/loop-spec/r1/factory.db").exists()
    assert json.loads((unknowns / "results.json").read_text())["cells"][2]["dir"] is None
    assert json.loads((unknowns / "results.json").read_text())["run"]["baseline"] == "20261215-000000"

    # the reused cell's runs live in the baseline run's directory
    db = open_db(home / "bench/20261215-000000/cells/strict/loop-pytest/r2", readonly=True)
    assert [r["step"] for r in db.runs("loop-pytest-t01")] == ["test", "build"]
    db.close()

    legacy = _legacy_run(home, "20261214-230000")
    results = json.loads((legacy / "results.json").read_text())
    assert results["run"]["ended_at"] is None and "split" not in results["run"]
    assert all("fingerprint" not in v for v in results["variants"].values())
    db = open_db(legacy / "cells/default/adder/r1", readonly=True)
    rows = db.runs("adder-t01")
    assert [(r["step"], r["attempt"]) for r in rows] == [
        ("plan", 1), ("build", 1), ("review", 1), ("build", 2), ("review", 2), ("verify", 1)]
    spans = [(dt.datetime.fromisoformat(r["ended_at"]) - dt.datetime.fromisoformat(r["started_at"]))
             .total_seconds() for r in rows]
    assert spans == [30.0, 90.0, 30.0, 90.0, 30.0, 30.0]
    assert sum(spans) == 300.0 and db.task("adder-t01")["attempts"] == 2
    db.close()
