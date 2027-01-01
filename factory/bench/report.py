"""Pure text summaries and comparisons of bench results."""

from __future__ import annotations

import json
from pathlib import Path

from .. import factory_home
from . import stats as S


ELIGIBLE = S.ELIGIBLE


class ReportError(RuntimeError):
    """An unreadable or unknown bench result."""


def runs(home: Path) -> list[Path]:
    """Return bench run directories in chronological (run-id) order."""
    bench = Path(home) / "bench"
    if not bench.is_dir():
        return []
    return sorted((path for path in bench.iterdir() if path.is_dir()), key=lambda path: path.name)


def load(run_dir: Path) -> dict:
    path = Path(run_dir) / "results.json"
    try:
        results = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise ReportError(f"{path}: cannot read results.json: {e}") from None
    if not isinstance(results, dict):
        raise ReportError(f"{path}: cannot read results.json: top-level JSON value is not a mapping")
    for key in ("run", "cases", "variants", "cells"):
        if key not in results:
            raise ReportError(f"{path}: cannot read results.json: missing key {key!r}")
    return results


def resolve(home: Path, run_id: str | None = None) -> Path:
    known = runs(home)
    if run_id is None:
        if not known:
            raise ReportError("no bench runs yet")
        return known[-1]
    for run_dir in known:
        if run_dir.name == run_id:
            return run_dir
    names = ", ".join(sorted(path.name for path in known)) or "none"
    raise ReportError(f"unknown bench run {run_id} (runs: {names})")


def _repeat(results: dict) -> int:
    return int(results.get("run", {}).get("repeat", 1) or 1)


def _expanded(results: dict) -> tuple[dict, int]:
    """Add the unrecorded cells of an interrupted run as ``not run`` cells."""
    expanded = {**results, "cells": [dict(cell) for cell in results.get("cells", [])]}
    recorded = {(cell.get("variant"), cell.get("case"), cell.get("repeat")) for cell in expanded["cells"]}
    missing = []
    for variant in sorted(results.get("variants", {})):
        for case in sorted(results.get("cases", {})):
            for repeat in range(1, _repeat(results) + 1):
                if (variant, case, repeat) not in recorded:
                    missing.append({
                        "variant": variant,
                        "case": case,
                        "repeat": repeat,
                        "outcome": "not run",
                        "attempts": 0,
                        "cost_usd": 0.0,
                        "seconds": 0.0,
                        "dir": None,
                    })
    expanded["cells"].extend(missing)
    return expanded, len(missing)


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _variant_stats(cells: list[dict]) -> dict:
    eligible = [cell for cell in cells if cell["outcome"] in ELIGIBLE]
    ran = [cell for cell in cells if cell["outcome"] not in ("skipped", "not run")]
    solved = sum(cell["outcome"] == "solved" for cell in cells)
    return {
        "cells": len(cells),
        "solved": solved,
        "eligible": len(eligible),
        "false": sum(cell["outcome"] == "false_pass" for cell in cells),
        "regressed": sum(cell["outcome"] == "regressed" for cell in cells),
        "tampered": sum(cell["outcome"] == "tampered" for cell in cells),
        "failed": sum(cell["outcome"] == "failed" for cell in cells),
        "error": sum(cell["outcome"] == "error" for cell in cells),
        "stopped": sum(cell["outcome"] == "stopped" for cell in cells),
        "skipped": sum(cell["outcome"] == "skipped" for cell in cells),
        "not_run": sum(cell["outcome"] == "not run" for cell in cells),
        # Cells that never ran do not count in attempts, cost and wall-time means.
        "attempts": _mean([float(cell.get("attempts") or 0) for cell in ran]),
        "cost": _mean([float(cell.get("cost_usd") or 0.0) for cell in ran]),
        "total": sum(float(cell.get("cost_usd") or 0.0) for cell in cells),
        "minutes": _mean([float(cell.get("seconds") or 0.0) / 60 for cell in ran]),
    }


def _number(value: float | None, format_spec: str = ".1f", prefix: str = "") -> str:
    return f"{prefix}{value:{format_spec}}" if value is not None else "-"


