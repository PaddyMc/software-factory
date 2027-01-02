"""Portable, read-only role evidence for agent-loop bench runs.

The ordinary bench result remains unchanged. This reader joins its resolved variant
settings to the role rows left in each closed cell database, without exporting the
reports, transcripts or other agent content stored beside those rows.
"""

from __future__ import annotations

import datetime as dt
import sqlite3
from pathlib import Path

from ..db import open_db
from . import report


SCHEMA_VERSION = 1

# Local paths are useful to the bench UI, but not in a portable evidence record.
_PRIVATE_CELL_FIELDS = {
    "dir", "transcripts", "transcript", "report", "prompt", "prompts",
    "patch", "patches", "credentials", "reasoning",
}

# Explicit columns keep private run content out of the exported rows. Aliases also
# let databases from before a column was added read as unknown instead of failing.
_RUN_COLUMNS = {
    "id": "id",
    "role": "role",
    "attempt": "attempt",
    "model": "model",
    "started_at": "started_at",
    "ended_at": "ended_at",
    "outcome": "outcome",
    "calls": "steps",
    "tokens_in": "tokens_in",
    "tokens_out": "tokens_out",
    "cost_usd": "cost_usd",
    "flow": "flow",
    "step": "step",
}


def _timestamp(value: object) -> dt.datetime | None:
    if not value:
        return None
    text = str(value)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed.replace(tzinfo=dt.timezone.utc) if parsed.tzinfo is None else parsed


def _elapsed(row: dict) -> float | None:
    started, ended = _timestamp(row.get("started_at")), _timestamp(row.get("ended_at"))
    if started is None or ended is None:
        return None
    seconds = (ended - started).total_seconds()
    return seconds if seconds >= 0 else None


