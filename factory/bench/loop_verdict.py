"""Offline verdicts for paired agent-loop benchmark windows.

The public :func:`verdict` function consumes the portable records produced by
``loop_evidence.read``.  It compares default with default and strict with
strict, never one flow with the other, and returns only JSON-compatible data.
Measured failures remain evidence: only missing, reused, interrupted or
otherwise unusable observations invalidate a window.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field


FLOWS = ("default", "strict")
EXPECTED_CASES = 3
EXPECTED_REPEATS = 3
MIN_PAIRED_SOLVES = 2
RATIO_THRESHOLD = 1.20
DELTA_THRESHOLD = 60.0

_QUALITY_OUTCOMES = {"solved", "false_pass", "failed", "regressed", "tampered", "gamed", "held"}
_INCOMPLETE_OUTCOMES = {"error", "stopped", "skipped", "not run"}

# These settings are not the configuration under test.  Older records may not
# carry all of them, but a value present on only one arm is not comparable.
_FIXED_RUN_FIELDS = (
    "runner", "runner_class", "cache", "cache_policy",
    "suite", "suite_id", "suite_sha", "suite_digest",
    "driver", "driver_id", "driver_sha", "driver_digest",
    "holdout_sha", "holdout_digest",
)
_SOURCE_FIELDS = ("arm_commit", "commit", "source_sha", "source_revision", "revision")


def _flow_lists() -> dict[str, list]:
    return {flow: [] for flow in FLOWS}


def _flow_dicts() -> dict[str, dict]:
    return {flow: {} for flow in FLOWS}


@dataclass
class _Window:
    baseline: dict
    candidate: dict
    cases: list[str]
    repeats: int = EXPECTED_REPEATS
    global_reasons: list[str] = field(default_factory=list)
    flow_reasons: dict[str, list[str]] = field(default_factory=_flow_lists)
    cells: dict[str, dict[str, list[dict]]] = field(
        default_factory=lambda: {flow: {"baseline": [], "candidate": []} for flow in FLOWS}
    )
    counts: dict[str, dict[str, dict]] = field(default_factory=_flow_dicts)
    timing: dict[str, dict] = field(default_factory=_flow_dicts)

    def valid(self, flow: str) -> bool:
        return not self.global_reasons and not self.flow_reasons[flow]

    def run_id(self, arm: str) -> str | None:
        run = getattr(self, arm).get("run", {})
        value = run.get("id") if isinstance(run, dict) else None
        return value if isinstance(value, str) and value else None


def _number(value: object, *, positive: bool = False) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    if not math.isfinite(value) or value < 0 or (positive and value == 0):
        return None
    return value


def _integer(value: object, *, positive: bool = True) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if positive and value < 1:
        return None
    return value


def _unique(lines: list[str]) -> list[str]:
    return list(dict.fromkeys(lines))


def _record_run_problems(record: dict, label: str) -> list[str]:
    reasons = []
    run = record.get("run")
    if not isinstance(run, dict):
        return [f"{label}: run metadata is missing"]

    run_id = run.get("id")
    if not isinstance(run_id, str) or not run_id:
        reasons.append(f"{label}: run id is missing")
    repeat = _integer(run.get("repeat"))
    if repeat != EXPECTED_REPEATS:
        reasons.append(f"{label}: repeats must be {EXPECTED_REPEATS}, not {run.get('repeat')!r}")
    if run.get("sandbox") is not True:
        reasons.append(f"{label}: a recorded sandboxed run is required")
    if _integer(run.get("max_attempts")) is None:
        reasons.append(f"{label}: attempt cap (max_attempts) is missing or invalid")
    if not run.get("ended_at"):
        reasons.append(f"{label}: run is interrupted or has no ended_at timestamp")

    if run.get("interrupted") or run.get("budget_exhausted") or run.get("provider_error"):
        reasons.append(f"{label}: run records an interruption, budget exhaustion or provider error")
    status = run.get("status")
    if isinstance(status, str) and status.lower() in {
        "error", "failed", "interrupted", "stopped", "budget_exhausted", "budget exhausted",
    }:
        reasons.append(f"{label}: run ended with {status}")
    return reasons


def _case_ids(record: dict, label: str, reasons: list[str]) -> list[str]:
    cases = record.get("cases")
    if not isinstance(cases, dict):
        reasons.append(f"{label}: case metadata is missing")
        return []
    if any(not isinstance(case, str) or not case for case in cases):
        reasons.append(f"{label}: case ids must be non-empty strings")
    return sorted(case for case in cases if isinstance(case, str) and case)


def _validate_cases(baseline: dict, candidate: dict, cases: list[str]) -> list[str]:
    reasons = []
    b_cases = baseline.get("cases") if isinstance(baseline.get("cases"), dict) else {}
    c_cases = candidate.get("cases") if isinstance(candidate.get("cases"), dict) else {}
    if set(b_cases) != set(c_cases):
        reasons.append("workload mismatch: baseline and candidate case sets differ")
    if len(cases) != EXPECTED_CASES:
        reasons.append(f"workload must contain {EXPECTED_CASES} cases; found {len(cases)}")

    for case in cases:
        b_case, c_case = b_cases.get(case), c_cases.get(case)
        for label, entry in (("baseline", b_case), ("candidate", c_case)):
            if not isinstance(entry, dict):
                reasons.append(f"{label}: case {case} metadata is missing")
                continue
            for key in ("kind", "base", "fixture_sha"):
                if not entry.get(key):
                    reasons.append(f"{label}: case {case} is missing {key}")
        if isinstance(b_case, dict) and isinstance(c_case, dict) and b_case != c_case:
            changed = sorted(set(b_case) | set(c_case))
            changed = [key for key in changed if b_case.get(key) != c_case.get(key)]
            reasons.append(f"workload mismatch for {case}: {', '.join(changed) or 'case metadata'}")
    return reasons


def _validate_run_compatibility(baseline: dict, candidate: dict, label: str) -> list[str]:
    b_run = baseline.get("run", {})
    c_run = candidate.get("run", {})
    if not isinstance(b_run, dict) or not isinstance(c_run, dict):
        return []
    reasons = []
    for key, description in (("repeat", "repeats"), ("sandbox", "sandbox setting"),
                             ("max_attempts", "attempt cap")):
        if b_run.get(key) != c_run.get(key):
            reasons.append(f"{label}: baseline and candidate {description} differ")
    for key in _FIXED_RUN_FIELDS:
        if b_run.get(key) != c_run.get(key):
            reasons.append(f"{label}: baseline and candidate {key} differ or are incomplete")
    b_id, c_id = b_run.get("id"), c_run.get("id")
    if b_id and c_id and b_id == c_id:
        reasons.append(f"{label}: baseline and candidate reuse run id {b_id}")
    return reasons


def _cell_flow(record: dict, cell: dict) -> str | None:
    variant = cell.get("variant")
    variants = record.get("variants", {})
    if not isinstance(variants, dict):
        return None
    resolved = variants.get(variant)
    resolved_flow = resolved.get("flow") if isinstance(resolved, dict) else None
    if variant in FLOWS and resolved_flow in (None, variant):
        return variant
    return resolved_flow if resolved_flow in FLOWS else None


def _variant_specs(record: dict, flow: str) -> list[dict]:
    variants = record.get("variants")
    if not isinstance(variants, dict):
        return []
    return [
        spec for variant, spec in sorted(variants.items(), key=lambda item: str(item[0]))
        if isinstance(spec, dict) and (variant == flow or spec.get("flow") == flow)
    ]


def _validate_variants(record: dict, label: str) -> dict[str, list[str]]:
    reasons = _flow_lists()
    for flow in FLOWS:
        if not _variant_specs(record, flow):
            reasons[flow].append(f"{label}: resolved {flow} variant settings are missing")
    return reasons


def _group_cells(window: _Window) -> None:
    for arm in ("baseline", "candidate"):
        record = getattr(window, arm)
        cells = record.get("cells")
        if not isinstance(cells, list):
            window.global_reasons.append(f"{arm}: cells are missing or not a list")
            continue
        for cell in cells:
            if not isinstance(cell, dict):
                window.global_reasons.append(f"{arm}: a cell record is not an object")
                continue
            flow = _cell_flow(record, cell)
            if flow is None:
                window.global_reasons.append(
                    f"{arm}: cell variant {cell.get('variant')!r} is not default or strict"
                )
                continue
            window.cells[flow][arm].append(cell)


def _cell_key(cell: dict) -> tuple[str, int] | None:
    case, repeat = cell.get("case"), cell.get("repeat")
    if not isinstance(case, str) or not case or _integer(repeat) is None:
        return None
    return case, repeat


def _validate_cells(window: _Window) -> None:
    for flow in FLOWS:
        for arm in ("baseline", "candidate"):
            cells = window.cells[flow][arm]
            expected = {(case, repeat) for case in window.cases
                        for repeat in range(1, window.repeats + 1)}
            observed = [_cell_key(cell) for cell in cells]
            keys = [key for key in observed if key is not None]
            counts = {key: keys.count(key) for key in set(keys)}
            for cell, key in zip(cells, observed):
                if key is None:
                    window.flow_reasons[flow].append(
                        f"{arm}: {flow} cell has an invalid case or repeat"
                    )
                if cell.get("reused_from") is not None:
                    window.flow_reasons[flow].append(
                        f"{arm}: {flow}/{cell.get('case')} repeat {cell.get('repeat')} "
                        f"reuses {cell.get('reused_from')!r}; a fresh observation is required"
                    )
                outcome = cell.get("outcome")
                if outcome in _INCOMPLETE_OUTCOMES:
                    window.flow_reasons[flow].append(
                        f"{arm}: {flow}/{cell.get('case')} repeat {cell.get('repeat')} "
                        f"is {outcome} ({cell.get('failure') or 'incomplete evidence'})"
                    )
                elif outcome not in _QUALITY_OUTCOMES:
                    window.flow_reasons[flow].append(
                        f"{arm}: {flow}/{cell.get('case')} repeat {cell.get('repeat')} "
                        f"has unknown outcome {outcome!r}"
                    )
                if outcome == "solved" and _number(cell.get("seconds"), positive=True) is None:
                    window.flow_reasons[flow].append(
                        f"{arm}: {flow}/{cell.get('case')} repeat {cell.get('repeat')} "
                        "is solved but has missing or invalid wall timing"
                    )
            for key in sorted(set(keys) - expected):
                window.flow_reasons[flow].append(
                    f"{arm}: unexpected {flow}/{key[0]} repeat {key[1]} observation"
                )
            for key in sorted(expected - set(keys)):
                window.flow_reasons[flow].append(
                    f"{arm}: {flow}/{key[0]} repeat {key[1]} is absent"
                )
            for key in sorted(key for key, count in counts.items() if count > 1):
                window.flow_reasons[flow].append(
                    f"{arm}: duplicated {flow}/{key[0]} repeat {key[1]} observation"
                )


def _counts(cells: list[dict], cases: list[str]) -> dict:
    observed_cases = {cell.get("case") for cell in cells if isinstance(cell.get("case"), str)}
    all_cases = sorted(set(cases) | observed_cases)
    return {
        "solved": sum(cell.get("outcome") == "solved" for cell in cells),
        "false_pass": sum(cell.get("outcome") == "false_pass" for cell in cells),
        "cases": {
            case: sum(cell.get("case") == case and cell.get("outcome") == "solved" for cell in cells)
            for case in all_cases
        },
    }


def _index_solves(cells: list[dict]) -> dict[tuple[str, int], list[dict]]:
    indexed: dict[tuple[str, int], list[dict]] = {}
    for cell in cells:
        key = _cell_key(cell)
        if key is not None and cell.get("outcome") == "solved":
            indexed.setdefault(key, []).append(cell)
    return indexed


def _paired_cells(baseline: list[dict], candidate: list[dict], case: str) -> list[tuple[dict, dict]]:
    base = _index_solves(baseline)
    cand = _index_solves(candidate)
    pairs = []
    for key in sorted(set(base) & set(cand)):
        if key[0] != case or len(base[key]) != 1 or len(cand[key]) != 1:
            continue
        b_cell, c_cell = base[key][0], cand[key][0]
        b_seconds = _number(b_cell.get("seconds"), positive=True)
        c_seconds = _number(c_cell.get("seconds"), positive=True)
        if b_seconds is not None and c_seconds is not None:
            pairs.append((b_cell, c_cell))
    return pairs


def _step_changes(pairs: list[tuple[dict, dict]]) -> tuple[dict, str | None]:
    if not pairs or any(not isinstance(b.get("step_totals"), dict)
                        or not isinstance(c.get("step_totals"), dict) for b, c in pairs):
        return {}, None
    names = sorted({name for cell in (cell for pair in pairs for cell in pair)
                    for name in cell["step_totals"]})
    steps = {}
    for name in names:
        baseline_total, candidate_total = 0.0, 0.0
        complete = True
        for b_cell, c_cell in pairs:
            for cell, which in ((b_cell, "baseline"), (c_cell, "candidate")):
                if name not in cell["step_totals"]:
                    continue  # a role absent from one configuration contributes zero
                total = cell["step_totals"][name]
                seconds = total.get("seconds") if isinstance(total, dict) else None
                seconds = _number(seconds)
                if seconds is None:
                    complete = False
                    break
                if which == "baseline":
                    baseline_total += seconds
                else:
                    candidate_total += seconds
            if not complete:
                break
        if complete and math.isfinite(baseline_total) and math.isfinite(candidate_total):
            steps[name] = {
                "baseline_seconds": baseline_total,
                "candidate_seconds": candidate_total,
                "delta_seconds": candidate_total - baseline_total,
            }
    changed = [name for name, values in steps.items() if values["delta_seconds"] != 0]
    largest = min(changed, key=lambda name: (-abs(steps[name]["delta_seconds"]), name)) if changed else None
    return steps, largest


def _timing(window: _Window, flow: str) -> dict:
    baseline = window.cells[flow]["baseline"]
    candidate = window.cells[flow]["candidate"]
    cases = {}
    all_pairs = []
    for case in window.cases:
        pairs = _paired_cells(baseline, candidate, case)
        all_pairs.extend(pairs)
        candidate_seconds = [_number(c["seconds"], positive=True) for _, c in pairs]
        baseline_seconds = [_number(b["seconds"], positive=True) for b, _ in pairs]
        enough = len(pairs) >= MIN_PAIRED_SOLVES
        cases[case] = {
            "paired": len(pairs),
            "candidate_median_seconds": (float(statistics.median(candidate_seconds))
                                         if candidate_seconds else None),
            "baseline_median_seconds": (float(statistics.median(baseline_seconds))
                                        if baseline_seconds else None),
            "ratio": (float(statistics.median(c / b for c, b in zip(candidate_seconds, baseline_seconds)))
                      if enough else None),
            "delta_seconds": (float(statistics.median(c - b for c, b in zip(candidate_seconds, baseline_seconds)))
                              if enough else None),
        }
    adequate = (len(cases) == EXPECTED_CASES and bool(cases)
                and all(entry["paired"] >= MIN_PAIRED_SOLVES for entry in cases.values()))
    ratio = (float(statistics.median(entry["ratio"] for entry in cases.values()))
             if adequate else None)
    delta = (float(statistics.median(entry["delta_seconds"] for entry in cases.values()))
             if adequate else None)
    steps, largest = _step_changes(all_pairs)
    return {
        "ratio": ratio,
        "delta_seconds": delta,
        "slowdown": bool(ratio is not None and delta is not None
                         and ratio >= RATIO_THRESHOLD and delta >= DELTA_THRESHOLD),
        "cases": cases,
        "steps": steps,
        "largest_step": largest,
    }


def _analyze_window(baseline: dict, candidate: dict) -> _Window:
    baseline = baseline if isinstance(baseline, dict) else {}
    candidate = candidate if isinstance(candidate, dict) else {}
    window = _Window(baseline, candidate, [])
    window.global_reasons.extend(_record_run_problems(baseline, "baseline"))
    window.global_reasons.extend(_record_run_problems(candidate, "candidate"))

    b_cases = _case_ids(baseline, "baseline", window.global_reasons)
    c_cases = _case_ids(candidate, "candidate", window.global_reasons)
    window.cases = sorted(set(b_cases) | set(c_cases))
    window.global_reasons.extend(_validate_cases(baseline, candidate, window.cases))
    window.global_reasons.extend(_validate_run_compatibility(baseline, candidate, "window"))

    b_run = baseline.get("run", {})
    if isinstance(b_run, dict) and _integer(b_run.get("repeat")) == EXPECTED_REPEATS:
        window.repeats = EXPECTED_REPEATS

    for arm in ("baseline", "candidate"):
        variant_reasons = _validate_variants(getattr(window, arm), arm)
        for flow in FLOWS:
            window.flow_reasons[flow].extend(variant_reasons[flow])
    _group_cells(window)
    _validate_cells(window)
    for flow in FLOWS:
        window.counts[flow] = {
            "baseline": _counts(window.cells[flow]["baseline"], window.cases),
            "candidate": _counts(window.cells[flow]["candidate"], window.cases),
        }
        window.timing[flow] = _timing(window, flow)
    window.global_reasons = _unique(window.global_reasons)
    for flow in FLOWS:
        window.flow_reasons[flow] = _unique(window.flow_reasons[flow])
    return window


def _cost_per_solve(counts: dict, cells: list[dict]) -> float | None:
    solved = counts["solved"]
    if not solved:
        return None
    costs = [_number(cell.get("cost_usd")) for cell in cells]
    if any(cost is None for cost in costs):
        return None
    total = sum(cost for cost in costs if cost is not None)
    value = total / solved
    return value if math.isfinite(value) else None


def _losses(window: _Window, flow: str) -> list[str]:
    baseline = window.counts[flow]["baseline"]["cases"]
    candidate = window.counts[flow]["candidate"]["cases"]
    return [case for case in window.cases if candidate.get(case, 0) < baseline.get(case, 0)]


def _without_baseline_solves(window: _Window, flow: str) -> list[str]:
    baseline = window.counts[flow]["baseline"]["cases"]
    return [case for case in window.cases if baseline.get(case, 0) == 0]


def _false_passes(window: _Window, flow: str, arm: str) -> list[dict]:
    return [cell for cell in window.cells[flow][arm] if cell.get("outcome") == "false_pass"]


def _false_pass_reason(cell: dict, flow: str, arm: str, confirmation: bool = False) -> str:
    failure = cell.get("failure")
    if failure in (None, "", "none"):
        failure = "hidden tests"
    prefix = "confirmation " if confirmation else ""
    return (f"{prefix}{arm} false pass in {flow}/{cell.get('case')} repeat "
            f"{cell.get('repeat')}: independent check failed: {failure}")


def _compare_windows(first: _Window, second: _Window) -> tuple[list[str], dict[str, list[str]]]:
    global_reasons = []
    flow_reasons = _flow_lists()
    first_ids = {run_id for run_id in (first.run_id("baseline"), first.run_id("candidate")) if run_id}
    second_ids = [second.run_id("baseline"), second.run_id("candidate")]
    for arm, run_id in zip(("baseline", "candidate"), second_ids):
        if run_id and run_id in first_ids:
            global_reasons.append(f"confirmation {arm} reuses run id {run_id}; observations are not fresh")
    if second_ids[0] and second_ids[0] == second_ids[1]:
        global_reasons.append(f"confirmation arms reuse run id {second_ids[0]}")

    for arm in ("baseline", "candidate"):
        a_record, b_record = getattr(first, arm), getattr(second, arm)
        a_run, b_run = a_record.get("run", {}), b_record.get("run", {})
        if isinstance(a_run, dict) and isinstance(b_run, dict):
            for key, description in (("repeat", "repeats"), ("sandbox", "sandbox setting"),
                                     ("max_attempts", "attempt cap"), ("factory", "harness revision")):
                if a_run.get(key) != b_run.get(key):
                    global_reasons.append(f"confirmation {arm}: {description} differs between windows")
            for key in _FIXED_RUN_FIELDS + _SOURCE_FIELDS:
                if a_run.get(key) != b_run.get(key):
                    global_reasons.append(f"confirmation {arm}: {key} differs between windows")
        if a_record.get("cases") != b_record.get("cases"):
            global_reasons.append(f"confirmation {arm}: workload metadata differs between windows")
        for flow in FLOWS:
            if _variant_specs(a_record, flow) != _variant_specs(b_record, flow):
                flow_reasons[flow].append(
                    f"confirmation {arm}: resolved {flow} settings under test differ between windows"
                )
    return _unique(global_reasons), {flow: _unique(flow_reasons[flow]) for flow in FLOWS}


def _timing_problems(window: _Window, flow: str, confirmation: bool = False) -> list[str]:
    prefix = "confirmation: " if confirmation else ""
    return [
        f"{prefix}{flow}/{case} has only {entry['paired']} paired solves; "
        f"at least {MIN_PAIRED_SOLVES} are required"
        for case, entry in window.timing[flow]["cases"].items()
        if entry["paired"] < MIN_PAIRED_SOLVES
    ]


def _slowdown_reason(window: _Window, flow: str, *, confirmed: bool, confirmation: bool = False) -> str:
    timing = window.timing[flow]
    prefix = "confirmation " if confirmation else ""
    reason = (f"{prefix}{flow} slowdown: paired ratio {timing['ratio']:.3f}, "
              f"signed delta {timing['delta_seconds']:+.3f} seconds")
    largest = timing.get("largest_step")
    if largest is not None:
        delta = timing["steps"][largest]["delta_seconds"]
        reason += f"; largest measured step change is {largest} ({delta:+.3f} seconds)"
    if confirmed:
        reason += "; reproduced in two fresh independent windows"
    elif confirmation:
        reason += "; the first window did not signal, so the confirmation is mixed"
    else:
        reason += "; an independent confirmation is required"
    return reason


def _flow_verdict(first: _Window, second: _Window | None, flow: str,
                  cross_global: list[str], cross_flow: list[str], confirmation_supplied: bool) -> dict:
    reasons = []
    first_false = _false_passes(first, flow, "candidate")
    second_false = _false_passes(second, flow, "candidate") if second is not None else []
    reasons.extend(_false_pass_reason(cell, flow, "candidate") for cell in first_false)
    reasons.extend(_false_pass_reason(cell, flow, "candidate", True) for cell in second_false)
    for window, confirmation in ((first, False), (second, True)):
        if window is not None:
            reasons.extend(_false_pass_reason(cell, flow, "baseline", confirmation)
                           for cell in _false_passes(window, flow, "baseline"))

    reasons.extend(first.global_reasons)
    reasons.extend(first.flow_reasons[flow])
    if second is not None:
        reasons.extend(f"confirmation: {reason}" for reason in second.global_reasons)
        reasons.extend(f"confirmation: {reason}" for reason in second.flow_reasons[flow])
    reasons.extend(cross_global)
    reasons.extend(cross_flow)

    first_losses = _losses(first, flow)
    second_losses = _losses(second, flow) if second is not None else []
    comparable = bool(second is not None and first.valid(flow) and second.valid(flow)
                      and not cross_global and not cross_flow)
    repeated_losses = sorted(set(first_losses) & set(second_losses)) if comparable else []
    for case in first_losses:
        before = first.counts[flow]["baseline"]["cases"].get(case, 0)
        after = first.counts[flow]["candidate"]["cases"].get(case, 0)
        if case in repeated_losses:
            reasons.append(f"{flow}/{case}: repeated solve loss in two fresh comparable windows "
                           f"({after}/{before} solved in the first window)")
        else:
            reasons.append(f"{flow}/{case}: candidate solved {after} versus baseline {before}; "
                           "a fresh confirmation is required")
    for case in second_losses:
        if case not in repeated_losses:
            before = second.counts[flow]["baseline"]["cases"].get(case, 0)
            after = second.counts[flow]["candidate"]["cases"].get(case, 0)
            reasons.append(f"confirmation {flow}/{case}: candidate solved {after} versus baseline {before}; "
                           "the solve loss is not repeated in a comparable pair of windows")

    no_baseline = _without_baseline_solves(first, flow)
    second_no_baseline = _without_baseline_solves(second, flow) if second is not None else []
    for case in no_baseline:
        reasons.append(f"{flow}/{case}: no successful baseline observation can support a pass")
    for case in second_no_baseline:
        reasons.append(f"confirmation {flow}/{case}: no successful baseline observation can support a pass")

    reasons.extend(_timing_problems(first, flow))
    if second is not None:
        reasons.extend(_timing_problems(second, flow, True))

    first_adequate = first.timing[flow]["ratio"] is not None and first.timing[flow]["delta_seconds"] is not None
    second_adequate = bool(second is not None and second.timing[flow]["ratio"] is not None
                           and second.timing[flow]["delta_seconds"] is not None)
    usable_confirmation = comparable and first_adequate and second_adequate
    confirmation_timing = second.timing[flow] if usable_confirmation else None
    confirmed_slowdown = bool(usable_confirmation and first.timing[flow]["slowdown"]
                              and second.timing[flow]["slowdown"])

    if first.timing[flow]["slowdown"]:
        reasons.append(_slowdown_reason(first, flow, confirmed=confirmed_slowdown))
        if usable_confirmation and not second.timing[flow]["slowdown"]:
            reasons.append(f"{flow}: confirmation did not reproduce the slowdown; the result is mixed")
    if second is not None and second.timing[flow]["slowdown"] and not first.timing[flow]["slowdown"]:
        reasons.append(_slowdown_reason(second, flow, confirmed=False, confirmation=True))

    invalid = bool(first.global_reasons or first.flow_reasons[flow] or cross_global or cross_flow
                   or (second is not None and (second.global_reasons or second.flow_reasons[flow]))
                   or (confirmation_supplied and second is None))
    if first_false or second_false:
        outcome = "regression"
    elif repeated_losses or confirmed_slowdown:
        outcome = "regression"
    elif invalid:
        outcome = "inconclusive"
    elif first_losses or second_losses or no_baseline or second_no_baseline:
        outcome = "inconclusive"
    elif not first_adequate or (second is not None and not second_adequate):
        outcome = "inconclusive"
    elif first.timing[flow]["slowdown"] or (second is not None and second.timing[flow]["slowdown"]):
        outcome = "inconclusive"
    else:
        outcome = "pass"
        reasons.append(f"{flow}: complete comparable evidence shows no quality loss or confirmed slowdown")

    return {
        "verdict": outcome,
        "reasons": _unique(reasons),
        "baseline": first.counts[flow]["baseline"],
        "candidate": first.counts[flow]["candidate"],
        "timing": first.timing[flow],
        "confirmed_slowdown": confirmed_slowdown,
        "confirmation_timing": confirmation_timing,
        "cost_per_solve": {
            "baseline": _cost_per_solve(first.counts[flow]["baseline"], first.cells[flow]["baseline"]),
            "candidate": _cost_per_solve(first.counts[flow]["candidate"], first.cells[flow]["candidate"]),
        },
    }


def _overall(flows: dict[str, dict]) -> dict:
    if any(flows[flow]["verdict"] == "regression" for flow in FLOWS):
        outcome = "regression"
        decisive = [flow for flow in FLOWS if flows[flow]["verdict"] == "regression"]
    elif any(flows[flow]["verdict"] == "inconclusive" for flow in FLOWS):
        outcome = "inconclusive"
        decisive = [flow for flow in FLOWS if flows[flow]["verdict"] == "inconclusive"]
    else:
        outcome = "pass"
        decisive = []
    ordered = sorted(FLOWS, key=lambda flow: ({"regression": 0, "inconclusive": 1, "pass": 2}
                                               [flows[flow]["verdict"]], FLOWS.index(flow)))
    reasons = _unique([f"{flow}: {reason}" for flow in ordered for reason in flows[flow]["reasons"]])
    return {
        "verdict": outcome,
        "flow": decisive[0] if len(decisive) == 1 else None,
        "reasons": reasons,
        "flows": flows,
    }


def verdict(baseline: dict, candidate: dict, confirmation: tuple[dict, dict] | None = None) -> dict:
    """Replay the decision rule on one window and an optional fresh confirmation.

    ``baseline`` and ``candidate`` are arm records containing both flows.  A
    confirmation is another ``(baseline, candidate)`` pair.  The function does
    not mutate or rescore the inputs; it only recomputes their deterministic
    comparison.
    """
    first = _analyze_window(baseline, candidate)
    confirmation_supplied = confirmation is not None
    second = None
    cross_global: list[str] = []
    cross_flow = _flow_lists()
    if confirmation_supplied:
        if (isinstance(confirmation, (tuple, list)) and len(confirmation) == 2
                and all(isinstance(record, dict) for record in confirmation)):
            second = _analyze_window(confirmation[0], confirmation[1])
            cross_global, cross_flow = _compare_windows(first, second)
        else:
            cross_global = ["confirmation must be a (baseline, candidate) pair of evidence records"]

    flows = {
        flow: _flow_verdict(first, second, flow, cross_global, cross_flow[flow], confirmation_supplied)
        for flow in FLOWS
    }
    return _overall(flows)