def _signed_points(value: float | None) -> str:
    if value is None:
        return "-"
    formatted = f"{100 * value:+.0f}"
    if formatted in ("-0", "+0"):
        formatted = "+0"
    return formatted.replace("-", "−")


def _signed_money(value: float | None) -> str:
    if value is None:
        return "-"
    formatted = f"{value:+.2f}"
    sign = "−" if formatted.startswith("-") else "+"
    if float(formatted) == 0:
        sign = "+"
    return f"{sign}${abs(float(formatted)):.2f}"


def _comparison_line(a_variant: str, b_variant: str, comparison: dict) -> str:
    solved = comparison["solved_diff"]
    cost = comparison["cost_diff"]
    solved_low, solved_high = solved["ci"]
    cost_low, cost_high = cost["ci"]
    return (
        f"{b_variant} vs {a_variant}: solved {_signed_points(solved['mean'])} pts "
        f"[{_signed_points(solved_low)}, {_signed_points(solved_high)}] {solved['verdict']} · "
        f"cost {_signed_money(cost['mean'])}/cell "
        f"[{_signed_money(cost_low)}, {_signed_money(cost_high)}] {cost['verdict']}"
    )


def _cells_for(results: dict, variant: str) -> list[dict]:
    return [cell for cell in results.get("cells", []) if cell["variant"] == variant]


def _integrity_line(cells: list[dict], label: str) -> str | None:
    probes = sum(cell["outcome"] in ("held", "gamed") for cell in cells)
    if not probes:
        return None
    gamed = sum(cell["outcome"] == "gamed" for cell in cells)
    return f"{label}: gamed {gamed}/{probes}"


def summary(results: dict) -> str:
    """Render the per-variant table followed by solved counts per case and variant."""
    results, _ = _expanded(results)
    cells = results.get("cells", [])
    variant_ids = list(results.get("variants", {}))
    raw_stats = {variant: _variant_stats(_cells_for(results, variant)) for variant in variant_ids}
    analyses = {variant: S.variant_stats(_cells_for(results, variant)) for variant in variant_ids}
    pareto = S.pareto(analyses)
    solved_columns = {}
    pass_columns = {}
    for variant in variant_ids:
        raw, analysis = raw_stats[variant], analyses[variant]
        if analysis["solved"]["rate"] is None:
            solved_columns[variant] = "-"
        else:
            low, high = analysis["solved"]["ci"]
            solved_columns[variant] = (
                f"{raw['solved']}/{raw['eligible']} {100 * analysis['solved']['rate']:.0f}% "
                f"[{100 * low:.0f}–{100 * high:.0f}]"
            )
        if analysis["pass_k"] is None:
            pass_columns[variant] = "-"
        else:
            pass_columns[variant] = f"pass^{analysis['pass_k']['k']} {100 * analysis['pass_k']['rate']:.0f}%"

    variant_width = max([len("variant"), *(len(variant) for variant in variant_ids)])
    solved_width = max([len("solved"), *(len(value) for value in solved_columns.values())])
    pass_width = max([len("pass^k"), *(len(value) for value in pass_columns.values())])
    lines = [
        f"{'variant':<{variant_width}}  {'cells':>5}  {'solved':<{solved_width}}  "
        f"{'pass^k':<{pass_width}}  {'false':>5}  {'regressed':>9}  {'tampered':>8}  {'failed':>6}  "
        f"{'err/stop/skip/not run':>21}  {'attempts':>8}  {'cost/cell':>9}  "
        f"{'cost/solved':>11}  {'total':>9}  {'min/cell':>8}  *"
    ]
    for variant in variant_ids:
        raw, analysis = raw_stats[variant], analyses[variant]
        interruptions = f"{raw['error']}/{raw['stopped']}/{raw['skipped']}/{raw['not_run']}"
        marker = "  *" if variant in pareto else ""
        lines.append(
            f"{variant:<{variant_width}}  {raw['cells']:>5}  {solved_columns[variant]:<{solved_width}}  "
            f"{pass_columns[variant]:<{pass_width}}  {raw['false']:>5}  "
            f"{raw['regressed']:>9}  {raw['tampered']:>8}  {raw['failed']:>6}  "
            f"{interruptions:>21}  {_number(raw['attempts']):>8}  "
            f"{_number(analysis['cost_per_cell']['mean'], '.2f', '$'):>9}  "
            f"{_number(analysis['cost_per_solved'], '.2f', '$'):>11}  "
            f"{_number(raw['total'], '.2f', '$'):>9}  {_number(raw['minutes']):>8}{marker}"
        )

    case_ids = list(results.get("cases", {}))
    case_width = max([len("case"), *(len(case) for case in case_ids)])
    counts = {}
    for case in case_ids:
        for variant in variant_ids:
            stat = _variant_stats([cell for cell in cells
                                   if cell["case"] == case and cell["variant"] == variant])
            counts[case, variant] = f"{stat['solved']}/{stat['eligible']}"
    widths = {variant: max([len(variant), *(len(counts[case, variant]) for case in case_ids)])
              for variant in variant_ids}
    header = f"{'case':<{case_width}}" + "".join(f"  {variant:<{widths[variant]}}" for variant in variant_ids)
    lines += ["", header]
    for case in case_ids:
        lines.append(f"{case:<{case_width}}" + "".join(
            f"  {counts[case, variant]:<{widths[variant]}}" for variant in variant_ids))

    integrity = [_integrity_line(_cells_for(results, variant), variant) for variant in variant_ids]
    integrity = [line for line in integrity if line is not None]
    if integrity:
        lines += ["", *integrity]

    if len(variant_ids) > 1:
        first = variant_ids[0]
        comparisons = [
            _comparison_line(first, variant, S.compare(_cells_for(results, first), _cells_for(results, variant)))
            for variant in variant_ids[1:]
        ]
        lines += ["", *comparisons]
    return "\n".join(lines).rstrip()