def _database_rows(directory: Path) -> list[dict]:
    """Read only aggregate run fields; never open a cell database for writing."""
    db = open_db(directory, readonly=True)
    try:
        columns = {row["name"] for row in db.conn.execute("PRAGMA table_info(runs)")}
        selected = []
        for alias, source in _RUN_COLUMNS.items():
            if source in columns:
                selected.append(f'"{source}" AS "{alias}"')
            elif alias == "id":
                selected.append('rowid AS "id"')
            else:
                selected.append(f'NULL AS "{alias}"')
        rows = db.conn.execute(
            f"SELECT {', '.join(selected)} FROM runs ORDER BY id"
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        db.close()


def _cell_directory(run_dir: Path, cell: dict) -> Path | None:
    relative = cell.get("dir")
    if not relative:
        return None
    base = run_dir
    if cell.get("reused_from"):
        base = run_dir.parent / str(cell["reused_from"])
    directory = Path(str(relative))
    return directory if directory.is_absolute() else base / directory


def _resolved_attribution(results: dict, cell: dict) -> tuple[dict, str | None, list[str]]:
    variant_id = cell.get("variant")
    variant = results.get("variants", {}).get(variant_id)
    if not isinstance(variant, dict):
        return {}, None, [f"variant {variant_id}: resolved settings are missing; model attribution is unknown"]
    steps = variant.get("steps")
    if not isinstance(steps, list):
        return {}, variant.get("flow"), [
            f"variant {variant_id}: resolved steps are missing; model attribution is unknown"
        ]
    resolved = {}
    warnings = []
    for step in steps:
        if not isinstance(step, dict) or not step.get("name"):
            warnings.append(f"variant {variant_id}: a resolved step has no name")
            continue
        name = step["name"]
        if name in resolved:
            warnings.append(f"variant {variant_id}: step {name} has conflicting resolved entries")
        resolved[name] = step.get("model")
    return resolved, variant.get("flow"), warnings


def _attribution_warnings(row: dict, resolved: dict, flow: str | None) -> list[str]:
    step, attempt = row.get("step"), row.get("attempt")
    label = f"{step or 'unknown step'} attempt {attempt if attempt is not None else 'unknown'}"
    warnings = []
    if flow and row.get("flow") and row["flow"] != flow:
        warnings.append(f"{label}: recorded flow {row['flow']} conflicts with resolved flow {flow}")

    # Gates are deliberately absent from variant_steps: they have no model call.
    if step == "gates":
        return warnings
    if step not in resolved:
        warnings.append(f"{label}: resolved step settings are missing; model attribution is unknown")
        return warnings
    expected, recorded = resolved[step], row.get("model")
    if expected is None:
        warnings.append(f"{label}: resolved model is unknown; recorded model is {recorded or 'unknown'}")
    elif recorded is None:
        warnings.append(f"{label}: recorded model is unknown; resolved model is {expected}")
    elif recorded != expected:
        warnings.append(f"{label}: recorded model {recorded} conflicts with resolved model {expected}")
    return warnings


def _sum_known(values: list, *, floating: bool = False):
    if any(value is None for value in values):
        return None
    return sum(values, 0.0 if floating else 0)


def _role_evidence(rows: list[dict], results: dict, cell: dict) -> tuple[list[dict], list[str]]:
    resolved, flow, warnings = _resolved_attribution(results, cell)
    entries = []
    for row in rows:
        # Pre-flow databases still have a useful role name, which is their best step label.
        step = row.get("step") or row.get("role")
        row["step"] = step
        entry = {
            "step": step,
            "role": row.get("role"),
            "model": row.get("model"),
            "attempt": row.get("attempt"),
            "outcome": row.get("outcome"),
            "seconds": _elapsed(row),
            "calls": row.get("calls"),
            "tokens_in": row.get("tokens_in"),
            "tokens_out": row.get("tokens_out"),
            "cost_usd": row.get("cost_usd"),
        }
        if entry["seconds"] is None:
            warnings.append(f"{step or 'unknown step'} attempt {entry['attempt']}: elapsed seconds are unknown")
        warnings.extend(_attribution_warnings(row, resolved, flow))
        entries.append(entry)
    return entries, warnings


def _step_totals(role_runs: list[dict]) -> dict:
    grouped = {}
    for run in role_runs:
        grouped.setdefault(run["step"], []).append(run)
    return {
        step: {
            "seconds": _sum_known([run["seconds"] for run in runs], floating=True),
            "calls": _sum_known([run["calls"] for run in runs]),
            "cost_usd": _sum_known([run["cost_usd"] for run in runs], floating=True),
            "times": len(runs),
        }
        for step, runs in grouped.items()
    }


def _read_cell(run_dir: Path, results: dict, cell: dict) -> dict:
    portable = {key: value for key, value in cell.items() if key not in _PRIVATE_CELL_FIELDS}
    for field in ("variant", "case", "repeat", "outcome", "seconds", "attempts", "cost_usd"):
        portable.setdefault(field, None)
    portable.update(role_runs=None, step_totals=None, role_seconds=None,
                    unmeasured_seconds=None, warnings=[])

    directory = _cell_directory(run_dir, cell)
    if directory is None:
        portable["warnings"].append("cell directory is missing; role evidence is unknown")
        return portable
    if not (directory / "factory.db").is_file():
        portable["warnings"].append("cell database is missing; role evidence is unknown")
        return portable
    try:
        rows = _database_rows(directory)
    except (OSError, sqlite3.Error, TypeError, ValueError):
        portable["warnings"].append("cell database is unreadable; role evidence is unknown")
        return portable
    if not rows:
        portable["warnings"].append("cell database has no role runs; role evidence is unknown")
        return portable

    role_runs, warnings = _role_evidence(rows, results, cell)
    role_seconds = _sum_known([run["seconds"] for run in role_runs], floating=True)
    portable["role_runs"] = role_runs
    portable["step_totals"] = _step_totals(role_runs)
    portable["role_seconds"] = role_seconds
    portable["warnings"].extend(warnings)
    if portable["seconds"] is not None and role_seconds is not None:
        portable["unmeasured_seconds"] = float(portable["seconds"]) - role_seconds
    return portable


def read(run_dir: Path) -> dict:
    """Return sanitized evidence for one saved bench run without changing its cells."""
    run_dir = Path(run_dir).resolve()
    results = report.load(run_dir)
    return {
        "version": SCHEMA_VERSION,
        "run": results.get("run", {}),
        "variants": results.get("variants", {}),
        "cases": results.get("cases", {}),
        "cells": [_read_cell(run_dir, results, cell) for cell in results.get("cells", [])],
    }
