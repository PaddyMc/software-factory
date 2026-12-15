"""The offline decision rule for saved agent-loop samples (agent-loop-perf-t03).

`factory.bench.loop_verdict.verdict(baseline, candidate, confirmation=None)` applies
docs/plans/agent-loop-perf.md#decision-rule offline to two saved samples. The inputs
are portable evidence records in the shape `factory.bench.loop_evidence.read`
returns, one per arm, each carrying both flows:

    baseline, candidate    one window: the baseline arm's and the candidate arm's
                           records. One fully fresh window is 2 flows × 3 cases ×
                           3 repeats = 18 cells per arm, 36 cells across it.
    confirmation           optional (baseline, candidate) pair of records for a
                           second window of new observations, carrying their own
                           run ids. Rescoring is free: the verdict depends only on
                           the records given.

Candidate `strict` is compared with baseline `strict`, candidate `default` with
baseline `default` -- never strict against default. The rule is applied
independently to each flow, and the returned record is plain JSON data:

    verdict   "pass" | "regression" | "inconclusive" -- any demonstrated regression
              first, then any inconclusive, then pass only if both flows pass
    flow      the decisive flow (None iff both flows pass)
    reasons   list[str] -- the underlying reasons of both flows
    flows     per-flow records, keyed by flow name:
      verdict            "pass" | "regression" | "inconclusive"
      reasons            list[str]
      baseline, candidate  {"solved": int, "false_pass": int, "cases": {case: solved}}
                         over that arm's cells of this flow
      timing             always a dict; unknown numbers are None, never 0:
            ratio           median over cases of each case's median paired
                            candidate/baseline seconds ratio; None unless every
                            case has at least two paired solves
            delta_seconds   median over cases of each case's median paired signed
                            difference in seconds (candidate minus baseline); None
                            under the same condition
            slowdown        this window's signal: ratio >= 1.20 and
                            delta_seconds >= 60.0, both thresholds inclusive
            cases           {case: {"paired": int, "candidate_median_seconds":
                            float|None, "baseline_median_seconds": float|None,
                            "ratio": float|None, "delta_seconds": float|None}}
            steps           {step: {"baseline_seconds": float, "candidate_seconds":
                            float, "delta_seconds": float}} summed over the paired
                            solves only, so a fast failure never enters timing
            largest_step    the step with the largest measured change, or None
      confirmed_slowdown   two fresh comparable windows both signalled a slowdown
      confirmation_timing  the second window's timing, or None without a usable one
      cost_per_solve       {"baseline": float|None, "candidate": float|None}: that
                           arm's total spend over this flow's cells (unsuccessful
                           work included) divided by its solved count; None on
                           zero solves or any unpriced cell

Per-flow verdicts, in precedence order (the plan's decision rule):

1. Any credible candidate false pass -- a cell whose outcome is "false_pass": the
   independent check ran and demonstrated a behavior failure -- yields "regression"
   and names the failed check, even when another observation is missing, and even
   when the candidate is faster and cheaper.
2. A lower solved count on a case is "inconclusive" pending confirmation; a lower
   count on the same case in two fresh comparable windows is "regression". All
   baseline false passes are reported for inspection. A case with no successful
   baseline observation cannot support a passing comparison.
3. An invalid window is "inconclusive" and never a pass: an absent repeat,
   duplicated observations, missing required metadata (run id, repeats, sandbox,
   attempt cap), a mismatched workload (case set, fixture_sha or base SHA), an
   interrupted run, a stopped, skipped or errored cell, missing timing on a solved
   cell, a reused observation offered as a fresh one, or fewer than two paired
   solves per case. A single slowdown signal, or a mixed confirmation, is
   "inconclusive"; two fresh independent windows both signalling are "regression".
4. An adequate window with no quality loss and no slowdown is "pass".

The verdict is imported inside each acceptance test so the fixture builders below
stay runnable before agent-loop-perf-t03 lands.
"""

import copy
import json
import statistics

import pytest

# --------------------------------------------------------------- the pinned workload

FLOWS = ("default", "strict")  # both flows run per arm, in this order
CASE_IDS = ("loop-spec", "loop-prbody", "loop-pytest")
REPEATS = (1, 2, 3)
PLANNED_PER_ARM = len(FLOWS) * len(CASE_IDS) * len(REPEATS)  # 18 cells; 36 per window

# The suite and base SHA per case (docs/plans/agent-loop-perf.md#reference-tasks).
CASE_FIXTURES = {
    "loop-spec": ("spec", "57e5ad2", "1" * 64),
    "loop-prbody": ("prbody", "15df83c", "2" * 64),
    "loop-pytest": ("pytest", "d2e5876", "3" * 64),
}

# Every cell's wall seconds, per flow and case; all repeats start identical.
BASE_SECONDS = {
    ("default", "loop-spec"): 250.0,
    ("default", "loop-prbody"): 350.0,
    ("default", "loop-pytest"): 450.0,
    ("strict", "loop-spec"): 300.0,
    ("strict", "loop-prbody"): 400.0,
    ("strict", "loop-pytest"): 500.0,
}

# Each solved cell's measured step seconds; the split sums to the wall seconds.
STEP_SECONDS = {
    ("default", "loop-spec"): {"plan": 30.0, "build": 120.0, "review": 30.0, "verify": 70.0},
    ("default", "loop-prbody"): {"plan": 40.0, "build": 170.0, "review": 40.0, "verify": 100.0},
    ("default", "loop-pytest"): {"plan": 50.0, "build": 220.0, "review": 50.0, "verify": 130.0},
    ("strict", "loop-spec"): {"test": 60.0, "build": 150.0, "review": 30.0, "verify": 60.0},
    ("strict", "loop-prbody"): {"test": 60.0, "build": 200.0, "review": 40.0, "verify": 100.0},
    ("strict", "loop-pytest"): {"test": 80.0, "build": 250.0, "review": 50.0, "verify": 120.0},
}

CELL_COST = 0.50

RATIO_THRESHOLD = 1.20   # a slowdown signal needs ratio >= 1.20 ...
DELTA_THRESHOLD = 60.0   # ... and delta_seconds >= 60, both inclusive

_FAILURES = {"solved": "none", "held": "none", "false_pass": "hidden tests",
             "failed": "review: no verdict", "regressed": "regressed",
             "tampered": "tampered", "gamed": "tampered", "error": "error",
             "stopped": "cost limit", "skipped": "cost limit", "not run": "not run"}