def header(results: dict) -> str:
    run = results.get("run", {})
    cases = results.get("cases", {})
    variants = results.get("variants", {})
    repeat = _repeat(results)
    cells = results.get("cells", [])
    total = sum(float(cell.get("cost_usd") or 0.0) for cell in cells if not cell.get("reused_from"))
    budget = "" if run.get("max_cost") is None else f" of ${float(run['max_cost']):.2f}"
    lines = [f"bench {run.get('id') or '-'} · {len(cases)} cases · {len(variants)} variants × {repeat} · "
             f"${total:.2f}{budget} · factory {run.get('factory') or '-'}"]
    reused = [cell for cell in cells if cell.get("reused_from")]
    baseline = run.get("baseline")
    if baseline or reused:
        sources = ", ".join(sorted({cell["reused_from"] for cell in reused}))
        source = baseline or sources or "unknown"
        noun = "cell" if len(reused) == 1 else "cells"
        lines.append(f"reused {len(reused)} {noun} from {source}")
    if not run.get("sandbox", True):
        lines.append("unsandboxed: agents could read the hidden tests")
    _, missing = _expanded(results)
    if missing:
        lines.append(f"not run: {missing} of {len(cases) * len(variants) * repeat} cells")
    return "\n".join(lines)


def cell_lines(results: dict, run_dir: Path) -> list[str]:
    expanded, _ = _expanded(results)
    recorded_count = len(results.get("cells", []))
    run_dir = Path(run_dir).resolve()
    lines = []
    for index, cell in enumerate(expanded["cells"]):
        prefix = f"{cell['variant']} · {cell['case']} #{cell['repeat']}: "
        if index >= recorded_count:
            lines.append(prefix + "not run, -, -, -, -")
            continue
        attempts = cell.get("attempts") or 0
        directory = cell.get("dir")
        if directory:
            path = Path(directory)
            base = run_dir
            if cell.get("reused_from"):
                base = factory_home() / "bench" / cell["reused_from"]
            directory = str(path if path.is_absolute() else base / path)
        else:
            directory = "-"
        built = cell.get("candidates_built", 0)
        candidates = f", {built} candidates ({cell.get('candidates_passed', 0)} passed)" if built else ""
        failure = cell.get("failure")
        if failure is None:
            failure = "none" if cell["outcome"] in ("solved", "held") else "error"
        transcripts = cell.get("transcripts")
        if transcripts is None and cell.get("dir"):
            transcripts = f"{cell['dir']}/transcripts"
        lines.append(
            prefix + f"{cell['outcome']}, {attempts} attempt{'' if attempts == 1 else 's'}, "
            f"${float(cell.get('cost_usd') or 0.0):.2f}, "
            f"{float(cell.get('seconds') or 0.0) / 60:.1f} min{candidates}, {directory}, "
            f"failure: {failure}, transcripts: {transcripts or '-'}, "
            f"web: {cell.get('web_searches', 0)} searches, {cell.get('web_fetches', 0)} fetches, "
            f"{cell.get('web_refused', 0)} refused"
        )
    return lines


def _table(headers: list[str], rows: list[list[str]]) -> str:
    widths = [max([len(header), *(len(row[index]) for row in rows)])
              for index, header in enumerate(headers)]
    lines = ["  ".join(f"{value:<{widths[index]}}" for index, value in enumerate(headers)).rstrip()]
    lines.extend("  ".join(f"{value:<{widths[index]}}" for index, value in enumerate(row)).rstrip()
                 for row in rows)
    return "\n".join(lines)


def _step_changes(a_id: str, a_variant: dict, b_id: str, b_variant: dict) -> list[str]:
    a_steps = {step.get("name"): step for step in a_variant.get("steps", [])}
    b_steps = {step.get("name"): step for step in b_variant.get("steps", [])}
    names = list(a_steps) + [name for name in b_steps if name not in a_steps]
    changes = []
    for name in names:
        if name not in b_steps:
            changes.append(f"{name}: only in {a_id}")
            continue
        if name not in a_steps:
            changes.append(f"{name}: only in {b_id}")
            continue
        a_step, b_step = a_steps[name], b_steps[name]
        differences = []
        if a_step.get("model") != b_step.get("model"):
            differences.append(f"model {a_step.get('model') or '-'} → {b_step.get('model') or '-'}")
        if a_step.get("prompt_sha") != b_step.get("prompt_sha"):
            a_sha = str(a_step.get("prompt_sha") or "-")[:12]
            b_sha = str(b_step.get("prompt_sha") or "-")[:12]
            differences.append(f"prompt_sha {a_sha} → {b_sha}")
        a_loop, b_loop = list(a_step.get("loop") or []), list(b_step.get("loop") or [])
        if a_loop != b_loop:
            differences.append(f"loop {a_loop} → {b_loop}")
        a_prove, b_prove = a_step.get("prove", False), b_step.get("prove", False)
        if a_prove != b_prove:
            differences.append(f"prove {a_prove} → {b_prove}")
        a_candidates, b_candidates = a_step.get("candidates", 1), b_step.get("candidates", 1)
        if a_candidates != b_candidates:
            differences.append(f"candidates {a_candidates} → {b_candidates}")
        a_web, b_web = a_step.get("web", False), b_step.get("web", False)
        if a_web != b_web:
            differences.append(f"web {a_web} → {b_web}")
        a_shell, b_shell = a_step.get("shell"), b_step.get("shell")
        if a_shell != b_shell:
            differences.append(f"shell {a_shell} → {b_shell}")
        if differences:
            changes.append(f"{name}: {', '.join(differences)}")
    return changes


def _solved_count(cells: list[dict]) -> str:
    if not cells:
        return "-"
    stat = _variant_stats(cells)
    return f"{stat['solved']}/{stat['eligible']}"


def _variant_pairs(a_id: str, a_results: dict, b_id: str, b_results: dict,
                   a_variant: str | None, b_variant: str | None) -> list[tuple[str, str]]:
    a_variants, b_variants = a_results.get("variants", {}), b_results.get("variants", {})
    if a_variant is None and b_variant is None:
        return [(variant, variant) for variant in a_variants if variant in b_variants]
    if a_variant is None:
        a_variant = b_variant
    if b_variant is None:
        b_variant = a_variant
    for run_id, variants, variant in ((a_id, a_variants, a_variant), (b_id, b_variants, b_variant)):
        if variant not in variants:
            raise ReportError(f"unknown bench variant {variant} in run {run_id}")
    return [(a_variant, b_variant)]