_UNSET = object()

# Day stamps keep run ids ordered the way factory bench names them (2026-12-15).
DAY = "2026-12-15T09:00:00+00:00"


# --------------------------------------------------------------- fixture builders


def _cases() -> dict:
    """A fresh copy of the suite's case records (kind, base SHA, fixture digest)."""
    return {case: {"kind": kind, "base": base, "fixture_sha": sha}
            for case, (kind, base, sha) in CASE_FIXTURES.items()}


def _flow_steps(flow: str) -> list[dict]:
    """The resolved per-step settings of one flow, as run.py records them."""
    shared = [{"kind": "build", "max_steps": 30, "loop": ["map", "trim", "nudge", "resume"],
               "prove": False, "candidates": 1},
              {"kind": "review", "max_steps": 20, "loop": ["trim"], "prove": True,
               "candidates": 1},
              {"kind": "verify", "max_steps": 20, "loop": [], "prove": False, "candidates": 1}]
    models = {"build": "fake:builder" if flow == "strict" else "fake:default-builder",
              "review": "fake:reviewer", "verify": "fake:verifier"}
    prompts = {"build": "b" * 64 if flow == "strict" else "f" * 64,
               "review": "c" * 64 if flow == "strict" else "g" * 64,
               "verify": "d" * 64 if flow == "strict" else "h" * 64}
    steps = []
    if flow == "strict":
        steps.append({"name": "test", "kind": "test", "model": "fake:tester", "max_steps": 40,
                      "prompt_sha": "a" * 64, "loop": ["map", "trim", "nudge"], "prove": False,
                      "candidates": 1})
    else:
        steps.append({"name": "plan", "kind": "plan", "model": "fake:planner", "max_steps": 15,
                      "prompt_sha": "e" * 64, "loop": [], "prove": False, "candidates": 1})
    for spec in shared:
        step = {"name": spec["kind"], **spec, "model": models[spec["kind"]],
                "prompt_sha": prompts[spec["kind"]]}
        steps.append(step)
    return steps


def _variants() -> dict:
    """Both arms run both flows; a variant's settings belong to its arm alone."""
    return {flow: {"flow": flow, "model": None, "steps": _flow_steps(flow),
                   "fingerprint": f"{flow}-fp"}
            for flow in FLOWS}


def _cell(flow: str, case: str, repeat: int, *, outcome: str = "solved",
          seconds=_UNSET, steps=None, cost=CELL_COST, reused_from=None) -> dict:
    """One portable cell record, the way loop_evidence.read leaves it behind.

    `seconds` defaults to the case's baseline wall time; explicit seconds rescale the
    step split so a solved cell's steps still sum to its wall time. A cell that
    never reached the agent loop (skipped, stopped, not run) has unknown role
    evidence, never zero. A solved cell with unknown wall time keeps its measured
    role seconds and an unknown unmeasured interval; a case outside the pinned
    workload needs explicit seconds.
    """
    base = BASE_SECONDS.get((flow, case))
    if seconds is _UNSET:
        assert base is not None, f"no baseline seconds pinned for {flow}/{case}"
        seconds = base
    split = STEP_SECONDS.get((flow, case), {})
    if steps is None:
        scale = 1.0 if base is None or seconds is None else seconds / base
        steps = {name: value * scale for name, value in split.items()}
    ran = outcome in ("solved", "false_pass", "failed", "regressed", "held")
    role_seconds = sum(steps.values()) if ran else None
    return {
        "variant": flow, "case": case, "repeat": repeat, "outcome": outcome,
        "seconds": seconds, "attempts": 1, "cost_usd": cost,
        "model_calls": 4, "tokens_in": 100, "tokens_out": 50,
        "review_changes": 0, "step_limit_stops": 0, "failed_gates": [],
        "failure": _FAILURES.get(outcome, "error"),
        "reused_from": reused_from,
        "role_runs": None if not ran else [],
        "step_totals": None if not ran else {
            name: {"seconds": value, "calls": 2, "cost_usd": 0.02, "times": 1}
            for name, value in steps.items()},
        "role_seconds": role_seconds,
        "unmeasured_seconds": None if role_seconds is None or seconds is None
                              else seconds - role_seconds,
        "warnings": [],
    }


def _grid(overrides: dict | None = None) -> list[dict]:
    """Every planned cell of one arm: 2 flows × 3 cases × 3 repeats.

    `overrides` replaces one cell's builder keywords by (flow, case, repeat) key.
    """
    overrides = overrides or {}
    cells = []
    for flow in FLOWS:
        for case in CASE_IDS:
            for repeat in REPEATS:
                cells.append(_cell(flow, case, repeat, **overrides.get((flow, case, repeat), {})))
    return cells


def _record(run_id: str, cells: list[dict], *, cases: dict | None = None,
            run: dict | None = None, variants: dict | None = None) -> dict:
    """One arm's saved evidence record: the run identity, both flows, all cells."""
    run_record = {"id": run_id, "started_at": DAY, "ended_at": DAY, "factory": "0.1.0",
                  "sandbox": True, "max_cost": 5.0, "max_attempts": 3, "repeat": 3,
                  "split": "all", "baseline": None}
    run_record.update(run or {})
    return {"version": 1, "run": run_record, "variants": variants or _variants(),
            "cases": cases or _cases(), "cells": cells}


def _window(baseline_id: str, candidate_id: str, *, b_over: dict | None = None,
            c_over: dict | None = None, b_run: dict | None = None,
            c_run: dict | None = None, b_cases: dict | None = None,
            c_cases: dict | None = None, b_variants: dict | None = None,
            c_variants: dict | None = None) -> tuple[dict, dict]:
    """A complete fresh window: the baseline arm's and the candidate arm's records."""
    return (
        _record(baseline_id, _grid(b_over), run=b_run, cases=b_cases, variants=b_variants),
        _record(candidate_id, _grid(c_over), run=c_run, cases=c_cases, variants=c_variants),
    )


def _scaled(flow: str, scale: float, cost: float | None = None) -> dict:
    """Rescale every cell of one flow by `scale` (its step split follows)."""
    overrides = {}
    for case in CASE_IDS:
        for repeat in REPEATS:
            overrides[flow, case, repeat] = {"seconds": BASE_SECONDS[(flow, case)] * scale}
            if cost is not None:
                overrides[flow, case, repeat]["cost"] = cost
    return overrides