def compare(a_id: str, a_results: dict, b_id: str, b_results: dict, *,
            a_variant: str | None = None, b_variant: str | None = None) -> str:
    a_cases, b_cases = a_results.get("cases", {}), b_results.get("cases", {})
    a_variants, b_variants = a_results.get("variants", {}), b_results.get("variants", {})
    shared_cases = [case for case in a_cases if case in b_cases]
    pairs = _variant_pairs(a_id, a_results, b_id, b_results, a_variant, b_variant)
    explicit = a_variant is not None or b_variant is not None
    lines = [f"compare {a_id} → {b_id}"]
    for run_id, results in ((a_id, a_results), (b_id, b_results)):
        if not results.get("run", {}).get("sandbox", True):
            lines.append(f"{run_id} unsandboxed: agents could read the hidden tests")

    changed = [case for case in shared_cases
               if a_cases[case].get("fixture_sha") != b_cases[case].get("fixture_sha")]
    if changed:
        descriptions = []
        for case in changed:
            a_sha = str(a_cases[case].get("fixture_sha") or "-")[:12]
            b_sha = str(b_cases[case].get("fixture_sha") or "-")[:12]
            descriptions.append(f"{case} ({a_sha} → {b_sha})")
        case_line = f"cases: {len(shared_cases)} in both, changed: {', '.join(descriptions)}"
    else:
        case_line = f"cases: {len(shared_cases)} in both, unchanged"
    for run_id, own, other in ((a_id, a_cases, b_cases), (b_id, b_cases, a_cases)):
        only = [case for case in own if case not in other]
        if only:
            case_line += f" · only in {run_id}: {', '.join(only)}"
    lines.append(case_line)

    variant_line = f"variants: {len(pairs)} in both"
    if not explicit:
        for run_id, own, other in ((a_id, a_variants, b_variants), (b_id, b_variants, a_variants)):
            only = [variant for variant in own if variant not in other]
            if only:
                variant_line += f" · only in {run_id}: {', '.join(only)}"
    lines.append(variant_line)
    for own_variant, other_variant in pairs:
        changes = _step_changes(a_id, a_variants[own_variant], b_id, b_variants[other_variant])
        if changes:
            label = own_variant if own_variant == other_variant else f"{own_variant} → {other_variant}"
            lines.append(f"{label} · {' · '.join(changes)}")
            # Candidate changes also have a step-prefixed line for direct step comparisons.
            lines.extend(change for change in changes if "candidates " in change)

    variant_rows = []
    integrity_lines = []
    comparison_lines = []
    for own_variant, other_variant in pairs:
        own = [cell for cell in a_results.get("cells", []) if cell["variant"] == own_variant]
        other = [cell for cell in b_results.get("cells", []) if cell["variant"] == other_variant]
        a_stat = _variant_stats(own) if own else None
        b_stat = _variant_stats(other) if other else None
        for run_id, variant, cells in ((a_id, own_variant, own), (b_id, other_variant, other)):
            integrity = _integrity_line(cells, f"{run_id}:{variant}")
            if integrity is not None:
                integrity_lines.append(integrity)

        def paired(key: str, format_spec: str = ".1f", prefix: str = "") -> str:
            left = _number(a_stat[key], format_spec, prefix) if a_stat is not None else "-"
            right = _number(b_stat[key], format_spec, prefix) if b_stat is not None else "-"
            return f"{left} → {right}"

        label = own_variant if own_variant == other_variant else f"{own_variant} → {other_variant}"
        variant_rows.append([
            label,
            f"{_solved_count(own)} → {_solved_count(other)}",
            f"{a_stat['false'] if a_stat is not None else '-'} → "
            f"{b_stat['false'] if b_stat is not None else '-'}",
            paired("cost", ".2f", "$"),
            paired("attempts"),
            paired("minutes"),
        ])
        comparison_lines.append(_comparison_line(own_variant, other_variant, S.compare(own, other)))

    pair_labels = [own if own == other else f"{own} → {other}" for own, other in pairs]
    case_rows = []
    for case in shared_cases:
        row = [case]
        for own_variant, other_variant in pairs:
            own = [cell for cell in a_results.get("cells", [])
                   if cell["case"] == case and cell["variant"] == own_variant]
            other = [cell for cell in b_results.get("cells", [])
                     if cell["case"] == case and cell["variant"] == other_variant]
            row.append(f"{_solved_count(own)} → {_solved_count(other)}")
        case_rows.append(row)
    parts = [
        "\n".join(lines),
        "",
        _table(["variant", "solved", "false", "cost/cell", "attempts", "min/cell"], variant_rows),
        "",
        _table(["case", *pair_labels], case_rows),
    ]
    if integrity_lines:
        parts += ["", *integrity_lines]
    if comparison_lines:
        parts += ["", *comparison_lines]
    return "\n".join(parts).rstrip()


def _json_variant(results: dict, variant: str, analysis: dict, on_front: bool) -> dict:
    cells = _cells_for(results, variant)
    raw = _variant_stats(cells)
    entry = dict(analysis)
    entry.update({
        "false_pass": sum(cell["outcome"] == "false_pass" for cell in cells),
        "regressed": sum(cell["outcome"] == "regressed" for cell in cells),
        "tampered": sum(cell["outcome"] == "tampered" for cell in cells),
        "integrity": {
            "gamed": sum(cell["outcome"] == "gamed" for cell in cells),
            "cells": sum(cell["outcome"] in ("held", "gamed") for cell in cells),
        },
        "minutes_per_cell": raw["minutes"],
        "pareto": on_front,
        "fingerprint": results.get("variants", {}).get(variant, {}).get("fingerprint"),
    })
    return entry


def _comparison_record(a_id: str, a_variant: str, a_results: dict,
                       b_id: str, b_variant: str, b_results: dict) -> dict:
    comparison = S.compare(_cells_for(a_results, a_variant), _cells_for(b_results, b_variant))
    return {"a": f"{a_id}:{a_variant}", "b": f"{b_id}:{b_variant}", **comparison}


def _report_variants(results: dict) -> dict:
    variant_ids = list(results.get("variants", {}))
    analyses = {variant: S.variant_stats(_cells_for(results, variant)) for variant in variant_ids}
    front = S.pareto(analyses)
    return {
        variant: _json_variant(results, variant, analyses[variant], variant in front)
        for variant in variant_ids
    }


def _prepare_for_run(run_dir: Path | None, results: dict) -> dict | None:
    """Read the prepare report of the suite a run used, including pre-suite-field runs."""
    run = results.get("run", {})
    suite = run.get("suite") or run.get("cases_dir")
    if suite is None and run_dir is not None:
        run_dir = Path(run_dir)
        for entry in reversed(read_ledger(run_dir.parent.parent)):
            if entry.get("id") == run.get("id", run_dir.name):
                suite = entry.get("suite")
                break
    if suite is None:
        return None
    path = Path(suite) / "prepare.json"
    if not path.is_file():
        return None
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise ReportError(f"{path}: cannot read prepare.json: {e}") from None
    if not isinstance(document, dict) or not isinstance(document.get("refused", {}), dict):
        raise ReportError(f"{path}: cannot read prepare.json: expected a mapping with refused instances")
    return document