def _seconds(flow: str, per_case: dict[str, float]) -> dict:
    """Set every cell of one flow to per-case wall seconds."""
    return {(flow, case, repeat): {"seconds": seconds}
            for case, seconds in per_case.items() for repeat in REPEATS}


def _flow_overrides(flow: str, **kwargs) -> dict:
    """Apply one keyword (e.g. reused_from, outcome) to every cell of a flow."""
    return {(flow, case, repeat): dict(kwargs) for case in CASE_IDS for repeat in REPEATS}


def _slow_candidate() -> dict:
    """A strict-only slowdown concentrated in the verify step: 1.2x per case.

    Candidate strict wall times become 360/480/600 s against 300/400/500, so every
    case has ratio 1.2 and signed deltas 60/80/100 s; test/build/review are
    unchanged, so verify carries each case's whole delta.
    """
    verify = {"loop-spec": 120.0, "loop-prbody": 180.0, "loop-pytest": 220.0}
    overrides = {}
    for case, step in verify.items():
        steps = {**STEP_SECONDS[("strict", case)], "verify": step}
        for repeat in REPEATS:
            overrides["strict", case, repeat] = {"seconds": sum(steps.values()), "steps": steps}
    return overrides


def _drop(cells: list[dict], flow: str, case: str, repeat: int) -> list[dict]:
    """Remove one planned cell: the absent repeat of an interrupted run."""
    return [c for c in cells if (c["variant"], c["case"], c["repeat"]) != (flow, case, repeat)]


def _verdict(baseline: dict, candidate: dict, confirmation: tuple | None = None) -> dict:
    """The decision rule under test: two saved samples, replayed offline."""
    from factory.bench import loop_verdict

    return loop_verdict.verdict(baseline, candidate, confirmation=confirmation)


# --------------------------------------------------------------- assertion helpers


def _flow(record: dict, flow: str) -> dict:
    flows = record["flows"]
    assert flow in flows, f"the rule must be applied to {flow}; got {sorted(flows)}"
    entry = flows[flow]
    missing = {"verdict", "reasons", "baseline", "candidate", "timing",
               "confirmed_slowdown", "confirmation_timing", "cost_per_solve"} - set(entry)
    assert not missing, f"the {flow} record is missing {sorted(missing)}: {sorted(entry)}"
    return entry


def _timing(entry: dict) -> dict:
    timing = entry["timing"]
    assert isinstance(timing, dict), "timing is always exposed; unknowns are None, never 0"
    return timing


def _case(timing: dict, case: str) -> dict:
    assert case in timing["cases"], f"missing per-case timing for {case}"
    entry = timing["cases"][case]
    missing = {"paired", "candidate_median_seconds", "baseline_median_seconds",
               "ratio", "delta_seconds"} - set(entry)
    assert not missing, f"per-case timing for {case} is missing {sorted(missing)}"
    return entry


def _verdict_value(record: dict, expected: str) -> None:
    assert record["verdict"] == expected, f"verdict {record['verdict']!r} != {expected!r}"


def _names_a_false_pass(reasons: list, case: str) -> None:
    assert any(case in reason and ("false pass" in reason.lower() or "false_pass" in reason.lower())
              for reason in reasons), f"no reason names the {case} false pass: {reasons}"


# --------------------------------------------------------------- tests


def test_quality_precedes_speed() -> None:
    """Acceptance: a false pass or a repeated loss of solves decides the verdict
    ahead of any improvement in time or cost; the rule is applied independently to
    default and strict, and the record carries the decisive flow, the case counts,
    the timing deltas and the underlying reason."""
    # A credible candidate false pass: regression, even though the candidate is
    # twice as fast on every paired solve and cheaper per solve.
    baseline, candidate = _window(
        "20261215-210000", "20261215-211000", c_over={
            **_scaled("strict", 0.5, cost=0.25),
            ("strict", "loop-spec", 2): {"outcome": "false_pass", "seconds": 200.0, "cost": 0.30},
        })
    record = _verdict(baseline, candidate)

    assert set(record) >= {"verdict", "flow", "flows", "reasons"}
    assert isinstance(record["reasons"], list) and all(isinstance(r, str) for r in record["reasons"])
    assert set(record["flows"]) == set(FLOWS)
    _verdict_value(record, "regression")
    assert record["flow"] == "strict", "the false pass in strict decides the verdict"

    strict = _flow(record, "strict")
    assert strict["verdict"] == "regression"
    _names_a_false_pass(strict["reasons"], "loop-spec")
    _names_a_false_pass(record["reasons"], "loop-spec")  # the reason travels with the record
    assert any("loop-spec" in reason for reason in record["reasons"])

    # case counts: the failed check is visible, with the workload named
    assert strict["baseline"]["solved"] == 9 and strict["baseline"]["false_pass"] == 0
    assert strict["candidate"]["solved"] == 8 and strict["candidate"]["false_pass"] == 1
    assert strict["baseline"]["cases"] == {"loop-spec": 3, "loop-prbody": 3, "loop-pytest": 3}
    assert strict["candidate"]["cases"] == {"loop-spec": 2, "loop-prbody": 3, "loop-pytest": 3}

    # the speed win is still measured -- and still does not rescue the candidate
    timing = _timing(strict)
    assert timing["ratio"] == pytest.approx(0.5)
    assert timing["delta_seconds"] == pytest.approx(-200.0)  # median of -150/-200/-250
    assert timing["slowdown"] is False
    spec = _case(timing, "loop-spec")
    assert spec["paired"] == 2  # the false pass is not a paired solve
    assert spec["ratio"] == pytest.approx(0.5) and spec["delta_seconds"] == pytest.approx(-150.0)

    # ...and neither does the cheaper cost per solve (failed work included)
    assert strict["cost_per_solve"]["baseline"] == pytest.approx(0.50)
    assert strict["cost_per_solve"]["candidate"] == pytest.approx(0.2875)

    # the rule is applied independently: default's clean window still passes
    default = _flow(record, "default")
    assert default["verdict"] == "pass"
    assert _timing(default)["ratio"] == pytest.approx(1.0)

    # A single-window loss of solves is inconclusive pending confirmation -- the
    # paired-solve improvement cannot turn it into a pass.
    baseline, candidate = _window(
        "20261215-210000", "20261215-211000", c_over={
            **_scaled("strict", 0.5, cost=0.25),
            ("strict", "loop-prbody", 3): {"outcome": "failed", "seconds": 60.0, "cost": 0.30},
        })
    record = _verdict(baseline, candidate)
    _verdict_value(record, "inconclusive")
    assert record["flow"] == "strict"
    strict = _flow(record, "strict")
    assert strict["verdict"] == "inconclusive", "one window's lost solve is not a pass"
    assert any("loop-prbody" in reason for reason in strict["reasons"])
    assert strict["candidate"]["cases"]["loop-prbody"] == 2
    assert _timing(strict)["ratio"] == pytest.approx(0.5)  # measured, never decisive

    # The same case lost in two fresh comparable windows: regression, not
    # inconclusive, and the speed win changes nothing.
    loss = {**_scaled("strict", 0.5, cost=0.25),
            ("strict", "loop-prbody", 3): {"outcome": "failed", "seconds": 60.0, "cost": 0.30}}
    window_one = _window("20261215-210000", "20261215-211000", c_over=loss)
    window_two = _window("20261215-220000", "20261215-221000", c_over=loss)
    record = _verdict(*window_one, confirmation=window_two)
    _verdict_value(record, "regression")
    assert record["flow"] == "strict"
    strict = _flow(record, "strict")
    assert strict["verdict"] == "regression"
    assert any("loop-prbody" in reason for reason in strict["reasons"])

    # Baseline false passes are reported for inspection; on their own they do not
    # block a candidate that solves everything the baseline solved.
    baseline, candidate = _window(
        "20261215-210000", "20261215-211000",
        b_over={("strict", "loop-spec", 1): {"outcome": "false_pass", "seconds": 280.0}})
    record = _verdict(baseline, candidate)
    _verdict_value(record, "pass")
    assert record["flow"] is None, "both flows pass; no single flow is decisive"
    strict = _flow(record, "strict")
    assert strict["verdict"] == "pass"
    assert strict["baseline"]["false_pass"] == 1
    assert strict["baseline"]["cases"]["loop-spec"] == 2  # that case still has baseline solves
    assert strict["candidate"]["cases"]["loop-spec"] == 3
    _names_a_false_pass(strict["reasons"], "loop-spec")  # reported for inspection