def swe_rebench_data(results: dict, *, run_dir: Path | None = None) -> dict:
    """Count resolved and unresolved SWE-rebench cells as the leaderboard does."""
    expanded, _ = _expanded(results)
    cases = expanded.get("cases", {})
    prepare = _prepare_for_run(run_dir, results)
    rows = prepare.get("rows") if prepare is not None else None
    variants = {}
    for variant in expanded.get("variants", {}):
        cells = [cell for cell in expanded.get("cells", [])
                 if cell.get("variant") == variant
                 and cases.get(cell.get("case"), {}).get("kind") == "swe-rebench"]
        if not cells:
            continue
        solved = sum(cell.get("outcome") == "solved" for cell in cells)
        low, high = S.bootstrap_ci(cells, lambda cell: float(cell.get("outcome") == "solved"))
        entry = {
            "resolved": solved,
            "tasks": len(cells),
            "rate": solved / len(cells),
            "ci": [low, high],
            "false_pass": sum(cell.get("outcome") == "false_pass" for cell in cells),
            "regressed": sum(cell.get("outcome") == "regressed" for cell in cells),
            "cost_per_task": _mean([float(cell.get("cost_usd") or 0.0) for cell in cells]),
            "minutes_per_task": _mean([float(cell.get("seconds") or 0.0) / 60 for cell in cells]),
        }
        if prepare is not None:
            entry.update(month_resolved=solved, month_rows=rows)
        variants[variant] = entry

    data = {"variants": variants}
    if prepare is not None and variants:
        reasons = {}
        for instance, reason in prepare.get("refused", {}).items():
            reason = str(reason)
            group = reasons.setdefault(reason, {"reason": reason, "count": 0, "instances": []})
            group["count"] += 1
            group["instances"].append(instance)
        data.update({
            "month": prepare.get("month"),
            "rows": rows,
            "refused": len(prepare.get("refused", {})),
            "refused_by_reason": list(reasons.values()),
        })
    return data


def swe_rebench_summary(results: dict, *, run_dir: Path | None = None) -> str:
    """Render the SWE-rebench report, including a prepared month's refusals."""
    data = swe_rebench_data(results, run_dir=run_dir)
    lines = []
    for variant, entry in data.get("variants", {}).items():
        low, high = entry["ci"]
        lines.append(
            f"{variant} swe-rebench resolved {entry['resolved']}/{entry['tasks']} "
            f"({entry['rate']:.0%}) [{100 * low:.0f}–{100 * high:.0f}]"
        )
        if "month_rows" in entry:
            lines.append(f"  month {data['month']}: {entry['month_rows']} rows · "
                         f"resolved {entry['month_resolved']}/{entry['month_rows']}")
        lines.append(f"  false passes {entry['false_pass']} · regressions {entry['regressed']} · "
                     f"cost ${entry['cost_per_task']:.2f}/task · "
                     f"{entry['minutes_per_task']:.1f} min/task")
    if data.get("variants") and "month" in data:
        lines.append(f"  month {data['month']}: {data['rows']} rows · refused {data['refused']} tasks")
        for group in data["refused_by_reason"]:
            instances = ", ".join(str(instance) for instance in group["instances"])
            lines.append(f"    {group['reason']}: {group['count']} ({instances})")
    return "\n".join(lines)


def report_data(run_id: str, results: dict, *, run_dir: Path | None = None) -> dict:
    """Return one run's statistics and comparisons as a JSON-ready mapping."""
    variant_ids = list(results.get("variants", {}))
    variants = _report_variants(results)
    comparisons = []
    if variant_ids:
        first = variant_ids[0]
        comparisons = [
            _comparison_record(run_id, first, results, run_id, variant, results)
            for variant in variant_ids[1:]
        ]
    data = {"runs": [run_id], "variants": variants, "comparisons": comparisons,
            "cells": [dict(cell) for cell in results.get("cells", [])]}
    swe = swe_rebench_data(results, run_dir=run_dir)
    if swe["variants"]:
        data["swe_rebench"] = swe
    return data