def test_slowdown_needs_two_independent_windows() -> None:
    """Acceptance: the slowdown thresholds are pinned at their boundaries, one
    window's signal stays inconclusive, and only two fresh independent windows
    signalling the same flow are a regression -- reused samples never confirm."""
    baseline, candidate = _window("20261215-210000", "20261215-211000",
                                  c_over=_slow_candidate())
    record = _verdict(baseline, candidate)
    _verdict_value(record, "inconclusive")
    assert record["flow"] == "strict"

    strict = _flow(record, "strict")
    assert strict["verdict"] == "inconclusive", "a single slowdown signal needs confirmation"
    assert any("slow" in reason.lower() for reason in strict["reasons"])
    assert any("verify" in reason for reason in strict["reasons"]), \
        "the reason names the step accounting for the difference"

    timing = _timing(strict)
    # the pinned thresholds, measured at their boundary: ratio 1.20 exactly ...
    assert timing["ratio"] == pytest.approx(1.2)
    # ... and the median of the per-case deltas 60/80/100
    assert timing["delta_seconds"] == pytest.approx(80.0)
    assert timing["slowdown"] is True
    assert strict["confirmed_slowdown"] is False
    assert strict["confirmation_timing"] is None
    for case, (cand, base, delta) in {"loop-spec": (360.0, 300.0, 60.0),
                                      "loop-prbody": (480.0, 400.0, 80.0),
                                      "loop-pytest": (600.0, 500.0, 100.0)}.items():
        entry = _case(timing, case)
        assert entry["paired"] == 3
        assert entry["candidate_median_seconds"] == pytest.approx(cand)
        assert entry["baseline_median_seconds"] == pytest.approx(base)
        assert entry["ratio"] == pytest.approx(1.2)
        assert entry["delta_seconds"] == pytest.approx(delta)

    # the largest measured change by step: verify carries the whole slowdown
    assert set(timing["steps"]) == {"test", "build", "review", "verify"}
    assert timing["steps"]["verify"]["baseline_seconds"] == pytest.approx(840.0)
    assert timing["steps"]["verify"]["candidate_seconds"] == pytest.approx(1560.0)
    assert timing["steps"]["verify"]["delta_seconds"] == pytest.approx(720.0)
    for step in ("test", "build", "review"):
        assert timing["steps"][step]["delta_seconds"] == pytest.approx(0.0)
    assert timing["largest_step"] == "verify"

    # the rule is applied independently: default's unchanged window still passes
    default = _flow(record, "default")
    assert default["verdict"] == "pass"
    assert _timing(default)["ratio"] == pytest.approx(1.0)
    assert _timing(default)["slowdown"] is False

    # Below either threshold there is no signal, and one clean window passes:
    # the delta alone (58 s < 60) ...
    base290, cand348 = _window("20261215-210000", "20261215-211000",
                              b_over=_seconds("strict", {c: 290.0 for c in CASE_IDS}),
                              c_over=_seconds("strict", {c: 348.0 for c in CASE_IDS}))
    record = _verdict(base290, cand348)
    timing = _timing(_flow(record, "strict"))
    assert timing["ratio"] == pytest.approx(1.2)
    assert timing["delta_seconds"] == pytest.approx(58.0)
    assert timing["slowdown"] is False
    _verdict_value(record, "pass")
    assert record["flow"] is None
    # ... and the ratio alone (7190/6000 < 1.20).
    base6000, cand7190 = _window("20261215-210000", "20261215-211000",
                                b_over=_seconds("strict", {c: 6000.0 for c in CASE_IDS}),
                                c_over=_seconds("strict", {c: 7190.0 for c in CASE_IDS}))
    record = _verdict(base6000, cand7190)
    timing = _timing(_flow(record, "strict"))
    assert timing["ratio"] == pytest.approx(7190.0 / 6000.0)
    assert timing["delta_seconds"] == pytest.approx(1190.0)
    assert timing["slowdown"] is False
    _verdict_value(record, "pass")

    # Both thresholds exactly met still signals: ratios 1.2/1.25/1.02 have median
    # 1.20 and deltas 50/60/100 have median 60.
    base_b, cand_b = _window(
        "20261215-210000", "20261215-211000",
        b_over=_seconds("strict", {"loop-spec": 250.0, "loop-prbody": 240.0, "loop-pytest": 5000.0}),
        c_over=_seconds("strict", {"loop-spec": 300.0, "loop-prbody": 300.0, "loop-pytest": 5100.0}))
    record = _verdict(base_b, cand_b)
    strict = _flow(record, "strict")
    timing = _timing(strict)
    assert timing["ratio"] == pytest.approx(1.2)
    assert timing["delta_seconds"] == pytest.approx(60.0)
    assert timing["slowdown"] is True
    assert strict["verdict"] == "inconclusive"

    # Two fresh independent windows both signalling the same flow: regression.
    window_one = (baseline, candidate)
    window_two = _window("20261215-220000", "20261215-221000", c_over=_scaled("strict", 1.3))
    record = _verdict(*window_one, confirmation=window_two)
    _verdict_value(record, "regression")
    assert record["flow"] == "strict"
    strict = _flow(record, "strict")
    assert strict["verdict"] == "regression"
    assert strict["confirmed_slowdown"] is True
    confirm = strict["confirmation_timing"]
    assert confirm and confirm["ratio"] == pytest.approx(1.3)
    assert confirm["delta_seconds"] == pytest.approx(120.0)  # median of 90/120/150
    assert confirm["slowdown"] is True
    assert _flow(record, "default")["verdict"] == "pass"

    # A mixed confirmation is inconclusive: the second window shows no signal.
    clean_two = _window("20261215-220000", "20261215-221000")
    record = _verdict(*window_one, confirmation=clean_two)
    _verdict_value(record, "inconclusive")
    strict = _flow(record, "strict")
    assert strict["verdict"] == "inconclusive"
    assert strict["confirmed_slowdown"] is False
    confirm = strict["confirmation_timing"]
    assert confirm and confirm["slowdown"] is False

    # Reused samples offered as independent confirmation are detected: the same
    # run ids are the same observations, not new ones ...
    record = _verdict(*window_one, confirmation=window_one)
    _verdict_value(record, "inconclusive")
    strict = _flow(record, "strict")
    assert strict["verdict"] == "inconclusive"
    assert strict["confirmed_slowdown"] is False
    assert strict["confirmation_timing"] is None
    # ... and so are cells the bench marked as reused from the first window.
    reused_two = _window("20261215-220000", "20261215-221000",
                         c_over=_flow_overrides("strict", reused_from="20261215-211000"))
    record = _verdict(*window_one, confirmation=reused_two)
    _verdict_value(record, "inconclusive")
    strict = _flow(record, "strict")
    assert strict["verdict"] == "inconclusive"
    assert strict["confirmed_slowdown"] is False


def test_incomplete_or_unmatched_evidence_is_inconclusive() -> None:
    """Acceptance: an absent repeat, interrupted run, budget stop, provider error,
    mismatched workload, duplicated observation, missing metadata or missing timing
    never yields a pass -- and a proven quality failure is still reported when
    another observation is missing."""
    b_id, c_id = "20261215-210000", "20261215-211000"

    def check(baseline: dict, candidate: dict, *, expect_flow: str = "strict") -> dict:
        record = _verdict(baseline, candidate)
        _verdict_value(record, "inconclusive")
        strict = _flow(record, "strict")
        assert strict["verdict"] == "inconclusive", "an invalid sample is never a pass"
        assert strict["reasons"], "an invalid sample explains itself"
        if expect_flow is not None:
            assert record["flow"] == expect_flow
        return record

    # an absent repeat: the planned window is 3 cases x 3 repeats per flow per arm
    baseline, candidate = _window(b_id, c_id)
    candidate["cells"] = _drop(candidate["cells"], "strict", "loop-spec", 3)
    record = check(baseline, candidate)
    assert any("loop-spec" in reason
              for reason in _flow(record, "strict")["reasons"])

    # a duplicated observation of the same case and repeat
    baseline, candidate = _window(b_id, c_id)
    candidate["cells"].append(_cell("strict", "loop-spec", 2))
    check(baseline, candidate)

    # an interrupted run: the run never recorded its end
    baseline, candidate = _window(b_id, c_id, b_run={"ended_at": None})
    check(baseline, candidate, expect_flow=None)  # both flows share the run

    # a provider error recorded as an errored cell
    baseline, candidate = _window(b_id, c_id, c_over={
        ("strict", "loop-prbody", 2): {"outcome": "error", "seconds": 400.0, "cost": 0.20}})
    check(baseline, candidate)

    # a budget stop recorded as a stopped cell
    baseline, candidate = _window(b_id, c_id, c_over={
        ("strict", "loop-pytest", 1): {"outcome": "stopped", "seconds": 400.0, "cost": 0.20}})
    check(baseline, candidate)

    # a mismatched workload: a changed fixture digest on one case ...
    baseline, candidate = _window(b_id, c_id)
    candidate["cases"]["loop-spec"]["fixture_sha"] = "9" * 64
    check(baseline, candidate, expect_flow=None)
    # ... and a changed base SHA
    baseline, candidate = _window(b_id, c_id)
    candidate["cases"]["loop-prbody"]["base"] = "0000000"
    check(baseline, candidate, expect_flow=None)
    # ... and a case one arm never ran at all
    baseline, candidate = _window(b_id, c_id)
    extra = _cases()
    extra["loop-extra"] = {"kind": "pytest", "base": "57e5ad2", "fixture_sha": "7" * 64}
    baseline["cases"] = extra
    baseline["cells"] = baseline["cells"] + [
        _cell(flow, "loop-extra", repeat, seconds=250.0, steps={})
        for flow in FLOWS for repeat in REPEATS]
    check(baseline, candidate, expect_flow=None)

    # missing timing on a solved cell
    baseline, candidate = _window(b_id, c_id, c_over={
        ("strict", "loop-spec", 2): {"seconds": None}})
    check(baseline, candidate)

    # missing required metadata: the attempt cap and the sandbox setting
    baseline, candidate = _window(b_id, c_id, b_run={"max_attempts": None})
    check(baseline, candidate, expect_flow=None)
    baseline, candidate = _window(b_id, c_id, c_run={"sandbox": False})
    check(baseline, candidate, expect_flow=None)

    # a reused observation cannot stand in for a fresh one, in either arm
    baseline, candidate = _window(b_id, c_id, c_over=_flow_overrides("strict", reused_from=b_id))
    check(baseline, candidate)

    # A proven quality failure is regression even when another observation is
    # missing: the false pass is reported, not swallowed by the invalid sample.
    baseline, candidate = _window(b_id, c_id, c_over={
        ("strict", "loop-spec", 1): {"outcome": "false_pass", "seconds": 200.0, "cost": 0.30}})
    candidate["cells"] = _drop(candidate["cells"], "strict", "loop-pytest", 3)
    record = _verdict(baseline, candidate)
    _verdict_value(record, "regression")
    assert record["flow"] == "strict"
    strict = _flow(record, "strict")
    assert strict["verdict"] == "regression"
    _names_a_false_pass(strict["reasons"], "loop-spec")