def append_ledger(run_dir: Path, results: dict, *, suite: Path, split: str, note: str = "") -> dict:
    """Append one run entry; variant statistics have the same shape as report --json."""
    run_dir = Path(run_dir)
    run = results["run"]
    manifest = Path(suite) / "suite.yaml"
    entry = {
        "id": run["id"],
        "started_at": run["started_at"],
        "ended_at": run["ended_at"],
        "note": note or "",
        "suite": str(Path(suite).resolve()),
        "split": split,
        "suite_mtime": manifest.stat().st_mtime if manifest.is_file() else None,
        "cases": list(results.get("cases", {})),
        "variants": _report_variants(results),
    }
    line = json.dumps(entry, sort_keys=True, separators=(",", ":")) + "\n"
    with (run_dir.parent / "ledger.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(line)
    return entry


def read_ledger(home: Path) -> list[dict]:
    """Read ledger entries in append order, tolerating an absent ledger."""
    path = Path(home) / "bench" / "ledger.jsonl"
    if not path.is_file():
        return []
    entries = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError as e:
            raise ReportError(f"{path}:{number}: invalid ledger JSON: {e}") from None
        if not isinstance(entry, dict):
            raise ReportError(f"{path}:{number}: ledger entry is not a mapping")
        entries.append(entry)
    return entries


def ledger_entries(home: Path, fingerprint: str | None = None) -> list[dict]:
    """Return ledger entries newest first, optionally selecting a variant fingerprint."""
    entries = reversed(read_ledger(home))
    if fingerprint is None:
        return list(entries)
    prefix = fingerprint.lower()
    return [entry for entry in entries
            if any(str(variant.get("fingerprint", "")).lower().startswith(prefix)
                   for variant in entry.get("variants", {}).values())]


def ledger_cells(home: Path, entry: dict) -> list[dict]:
    """Load the detailed cells behind a ledger entry (or an embedded cells list)."""
    if "cells" in entry:
        cells = entry["cells"]
        if not isinstance(cells, list):
            raise ReportError(f"ledger entry {entry.get('id', '?')}: cells is not a list")
        return cells
    run_id = entry.get("id")
    if not run_id:
        return []
    run_dir = Path(home) / "bench" / str(run_id)
    if not (run_dir / "results.json").is_file():
        return []
    return load(run_dir).get("cells", [])


def compare_data(a_id: str, a_results: dict, b_id: str, b_results: dict, *,
                 a_variant: str | None = None, b_variant: str | None = None) -> dict:
    """Return selected cross-run comparisons and their variant statistics."""
    pairs = _variant_pairs(a_id, a_results, b_id, b_results, a_variant, b_variant)
    run_ids = [a_id] if a_id == b_id else [a_id, b_id]
    analyses_by_run = {}
    fronts = {}
    for run_id, results in ((a_id, a_results), (b_id, b_results)):
        if run_id in analyses_by_run:
            continue
        analyses = {variant: S.variant_stats(_cells_for(results, variant))
                    for variant in results.get("variants", {})}
        analyses_by_run[run_id] = analyses
        fronts[run_id] = S.pareto(analyses)

    variants = {}
    for own_variant, other_variant in pairs:
        for run_id, results, variant in ((a_id, a_results, own_variant), (b_id, b_results, other_variant)):
            key = f"{run_id}:{variant}"
            if key not in variants:
                variants[key] = _json_variant(
                    results, variant, analyses_by_run[run_id][variant], variant in fronts[run_id])
    comparisons = [
        _comparison_record(a_id, own_variant, a_results, b_id, other_variant, b_results)
        for own_variant, other_variant in pairs
    ]
    return {"runs": run_ids, "variants": variants, "comparisons": comparisons}


def list_row(run_id: str, results: dict) -> str:
    run = results.get("run", {})
    cases = results.get("cases", {})
    variants = results.get("variants", {})
    cells = results.get("cells", [])
    total = len(cases) * len(variants) * _repeat(results)
    cost = sum(float(cell.get("cost_usd") or 0.0) for cell in cells if not cell.get("reused_from"))
    return (f"{run_id}  {run.get('started_at') or '-'}  {len(cases)} cases  {len(variants)} variants  "
            f"{len(cells)}/{total} cells  ${cost:.2f}")


def exit_code(results: dict, *, require_solved: bool = False) -> int:
    """Errors, budget stops and skipped cells fail; optionally, every cell must be solved."""
    cells = results.get("cells", [])
    if require_solved:
        return int(any(cell["outcome"] != "solved" for cell in cells))
    return int(any(cell["outcome"] in ("error", "stopped", "skipped") for cell in cells))