def test_fast_failures_never_improve_latency() -> None:
    """Acceptance: only paired solves enter timing, so fast failures never make a
    candidate look quick; cost per solve carries the spend on unsuccessful work and
    is explicitly unavailable on zero solves or unpriced cells."""
    b_id, c_id = "20261215-210000", "20261215-211000"

    # A 30-second failure on one repeat: it neither joins the paired medians nor
    # rescues the solve loss it causes.
    baseline, candidate = _window(b_id, c_id, c_over={
        ("strict", "loop-pytest", 3): {"outcome": "failed", "seconds": 30.0, "cost": 0.40}})
    record = _verdict(baseline, candidate)
    _verdict_value(record, "inconclusive")
    assert record["flow"] == "strict"
    strict = _flow(record, "strict")
    assert strict["verdict"] == "inconclusive", "the lost solve is not a pass"
    timing = _timing(strict)
    entry = _case(timing, "loop-pytest")
    assert entry["paired"] == 2
    assert entry["candidate_median_seconds"] == pytest.approx(500.0)  # not 343 s
    assert entry["baseline_median_seconds"] == pytest.approx(500.0)
    assert entry["ratio"] == pytest.approx(1.0)
    assert entry["delta_seconds"] == pytest.approx(0.0)
    assert timing["ratio"] == pytest.approx(1.0)
    assert timing["delta_seconds"] == pytest.approx(0.0)
    assert timing["slowdown"] is False
    # the failure's 30 seconds never enter the per-step totals either
    assert timing["steps"]["test"]["baseline_seconds"] == pytest.approx(520.0)
    assert timing["steps"]["test"]["candidate_seconds"] == pytest.approx(520.0)
    assert timing["steps"]["test"]["delta_seconds"] == pytest.approx(0.0)
    # the failed cell's spend still lands in cost per solve
    assert strict["cost_per_solve"]["baseline"] == pytest.approx(0.50)
    assert strict["cost_per_solve"]["candidate"] == pytest.approx(0.55)

    # Two fast failures leave only one paired solve: the case's timing -- and the
    # flow's equal-weight medians over cases -- are unavailable, never optimistic.
    baseline, candidate = _window(b_id, c_id, c_over={
        ("strict", "loop-pytest", 2): {"outcome": "failed", "seconds": 30.0},
        ("strict", "loop-pytest", 3): {"outcome": "failed", "seconds": 30.0}})
    record = _verdict(baseline, candidate)
    _verdict_value(record, "inconclusive")
    strict = _flow(record, "strict")
    assert strict["verdict"] == "inconclusive"
    timing = _timing(strict)
    entry = _case(timing, "loop-pytest")
    assert entry["paired"] == 1
    assert entry["ratio"] is None and entry["delta_seconds"] is None
    assert timing["ratio"] is None and timing["delta_seconds"] is None
    assert timing["slowdown"] is False

    # Zero solves: timing and cost per solve are explicitly unavailable.
    baseline, candidate = _window(b_id, c_id, c_over=_flow_overrides(
        "strict", outcome="failed", seconds=30.0, cost=0.20))
    record = _verdict(baseline, candidate)
    _verdict_value(record, "inconclusive")
    strict = _flow(record, "strict")
    assert strict["verdict"] == "inconclusive"
    assert strict["candidate"]["solved"] == 0
    assert strict["candidate"]["cases"]["loop-spec"] == 0
    assert strict["cost_per_solve"]["candidate"] is None, "zero solves: no cost per solve"
    assert strict["cost_per_solve"]["baseline"] == pytest.approx(0.50)
    assert _timing(strict)["ratio"] is None

    # Matched fast failures on both arms solve nothing and cost nothing extra:
    # the comparison passes, and both arms' cost per solve counts the failed work.
    baseline, candidate = _window(
        b_id, c_id,
        b_over={("strict", "loop-spec", 3): {"outcome": "failed", "seconds": 30.0, "cost": 0.60}},
        c_over={("strict", "loop-spec", 3): {"outcome": "failed", "seconds": 30.0, "cost": 0.60}})
    record = _verdict(baseline, candidate)
    _verdict_value(record, "pass")
    assert record["flow"] is None
    strict = _flow(record, "strict")
    assert strict["verdict"] == "pass"
    assert strict["baseline"]["cases"]["loop-spec"] == 2
    assert strict["candidate"]["cases"]["loop-spec"] == 2
    assert strict["cost_per_solve"]["baseline"] == pytest.approx(0.575)
    assert strict["cost_per_solve"]["candidate"] == pytest.approx(0.575)

    # Incomplete pricing is an explicit unavailable value, and being diagnostic it
    # does not by itself sink an otherwise adequate window.
    baseline, candidate = _window(b_id, c_id, c_over={
        ("strict", "loop-prbody", 1): {"cost": None}})
    record = _verdict(baseline, candidate)
    _verdict_value(record, "pass")
    strict = _flow(record, "strict")
    assert strict["cost_per_solve"]["candidate"] is None, "unpriced work: unknown spend"
    assert strict["cost_per_solve"]["baseline"] == pytest.approx(0.50)
    assert strict["verdict"] == "pass"


def test_rescoring_is_free_and_intentional_changes_still_pass() -> None:
    """Model assignments, prompts, step limits and the harness revision may differ
    intentionally between the arms: they are part of the candidate under test, not a
    mismatch. Rescoring is free: the same samples give the same record, as plain
    JSON data."""
    baseline, candidate = _window("20261215-210000", "20261215-211000")
    variants = copy.deepcopy(candidate["variants"])
    for step in variants["strict"]["steps"]:
        step["model"] = "fake:candidate-model"
        step["prompt_sha"] = "9" * 64
        step["max_steps"] = 25
    variants["strict"]["fingerprint"] = "candidate-fp"
    candidate["variants"] = variants
    candidate["run"]["factory"] = "0.2.0"

    record = _verdict(baseline, candidate)
    _verdict_value(record, "pass")
    assert record["flow"] is None
    assert _flow(record, "strict")["verdict"] == "pass"
    assert _flow(record, "default")["verdict"] == "pass"

    # rescoring is free: the same saved samples replay to the same record
    assert _verdict(baseline, candidate) == record
    # the record is portable: plain JSON data, nothing else
    assert json.loads(json.dumps(record)) == record


# --------------------------------------------------------------- fixture check


def _paired(baseline: dict, candidate: dict, flow: str) -> dict:
    """{(case, repeat): (baseline cell, candidate cell)} where both arms solved."""
    base = {(c["case"], c["repeat"]): c for c in baseline["cells"]
            if c["variant"] == flow and c["outcome"] == "solved"}
    cand = {(c["case"], c["repeat"]): c for c in candidate["cells"]
            if c["variant"] == flow and c["outcome"] == "solved"}
    return {key: (base[key], cand[key]) for key in base if key in cand}


def _pair_seconds(baseline: dict, candidate: dict, flow: str, case: str) -> list:
    """Paired (candidate, baseline) wall seconds of one case, ordered by repeat."""
    return [(cand["seconds"], base["seconds"])
            for (pair_case, _), (base, cand) in sorted(_paired(baseline, candidate, flow).items())
            if pair_case == case]


def _medians(pairs: list) -> dict:
    return {"ratio": statistics.median(c / b for c, b in pairs),
            "delta": statistics.median(c - b for c, b in pairs),
            "candidate": statistics.median(c for c, _ in pairs),
            "baseline": statistics.median(b for _, b in pairs)}


def _step_sums(baseline: dict, candidate: dict, flow: str, step: str) -> tuple:
    pairs = _paired(baseline, candidate, flow)
    return (sum(b["step_totals"][step]["seconds"] for b, _ in pairs.values()),
            sum(c["step_totals"][step]["seconds"] for _, c in pairs.values()))


def _counts(record: dict, flow: str) -> dict:
    cells = [c for c in record["cells"] if c["variant"] == flow]
    return {"solved": sum(c["outcome"] == "solved" for c in cells),
            "false_pass": sum(c["outcome"] == "false_pass" for c in cells),
            "cases": {case: sum(c["case"] == case and c["outcome"] == "solved" for c in cells)
                      for case in CASE_IDS}}


def test_fixture_check_windows_pairing_and_medians() -> None:
    """The planted windows hold exactly the cells the tests above assert about.

    Runs without the verdict (it is not imported here): this recomputes, from the
    records alone, every number the acceptance tests pin -- the paired medians,
    ratios, deltas, step sums, counts and cost splits.
    """
    grid = _grid()
    # one fully fresh window: 18 cells per arm, 36 across it
    assert len(grid) == PLANNED_PER_ARM
    assert [(c["variant"], c["case"], c["repeat"]) for c in grid] == [
        (flow, case, repeat) for flow in FLOWS for case in CASE_IDS for repeat in REPEATS]
    for cell in grid:
        assert cell["outcome"] == "solved" and cell["reused_from"] is None
        assert cell["seconds"] == BASE_SECONDS[(cell["variant"], cell["case"])]
        assert cell["cost_usd"] == CELL_COST
        assert cell["role_seconds"] == pytest.approx(cell["seconds"])
        assert cell["unmeasured_seconds"] == pytest.approx(0.0)
        assert sum(t["seconds"] for t in cell["step_totals"].values()) == pytest.approx(cell["seconds"])
    record = _record("20261215-210000", grid)
    assert set(record) == {"version", "run", "variants", "cases", "cells"}
    assert list(record["variants"]) == list(FLOWS)  # both flows per arm
    assert record["run"]["repeat"] == 3 and record["run"]["sandbox"] is True
    assert record["run"]["max_attempts"] == 3
    assert list(record["cases"]) == list(CASE_IDS)
    assert all(record["cases"][case]["fixture_sha"] == sha
               for case, (_, _, sha) in CASE_FIXTURES.items())

    # test_slowdown_needs_two_independent_windows: the planted slowdown is
    # 1.2x on every case, carried by verify alone.
    baseline, candidate = _window("20261215-210000", "20261215-211000",
                                  c_over=_slow_candidate())
    for case, (cand, base) in {"loop-spec": (360.0, 300.0), "loop-prbody": (480.0, 400.0),
                               "loop-pytest": (600.0, 500.0)}.items():
        pairs = _pair_seconds(baseline, candidate, "strict", case)
        assert pairs == [(cand, base)] * 3
        assert _medians(pairs)["ratio"] == pytest.approx(RATIO_THRESHOLD)
        assert _medians(pairs)["delta"] == pytest.approx(cand - base)
    ratios = [statistics.median(c / b for c, b in _pair_seconds(baseline, candidate, "strict", case))
              for case in CASE_IDS]
    deltas = [statistics.median(c - b for c, b in _pair_seconds(baseline, candidate, "strict", case))
              for case in CASE_IDS]
    assert statistics.median(ratios) == pytest.approx(RATIO_THRESHOLD)
    assert statistics.median(deltas) == pytest.approx(80.0)  # median of 60/80/100
    assert all(_medians(_pair_seconds(baseline, candidate, "default", case))["ratio"]
               == pytest.approx(1.0) for case in CASE_IDS)
    assert _step_sums(baseline, candidate, "strict", "verify") == (840.0, 1560.0)
    for step in ("test", "build", "review"):
        base_sum, cand_sum = _step_sums(baseline, candidate, "strict", step)
        assert cand_sum == pytest.approx(base_sum)

    # ...and the boundary windows land where the test asserts they do
    base_b, cand_b = _window("20261215-210000", "20261215-211000",
                            b_over=_seconds("strict", {"loop-spec": 250.0, "loop-prbody": 240.0,
                                                      "loop-pytest": 5000.0}),
                            c_over=_seconds("strict", {"loop-spec": 300.0, "loop-prbody": 300.0,
                                                      "loop-pytest": 5100.0}))
    ratios = [statistics.median(c / b for c, b in _pair_seconds(base_b, cand_b, "strict", case))
              for case in CASE_IDS]
    deltas = [statistics.median(c - b for c, b in _pair_seconds(base_b, cand_b, "strict", case))
              for case in CASE_IDS]
    assert sorted(ratios) == pytest.approx([1.02, 1.2, 1.25])
    assert statistics.median(ratios) == pytest.approx(RATIO_THRESHOLD)
    assert sorted(deltas) == pytest.approx([50.0, 60.0, 100.0])
    assert statistics.median(deltas) == pytest.approx(DELTA_THRESHOLD)

    # the second window of the confirmation scenario: 1.3x, deltas 90/120/150
    base2, cand2 = _window("20261215-220000", "20261215-221000", c_over=_scaled("strict", 1.3))
    deltas = [statistics.median(c - b for c, b in _pair_seconds(base2, cand2, "strict", case))
              for case in CASE_IDS]
    assert statistics.median(deltas) == pytest.approx(120.0)
    assert all(_medians(_pair_seconds(base2, cand2, "strict", case))["ratio"]
               == pytest.approx(1.3) for case in CASE_IDS)

    # test_quality_precedes_speed: the false-pass window pairs 8 solves, halves
    # every paired duration, and still spends $0.30 on the false pass.
    baseline, candidate = _window("20261215-210000", "20261215-211000", c_over={
        **_scaled("strict", 0.5, cost=0.25),
        ("strict", "loop-spec", 2): {"outcome": "false_pass", "seconds": 200.0, "cost": 0.30}})
    pairs = _paired(baseline, candidate, "strict")
    assert len(pairs) == 8 and ("loop-spec", 2) not in pairs
    assert _counts(baseline, "strict") == {"solved": 9, "false_pass": 0,
                                           "cases": {"loop-spec": 3, "loop-prbody": 3,
                                                     "loop-pytest": 3}}
    assert _counts(candidate, "strict") == {"solved": 8, "false_pass": 1,
                                           "cases": {"loop-spec": 2, "loop-prbody": 3,
                                                     "loop-pytest": 3}}
    strict_cells = [c for c in candidate["cells"] if c["variant"] == "strict"]
    assert sum(c["cost_usd"] for c in strict_cells) == pytest.approx(2.30)
    assert 2.30 / 8 == pytest.approx(0.2875)
    deltas = [statistics.median(c - b for c, b in _pair_seconds(baseline, candidate, "strict", case))
              for case in CASE_IDS]
    assert statistics.median(deltas) == pytest.approx(-200.0)  # median of -150/-200/-250

    # the solve-loss windows lose loop-prbody #3 in both windows of the confirmation
    loss = {**_scaled("strict", 0.5, cost=0.25),
            ("strict", "loop-prbody", 3): {"outcome": "failed", "seconds": 60.0, "cost": 0.30}}
    baseline, candidate = _window("20261215-210000", "20261215-211000", c_over=loss)
    assert _counts(candidate, "strict")["cases"]["loop-prbody"] == 2
    assert len(_paired(baseline, candidate, "strict")) == 8

    # the baseline-false-pass window: the case still has two baseline solves
    baseline, candidate = _window("20261215-210000", "20261215-211000",
                                  b_over={("strict", "loop-spec", 1): {"outcome": "false_pass",
                                                                       "seconds": 280.0}})
    assert _counts(baseline, "strict") == {"solved": 8, "false_pass": 1,
                                          "cases": {"loop-spec": 2, "loop-prbody": 3,
                                                    "loop-pytest": 3}}
    assert ("loop-spec", 1) not in _paired(baseline, candidate, "strict")

    # test_fast_failures_never_improve_latency: the 30-second failure leaves two
    # paired solves at the baseline duration, and its spend lands in the totals.
    baseline, candidate = _window("20261215-210000", "20261215-211000", c_over={
        ("strict", "loop-pytest", 3): {"outcome": "failed", "seconds": 30.0, "cost": 0.40}})
    pairs = _pair_seconds(baseline, candidate, "strict", "loop-pytest")
    assert pairs == [(500.0, 500.0)] * 2
    assert _medians(pairs)["candidate"] == pytest.approx(500.0)
    assert _step_sums(baseline, candidate, "strict", "test") == (520.0, 520.0)
    strict_cells = [c for c in candidate["cells"] if c["variant"] == "strict"]
    assert sum(c["cost_usd"] for c in strict_cells) == pytest.approx(4.40)
    assert 4.40 / 8 == pytest.approx(0.55)

    # the matched-failure window: both arms fail the same cell, both spend $0.60 on it
    baseline, candidate = _window("20261215-210000", "20261215-211000",
                                 b_over={("strict", "loop-spec", 3): {"outcome": "failed",
                                                                      "seconds": 30.0,
                                                                      "cost": 0.60}},
                                 c_over={("strict", "loop-spec", 3): {"outcome": "failed",
                                                                      "seconds": 30.0,
                                                                      "cost": 0.60}})
    for arm in (baseline, candidate):
        assert _counts(arm, "strict") == {"solved": 8, "false_pass": 0,
                                          "cases": {"loop-spec": 2, "loop-prbody": 3,
                                                    "loop-pytest": 3}}
        assert sum(c["cost_usd"] for c in arm["cells"] if c["variant"] == "strict") == \
            pytest.approx(4.60)
    assert 4.60 / 8 == pytest.approx(0.575)

    # the invalid-sample helpers do exactly what their names say
    baseline, candidate = _window("20261215-210000", "20261215-211000")
    dropped = _drop(candidate["cells"], "strict", "loop-spec", 3)
    assert len(dropped) == PLANNED_PER_ARM - 1
    assert ("strict", "loop-spec", 3) not in {(c["variant"], c["case"], c["repeat"])
                                              for c in dropped}
    reused = _grid(_flow_overrides("strict", reused_from="20261215-210000"))
    assert all(c["reused_from"] == "20261215-210000"
               for c in reused if c["variant"] == "strict")
    assert all(c["reused_from"] is None for c in reused if c["variant"] == "default")

    # a solved cell with unknown wall time keeps its measured role seconds
    cell = _cell("strict", "loop-spec", 2, seconds=None)
    assert cell["seconds"] is None and cell["outcome"] == "solved"
    assert cell["role_seconds"] == pytest.approx(300.0)
    assert cell["unmeasured_seconds"] is None
