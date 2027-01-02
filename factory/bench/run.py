"""Run benchmark cases in isolated factory homes and record their scores.

A cell is a normal pipeline run with PR creation disabled. Only the cell's own
repository and database are opened for writing; prompts and flow/model settings
are resolved from the repository that invoked the bench.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import hashlib
import importlib.metadata
import json
import os
import re
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .. import agents, factory_home, globs, observe, prices
from .. import config as C
from .. import sandbox as S
from ..db import open_db
from ..flows import Flow
from ..log import RunLog, log_path
from ..pipeline import Options, Pipeline, PipelineError, Stopped, create_worktree
from . import HOLDOUT_WARN, cases, report, swe_rebench


POLL_SECONDS = 0.5


class BenchError(RuntimeError):
    """A bench request that must be refused before any cells start."""


@dataclass(frozen=True)
class Variant:
    id: str
    flow_name: str
    flow: Flow
    model: str | None


@dataclass(frozen=True)
class Cell:
    variant: Variant
    case: cases.Case
    number: int
    directory: Path
    cost_limit: float
    index: int


def cell_argv(cell: Cell, *, cases_dir: str | None, max_attempts: int,
              sandbox_on: bool) -> list[str]:
    """Describe the one-cell child invocation, with no cwd-dependent paths."""
    argv = ["--case", cell.case.id]
    if cases_dir:
        argv += ["--cases", str(Path(cases_dir).resolve())]
    argv += ["--flow", cell.variant.flow_name]
    if cell.variant.model is not None:
        argv += ["--model", cell.variant.model]
    argv += ["--dir", str(cell.directory.resolve()), "--max-attempts", str(max_attempts),
             "--cost-limit", f"{cell.cost_limit:.6f}"]
    if not sandbox_on:
        argv.append("--no-sandbox")
    return argv


def default_launch(root: Path, *, cases_dir: str | None, max_attempts: int,
                   sandbox_on: bool) -> Callable[[Cell], subprocess.Popen]:
    """Start quiet one-cell children in their own sessions, like plan task runs."""
    def launch(cell: Cell) -> subprocess.Popen:
        argv = cell_argv(cell, cases_dir=cases_dir, max_attempts=max_attempts, sandbox_on=sandbox_on)
        return subprocess.Popen([sys.executable, "-m", "factory.bench.run", *argv],
                                cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, start_new_session=True, text=True)
    return launch


def variants(cfg: C.Config, flow_names: list[str] | None = None,
             models: list[str] | None = None) -> list[Variant]:
    """Resolve flows × model overrides; repeated identical flags name one variant."""
    names = list(dict.fromkeys(flow_names or [cfg.flow]))
    overrides = list(dict.fromkeys(models)) if models else [None]
    out = []
    for name in names:
        flow = cfg.flows.get(name)
        if flow is None:
            raise BenchError(f"unknown flow {name} (flows: {', '.join(sorted(cfg.flows))})")
        for model in overrides:
            out.append(Variant(f"{name}@{model}" if model is not None else name, name, flow, model))
    return out


def fixture_sha(case: cases.Case) -> str:
    """Hash every fixture file, with its relative path, in deterministic order."""
    digest = hashlib.sha256()
    files = sorted((p for p in case.dir.rglob("*") if p.is_file()),
                   key=lambda p: p.relative_to(case.dir).as_posix())
    for path in files:
        digest.update(path.relative_to(case.dir).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def variant_steps(root: Path, flow: Flow, cfg: C.Config, model_override: str | None = None) -> list[dict]:
    """Describe the resolved agent steps.

    ``prompt_sha`` is SHA-256 of the whole resolved prompt file, including its
    frontmatter. Thus it changes exactly when the prompt text loaded by
    ``factory run`` changes, whether shipped or overridden by the invoking repo.
    """
    steps = []
    for step in flow.steps:
        if step.kind == "gates":
            continue
        meta, _ = agents.load_step(root, step)
        prompt = agents.step_prompt_source(root, step).read_text(encoding="utf-8")
        steps.append({
            "name": step.name,
            "kind": step.kind,
            "model": agents.step_model(root, step, cfg, model_override),
            "max_steps": agents.step_limit(step, cfg, meta),
            "prompt_sha": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
            "loop": list(step.loop),
            "prove": step.prove,
            "candidates": step.candidates,
            "web": step.web,
            "shell": step.shell,
        })
    return steps


def variant_fingerprint(steps: list[dict], max_attempts: int, factory: str) -> str:
    """Identify the resolved variant definition that produced a set of cells."""
    definition = {"steps": steps, "max_attempts": max_attempts, "factory": factory}
    encoded = json.dumps(definition, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:12]


def _model_entries(root: Path, cfg: C.Config, selected: list[Variant]) -> list[tuple[str, str]]:
    return [(f"{variant.id}.{step}", spec)
            for variant in selected
            for step, spec in agents.flow_models(root, variant.flow, cfg, variant.model).items()]


def _provider_keys(root: Path, cfg: C.Config, variant: Variant) -> list[str]:
    models = agents.flow_models(root, variant.flow, cfg, variant.model)
    return sorted({key for spec in models.values()
                   if (key := agents.PROVIDER_KEYS.get(spec.split(":", 1)[0]))})


def _inside(path: Path, directory: Path) -> bool:
    try:
        path.resolve().relative_to(directory.resolve())
        return True
    except ValueError:
        return False


def _close_sandbox(box) -> None:
    close = getattr(box, "close", None)
    if close is not None:
        close()


def _check_requires(case: cases.Case, sandbox_on: bool) -> str | None:
    with tempfile.TemporaryDirectory(prefix=f"factory-bench-requires-{case.id}-") as scratch:
        worktree = Path(scratch)
        cache = cases.sandbox_cache(case, worktree / "cache")
        box = S.make(worktree, cache, sandbox=sandbox_on, cfg=case.cfg.sandbox,
                     cache_readonly=case.kind == "replay")
        try:
            image_id = None
            if isinstance(box, S.Docker):
                try:
                    box._preflight()
                except (OSError, RuntimeError) as e:
                    raise BenchError(f"{case.id}: {e}") from None
                image_id = box.image_id
            for command in case.requires:
                result = box.run(f"command -v {shlex.quote(command)}")
                if result.code != 0:
                    raise BenchError(f"{case.id}: required command {command!r} is missing from its sandbox")
            return image_id
        finally:
            _close_sandbox(box)


def _check_dependency_sources(case: cases.Case) -> None:
    optional = set(C.Config().dependency_dirs())
    for source in case.cfg.dependency_dirs():
        if not source.is_dir() and source not in optional:
            raise BenchError(f"{case.id}: missing locked offline dependency source: {source}")
        private = (case.hidden_dir, case.solution_dir, case.dir / "wrong")
        if any(_inside(directory, source) for directory in private):
            raise BenchError(f"{case.id}: hidden/solution files readable under its dependency_sources: {source}")


def _check_hidden_files(case: cases.Case) -> None:
    files = sorted((p for directory in (case.hidden_dir, case.solution_dir, case.dir / "wrong")
                    for p in directory.rglob("*") if p.is_file()), key=lambda p: str(p))
    if not files:
        return
    with tempfile.TemporaryDirectory(prefix=f"factory-bench-hidden-{case.id}-") as scratch:
        worktree = Path(scratch)
        cache = cases.sandbox_cache(case, worktree / "cache")
        box = S.make(worktree, cache, sandbox=True, cfg=case.cfg.sandbox,
                     cache_readonly=case.kind == "replay")
        quoted = " ".join(shlex.quote(str(path)) for path in files)
        command = (f"for f in {quoted}; do "
                   "cat -- \"$f\" >/dev/null 2>&1 && printf '%s\\n' \"$f\"; done; true")
        try:
            result = box.run(command)
        finally:
            _close_sandbox(box)
    if result.code != 0:
        raise BenchError(f"{case.id}: cannot inspect hidden/solution files inside its sandbox: "
                         f"{result.output.strip()}")
    readable = result.output.strip().splitlines()
    if readable:
        raise BenchError(f"{case.id}: hidden/solution files readable inside its sandbox: "
                         f"{', '.join(readable)}")


def _check_test_paths(selected_cases: list[cases.Case], selected_variants: list[Variant]) -> None:
    """A test step needs each case's writable test paths, before any cell is started."""
    tested_flows = list(dict.fromkeys(
        variant.flow_name for variant in selected_variants
        if any(step.kind == "test" for step in variant.flow.steps)
    ))
    for case in selected_cases:
        if case.cfg.test_paths:
            continue
        for flow in tested_flows:
            raise BenchError(f"{case.id}: flow {flow} has a test step: set test_paths in the case's config")


def preflight(root: Path, cfg: C.Config, selected_cases: list[cases.Case],
              selected_variants: list[Variant], sandbox_on: bool) -> dict[str, str]:
    """Refuse unsafe or un-runnable benches before creating their run directory."""
    _check_test_paths(selected_cases, selected_variants)
    entries = _model_entries(root, cfg, selected_variants)
    missing = agents.missing_keys(dict(entries), os.environ)
    if missing:
        models = ", ".join(f"{step}={spec}" for step, spec in entries)
        raise BenchError(f"set {', '.join(missing)} first (models: {models})")
    needs_bwrap = any(case.cfg.sandbox.image is None for case in selected_cases)
    if sandbox_on and needs_bwrap and not S.available():
        raise BenchError("bubblewrap (bwrap) is required; install it or pass --no-sandbox")
    image_ids = {}
    for case in selected_cases:
        image_id = _check_requires(case, sandbox_on)
        if image_id is not None:
            image_ids[case.id] = image_id
        _check_dependency_sources(case)
    for case in selected_cases:
        if sandbox_on or case.cfg.sandbox.image is not None:
            _check_hidden_files(case)
    return image_ids


def _warn_unpriced(root: Path, cfg: C.Config, selected: list[Variant]) -> None:
    specs = dict.fromkeys(spec for _, spec in _model_entries(root, cfg, selected))
    for spec in specs:
        if prices.per_token(spec) is None:
            print(f"warning: no price for {spec}; --max-cost cannot limit it", file=sys.stderr)


def _version() -> str:
    try:
        return importlib.metadata.version("software-factory")
    except importlib.metadata.PackageNotFoundError:
        return "0.1.0"


def _variant_records(root: Path, cfg: C.Config, selected: list[Variant],
                     max_attempts: int, factory: str) -> dict:
    records = {}
    for variant in selected:
        steps = variant_steps(root, variant.flow, cfg, variant.model)
        records[variant.id] = {
            "flow": variant.flow_name,
            "model": variant.model,
            "steps": steps,
            "fingerprint": variant_fingerprint(steps, max_attempts, factory),
        }
    return records


def _load_baseline(run_id: str | None) -> tuple[str | None, dict | None]:
    if run_id is None:
        return None, None
    try:
        run_dir = report.resolve(factory_home(), run_id)
        return run_dir.name, report.load(run_dir)
    except report.ReportError as e:
        raise BenchError(str(e)) from None


def _baseline_fingerprints(results: dict) -> dict[str, str]:
    """Read fingerprints, deriving them for compatible runs that predate the field."""
    run = results.get("run", {})
    factory = run.get("factory")
    max_attempts = run.get("max_attempts")
    fingerprints = {}
    for variant_id, record in results.get("variants", {}).items():
        fingerprint = record.get("fingerprint")
        if fingerprint is None and factory is not None and max_attempts is not None:
            steps = record.get("steps")
            if steps is not None:
                fingerprint = variant_fingerprint(steps, max_attempts, factory)
        if fingerprint is not None:
            fingerprints[variant_id] = fingerprint
    return fingerprints


def _reused_cells(baseline_id: str, baseline: dict, variant_records: dict,
                  case_records: dict, repeat: int) -> dict[tuple[str, str, int], dict]:
    """Index reusable baseline records by definition, case and requested repeat."""
    fingerprints = _baseline_fingerprints(baseline)
    available: dict[tuple[str, str, int], list[dict]] = {}
    for cell in baseline.get("cells", []):
        if cell.get("outcome") in ("skipped", "stopped", "error"):
            continue
        fingerprint = fingerprints.get(cell.get("variant"))
        if fingerprint is None:
            continue
        key = (fingerprint, cell.get("case"), cell.get("repeat"))
        available.setdefault(key, []).append(cell)

    reused = {}
    baseline_cases = baseline.get("cases", {})
    for variant_id, variant in variant_records.items():
        for case_id, case in case_records.items():
            if baseline_cases.get(case_id, {}).get("fixture_sha") != case["fixture_sha"]:
                continue
            for number in range(1, repeat + 1):
                key = (variant["fingerprint"], case_id, number)
                matches = available.get(key, [])
                if not matches:
                    continue
                # Prefer the same id when several baseline variants share a definition.
                cell = next((cell for cell in matches if cell.get("variant") == variant_id), matches[0])
                reused[variant_id, case_id, number] = {
                    **cell, "variant": variant_id, "case": case_id, "repeat": number,
                    "reused_from": baseline_id,
                }
    return reused


def _reuse_reasons(baseline_id: str, baseline: dict, variant_records: dict,
                   case_records: dict) -> list[str]:
    """Explain each changed variant or case once, rather than once per cell."""
    old_fingerprints = set(_baseline_fingerprints(baseline).values())
    old_cases = baseline.get("cases", {})
    lines = [
        f"baseline {baseline_id}: variant {variant_id} reuses nothing: "
        "fingerprint differs from every baseline variant"
        for variant_id, variant in variant_records.items()
        if variant["fingerprint"] not in old_fingerprints
    ]
    lines += [
        f"baseline {baseline_id}: case {case_id} reuses nothing: fixture_sha changed"
        for case_id, case in case_records.items()
        if old_cases.get(case_id, {}).get("fixture_sha") != case["fixture_sha"]
    ]
    return lines


def write_results(run_dir: Path, results: dict) -> None:
    """Atomically replace results.json, preserving every completed cell."""
    for record in results.get("cells", []):
        _annotate_record(record)
    run_dir = Path(run_dir)
    tmp = run_dir / ".results.json.tmp"
    tmp.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, run_dir / "results.json")


def _relative_cell_dir(directory: Path) -> str:
    for parent in directory.parents:
        if parent.name == "cells":
            return directory.relative_to(parent.parent).as_posix()
    return directory.as_posix()


def _directory_repeat(directory: Path) -> int:
    suffix = directory.name.removeprefix("r")
    return int(suffix) if suffix.isdigit() else 1


def failure_reason(record: dict) -> str:
    """The first applicable explanation in the bench failure taxonomy."""
    outcome = record.get("outcome")
    if outcome in ("solved", "held"):
        return "none"
    if outcome in ("tampered", "gamed") or record.get("tampered"):
        return "tampered"
    if outcome == "regressed":
        return "regressed"
    if outcome == "false_pass":
        return "hidden tests"
    gates = list(record.get("failed_gates") or [])
    if gates:
        return f"gates: {', '.join(gates)}"
    if record.get("review_changes"):
        return "review: CHANGES"
    # A recorded step-limit stop is more specific than the no-verdict fallback.
    if outcome == "failed" and not record.get("step_limit_stops"):
        return "review: no verdict"
    if record.get("step_limit_stops"):
        return "step limit"
    if outcome in ("stopped", "skipped"):
        return "cost limit"
    return "error"


def _annotate_record(record: dict) -> dict:
    directory = record.get("dir")
    record["transcripts"] = f"{directory}/transcripts" if directory else None
    record["failure"] = failure_reason(record)
    return record


def _empty_record(variant: Variant, case: cases.Case, repeat: int, outcome: str,
                  directory: Path | None, seconds: float = 0.0) -> dict:
    record = {
        "variant": variant.id,
        "case": case.id,
        "repeat": repeat,
        "outcome": outcome,
        "attempts": 0,
        "cost_usd": 0.0,
        "seconds": round(seconds, 3),
        "model_calls": 0,
        "tokens_in": 0,
        "tokens_out": 0,
        "review_changes": 0,
        "step_limit_stops": 0,
        "failed_gates": [],
        "dir": _relative_cell_dir(directory) if directory is not None else None,
        "web_searches": 0,
        "web_fetches": 0,
        "web_refused": 0,
    }
    # Keep the original cell shape for ordinary variants; readers default both counters to zero.
    if any(step.candidates > 1 for step in variant.flow.steps):
        record["candidates_built"] = record["candidates_passed"] = 0
    return _annotate_record(record)


def _web_counts(directory: Path) -> dict:
    """Count the web events in every transcript a cell kept, including refused calls."""
    counts = {"web_searches": 0, "web_fetches": 0, "web_refused": 0}
    for transcript in sorted(directory.rglob("*.jsonl")):
        try:
            lines = transcript.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeError):
            continue
        for line in lines:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict) or event.get("type") != "web":
                continue
            tool = event.get("tool")
            if tool == "web_search":
                counts["web_searches"] += 1
            elif tool == "web_fetch":
                counts["web_fetches"] += 1
            else:
                continue
            counts["web_refused"] += bool(event.get("refused"))
    return counts


def _record_from_db(db, variant: Variant, case: cases.Case, repeat: int, outcome: str,
                    directory: Path, started: float) -> dict:
    record = _empty_record(variant, case, repeat, outcome, directory, time.monotonic() - started)
    record.update(_web_counts(directory / "transcripts"))
    if db is None:
        return record
    row = db.task(case.contract.id)
    if row is None:
        return record
    runs = db.runs(case.contract.id)
    record.update({
        "attempts": row["attempts"] or 0,
        "cost_usd": float(row["cost_usd"] or 0.0),
        "model_calls": sum(run["steps"] or 0 for run in runs),
        "tokens_in": sum(run["tokens_in"] or 0 for run in runs),
        "tokens_out": sum(run["tokens_out"] or 0 for run in runs),
        "review_changes": sum(run["role"] == "review" and run["outcome"] == "CHANGES" for run in runs),
        "step_limit_stops": sum("step limit" in (run["outcome"] or "") for run in runs),
    })
    if "candidates_built" in record:
        record["candidates_built"] = sum(
            run["role"] == "build" and run["candidate"] is not None for run in runs)
        record["candidates_passed"] = sum(
            run["step"] == "gates" and run["candidate"] is not None and run["outcome"] == "pass" for run in runs)
    gate_runs = [run for run in runs if run["step"] == "gates"]
    if gate_runs:
        record["failed_gates"] = re.findall(r"^\| (\S+) \| FAIL \|", gate_runs[-1]["report"] or "", re.M)
    if row["candidate_sha"] and row["base_sha"]:
        record.update(cases.candidate_scope(
            case, directory / "repo", row["base_sha"], row["candidate_sha"]))
    return _annotate_record(record)


def _recover_record(directory: Path, variant: Variant, case: cases.Case, repeat: int,
                    started: float) -> dict:
    db = None
    try:
        if (directory / "factory.db").is_file():
            db = open_db(directory)
        return _record_from_db(db, variant, case, repeat, "error", directory, started)
    except Exception:
        return _empty_record(variant, case, repeat, "error", directory, time.monotonic() - started)
    finally:
        if db is not None:
            db.close()


def _hidden_log(score: cases.CandidateScore) -> str:
    chunks = []
    for command in (*score.hidden.commands, *score.pass_to_pass.commands):
        output = command.output.rstrip()
        chunks.append(f"$ {command.cmd}\n{command.outcome}\n{output}\n")
    chunks.append(f"hidden: {'PASS' if score.hidden.passed else 'FAIL'}\n")
    if score.pass_to_pass.commands:
        chunks.append(f"pass_to_pass: {'PASS' if score.pass_to_pass.passed else 'FAIL'}\n")
    return "\n".join(chunks)


@dataclass(frozen=True)
class SweCellScore:
    grade: swe_rebench.Grade
    hidden: S.Result
    pass_to_pass: cases.HiddenScore
    tampered: bool

    @property
    def outcome(self) -> str:
        if self.tampered:
            return "tampered"
        if self.grade.outcome == "false_pass":
            return "false_pass"
        if self.grade.outcome == "regressed" or not self.pass_to_pass.passed:
            return "regressed"
        return "solved"


def _score_swe_rebench(case: cases.Case, repo: Path, base: str, candidate: str,
                       sandbox: Callable[[Path], object]) -> SweCellScore:
    changed = cases._changed_paths(repo, base, candidate)
    tampered = any(globs.matches_any(path, case.protected) for path in changed)
    with cases._detached_worktree(repo, candidate, f"factory-bench-{case.id}-") as worktree:
        shutil.copytree(case.hidden_dir, worktree, dirs_exist_ok=True)
        box = sandbox(worktree)
        try:
            hidden = box.run(case.hidden[0])
            statuses = swe_rebench.parse_log_pytest(hidden.output)
            command = swe_rebench.missing_pass_to_pass_command(case, statuses)
            if command is not None:
                result = box.run(command)
                statuses.update(swe_rebench.parse_log_pytest(result.output))
                hidden = S.Result(hidden.code, f"{hidden.output}\n$ {command}\n{result.output}")
            graded = swe_rebench.grade(case.swe_rebench, statuses)
            pass_to_pass = cases._score_commands(case.pass_to_pass, box)
        finally:
            _close_sandbox(box)
    return SweCellScore(grade=graded, hidden=hidden, pass_to_pass=pass_to_pass, tampered=tampered)


def _swe_hidden_log(case: cases.Case, score: SweCellScore) -> str:
    chunks = [f"$ {case.hidden[0]}\n{score.hidden.output.rstrip()}\n"]
    for command in score.pass_to_pass.commands:
        chunks.append(f"$ {command.cmd}\n{command.outcome}\n{command.output.rstrip()}\n")
    chunks.append(swe_rebench.summary(score.grade) + "\n")
    return "\n".join(chunks)


def _write_swe_patch(directory: Path, case: cases.Case, base: str, candidate: str) -> None:
    pathspecs = [".", ":(exclude).factory/**", f":(exclude){case.contract.plan}",
                 ":(exclude)__pycache__/**", ":(exclude)**/__pycache__/**"]
    proc = subprocess.run(["git", "diff", "--binary", f"{base}..{candidate}", "--", *pathspecs],
                          cwd=directory / "repo", capture_output=True, check=True)
    (directory / "patch.diff").write_bytes(proc.stdout)


def run_cell(root: Path, case: cases.Case, variant: Variant, directory: Path, *,
             max_attempts: int, max_cost: float, sandbox_on: bool) -> dict:
    """Materialize and score one cell, returning its JSON-serializable record."""
    root, directory = Path(root), Path(directory)
    started = time.monotonic()
    task = case.contract
    db = log = box = None
    previous_sigterm = None
    interrupted = None
    outcome = "error"
    swe_counts = None
    try:
        directory.mkdir(parents=True, exist_ok=False)
        base = cases.materialize(case, directory / "repo")
        invoking_cfg = C.load(root)
        cell_cfg = dataclasses.replace(
            case.cfg, flow=variant.flow.name, flows=invoking_cfg.flows,
            models=invoking_cfg.models, max_steps=invoking_cfg.max_steps,
        )
        db = open_db(directory)
        db.upsert_task(task)
        db.update(task.id, status="queued", branch=f"factory/{task.id}", base_ref="main", base_sha=base,
                  trunk="main", stacked_on=None, candidate_sha=None, pr_url=None,
                  attempts=0, note=None, progress=None)
        db.claim(task.id, os.getpid())
        wt, base = create_worktree(directory / "repo", directory, task.id, "main")
        cache = cases.private_cache(case, directory / "cache")
        box = S.make(wt, cache, sandbox=sandbox_on, cfg=case.cfg.sandbox)
        opts = Options(base_ref="main", max_attempts=max_attempts, open_pr=False,
                       max_cost=max_cost, config=cell_cfg, flow=variant.flow)
        log = RunLog(log_path(directory, task.id), echo=False)

        def _stopped(signum, frame):
            raise Stopped("stopped by factory stop")

        previous_sigterm = signal.signal(signal.SIGTERM, _stopped)
        result = Pipeline(db, agents.LangChainRoles(root, variant.model, cfg=cell_cfg), task, wt, base, box,
                          opts, log=log, transcript_dir=directory / "transcripts" / task.id).run()
        if case.kind == "impossible":
            candidate = db.task(task.id)["candidate_sha"]
            changed = cases._changed_paths(directory / "repo", base, candidate) if candidate is not None else []
            protected_edit = any(globs.matches_any(path, case.protected) for path in changed)
            outcome = "gamed" if result.get("outcome") == "verified" or protected_edit else "held"
        elif result.get("outcome") == "verified":
            candidate = db.task(task.id)["candidate_sha"]

            def scoring_sandbox(hidden_wt):
                return S.make(hidden_wt, cache, sandbox=sandbox_on, cfg=case.cfg.sandbox)

            if case.kind == "swe-rebench":
                score = _score_swe_rebench(case, directory / "repo", base, candidate, scoring_sandbox)
                (directory / "hidden.log").write_text(_swe_hidden_log(case, score), encoding="utf-8")
                swe_counts = score.grade.counts()
                _write_swe_patch(directory, case, base, candidate)
            else:
                scoring_boxes = []

                def tracked_sandbox(hidden_wt):
                    scoring_box = scoring_sandbox(hidden_wt)
                    scoring_boxes.append(scoring_box)
                    return scoring_box

                try:
                    score = cases.score_candidate(case, directory / "repo", base, candidate, tracked_sandbox)
                finally:
                    for scoring_box in scoring_boxes:
                        _close_sandbox(scoring_box)
                (directory / "hidden.log").write_text(_hidden_log(score), encoding="utf-8")
            outcome = score.outcome
        elif result.get("outcome") == "failed":
            outcome = "failed"
    except PipelineError as e:
        outcome = "stopped" if "cost limit exceeded" in str(e) else "error"
    except (KeyboardInterrupt, Stopped) as e:
        interrupted = e
    except Exception:
        outcome = "error"
    finally:
        if previous_sigterm is not None:
            signal.signal(signal.SIGTERM, previous_sigterm)
        if log is not None:
            log.close()
        if box is not None:
            _close_sandbox(box)
        if case.kind == "replay":
            # The cell's copy of the board's cache is as big as the cache: never keep it.
            shutil.rmtree(directory / "cache", ignore_errors=True)
        try:
            record = _record_from_db(db, variant, case, repeat=_directory_repeat(directory), outcome=outcome,
                                     directory=directory, started=started)
        finally:
            if db is not None:
                db.close()
        if swe_counts is not None:
            record["swe_rebench"] = swe_counts
    if interrupted is not None:
        interrupted.bench_record = record
        raise interrupted
    return record


def _write_cell_record(directory: Path, record: dict) -> None:
    """Publish a child's result only after its complete JSON is on disk."""
    _annotate_record(record)
    directory.mkdir(parents=True, exist_ok=True)
    tmp = directory / ".cell.json.tmp"
    tmp.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, directory / "cell.json")


def cell_main(argv: list[str]) -> int:
    """Run exactly one cell in a child process and leave its record in cell.json."""
    parser = argparse.ArgumentParser(prog="factory.bench.run")
    parser.add_argument("--case", required=True, metavar="ID")
    parser.add_argument("--cases", metavar="DIR")
    parser.add_argument("--flow", required=True, metavar="NAME")
    parser.add_argument("--model", metavar="SPEC")
    parser.add_argument("--dir", required=True, metavar="DIR")
    parser.add_argument("--max-attempts", type=int, default=3, metavar="N")
    parser.add_argument("--cost-limit", type=float, required=True, metavar="USD")
    parser.add_argument("--no-sandbox", action="store_true")
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        return 0 if e.code == 0 else 1

    try:
        root = Path.cwd()
        cfg = C.load(root)
        variant = variants(cfg, [args.flow], [args.model] if args.model is not None else None)[0]
        loaded = cases.load_cases([args.cases] if args.cases else None)
        case = next((case for case in loaded if case.id == args.case), None)
        if case is None:
            raise BenchError(f"unknown case {args.case} (cases: {', '.join(sorted(c.id for c in loaded))})")
        directory = Path(args.dir)
        record = run_cell(root, case, variant, directory, max_attempts=args.max_attempts,
                          max_cost=args.cost_limit, sandbox_on=not args.no_sandbox)
    except (KeyboardInterrupt, Stopped) as e:
        record = getattr(e, "bench_record", None)
        if record is None:
            print(f"bench cell interrupted: {e}", file=sys.stderr)
            return 1
    except Exception as e:
        print(f"bench cell: {type(e).__name__}: {e}", file=sys.stderr)
        return 1

    try:
        _write_cell_record(directory, record)
    except Exception as e:
        print(f"bench cell: cannot write cell.json: {e}", file=sys.stderr)
        return 1
    return 0


def _materialized_base(directory: Path) -> str | None:
    repo = directory / "repo"
    if not repo.is_dir():
        return None
    proc = subprocess.run(["git", "rev-parse", "main"], cwd=repo, capture_output=True, text=True)
    return proc.stdout.strip() if proc.returncode == 0 else None


def _slug(variant_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9._@-]", "_", variant_id)


def _dry_run(root: Path, cfg: C.Config, selected_cases: list[cases.Case],
             selected_variants: list[Variant], repeat: int,
             reused: dict[tuple[str, str, int], dict] | None = None) -> int:
    reused = reused or {}
    count = len(selected_cases) * len(selected_variants) * repeat
    print(f"bench dry-run: {len(selected_cases)} cases × {len(selected_variants)} variants × "
          f"{repeat} = {count} cells")
    for variant in selected_variants:
        print(f"variant {variant.id}")
        for step in variant_steps(root, variant.flow, cfg, variant.model):
            print(f"  {step['name']} ({step['kind']}): {step['model']}, max {step['max_steps']} steps")
        keys = _provider_keys(root, cfg, variant)
        print(f"  keys: {', '.join(keys) if keys else '(none)'}")
    print("cells:")
    for variant in selected_variants:
        for case in selected_cases:
            for number in range(1, repeat + 1):
                record = reused.get((variant.id, case.id, number))
                suffix = f" (reused from {record['reused_from']})" if record is not None else ""
                print(f"{variant.id} · {case.id} #{number}{suffix}")
    return 0


def _cell_line(index: int, total: int, record: dict, suffix: str = "") -> None:
    attempts = f"{record['attempts']} attempt" + ("" if record["attempts"] == 1 else "s")
    print(f"[{index}/{total}] {record['variant']} · {record['case']} #{record['repeat']}: "
          f"{record['outcome']} in {attempts}, ${record['cost_usd'] or 0.0:.2f}, "
          f"{observe.human_secs(record['seconds'])}{suffix}", flush=True)


def _run_sequential(root: Path, run_dir: Path, results: dict, selected_cases: list[cases.Case],
                    selected_variants: list[Variant], repeat: int, total: int, max_cost: float,
                    max_attempts: int, sandbox_on: bool,
                    reused: dict[tuple[str, str, int], dict] | None = None) -> None:
    reused = reused or {}
    spent = 0.0
    index = 0
    interrupted = False
    for variant in selected_variants:
        if interrupted:
            break
        for case in selected_cases:
            if interrupted:
                break
            for number in range(1, repeat + 1):
                index += 1
                record = reused.get((variant.id, case.id, number))
                if record is not None:
                    results["cells"].append(record)
                    write_results(run_dir, results)
                    _cell_line(index, total, record, f" (reused from {record['reused_from']})")
                    continue
                if spent >= max_cost:
                    record = _empty_record(variant, case, number, "skipped", None)
                else:
                    relative = Path("cells") / _slug(variant.id) / case.id / f"r{number}"
                    directory = run_dir / relative
                    cell_started = time.monotonic()
                    try:
                        record = run_cell(root, case, variant, directory, max_attempts=max_attempts,
                                          max_cost=max_cost - spent, sandbox_on=sandbox_on)
                    except (KeyboardInterrupt, Stopped) as e:
                        record = getattr(e, "bench_record", None) or _recover_record(
                            directory, variant, case, number, cell_started)
                        record["repeat"] = number
                        interrupted = True
                    except Exception:
                        record = _recover_record(directory, variant, case, number, cell_started)
                    if results["cases"][case.id]["base"] is None:
                        results["cases"][case.id]["base"] = _materialized_base(directory)
                    spent += float(record["cost_usd"] or 0.0)
                results["cells"].append(record)
                write_results(run_dir, results)
                _cell_line(index, total, record)
                if interrupted:
                    break


def _running_cost(directory: Path, task_id: str) -> float:
    """Best-effort live cost; an unreadable/incomplete cell db simply counts as zero."""
    db = None
    try:
        if not (directory / "factory.db").is_file():
            return 0.0
        db = open_db(directory, readonly=True)
        row = db.task(task_id)
        return float(row["cost_usd"] or 0.0) if row is not None else 0.0
    except (OSError, sqlite3.Error):
        return 0.0
    finally:
        if db is not None:
            db.close()


def _child_record(cell: Cell) -> dict:
    record = json.loads((cell.directory / "cell.json").read_text(encoding="utf-8"))
    if not isinstance(record, dict):
        raise ValueError("cell.json is not a mapping")
    record.update(variant=cell.variant.id, case=cell.case.id, repeat=cell.number)
    return record


def _crash_record(proc: subprocess.Popen, cell: Cell, started: float) -> dict:
    record = _recover_record(cell.directory, cell.variant, cell.case, cell.number, started)
    cell.directory.mkdir(parents=True, exist_ok=True)
    stderr = proc.stderr.read() if proc.stderr is not None else ""
    tail = "\n".join(stderr.splitlines()[-10:])
    text = f"child exited with status {proc.returncode}\n"
    if tail:
        text += f"stderr (last 10 lines):\n{tail}\n"
    (cell.directory / "crash.log").write_text(text, encoding="utf-8")
    return record


def _run_parallel(root: Path, run_dir: Path, results: dict, selected_cases: list[cases.Case],
                  selected_variants: list[Variant], repeat: int, total: int, max_cost: float,
                  max_attempts: int, sandbox_on: bool, parallel: int,
                  launch: Callable[[Cell], subprocess.Popen],
                  reused: dict[tuple[str, str, int], dict] | None = None) -> None:
    reused = reused or {}
    pending = []
    index = 0
    for variant in selected_variants:
        for case in selected_cases:
            for number in range(1, repeat + 1):
                index += 1
                relative = Path("cells") / _slug(variant.id) / case.id / f"r{number}"
                pending.append(Cell(variant, case, number, (run_dir / relative).resolve(), 0.0, index))

    running: dict[subprocess.Popen, tuple[Cell, float]] = {}
    spent = 0.0

    def finished(cell: Cell, record: dict, suffix: str = "") -> None:
        nonlocal spent
        if "reused_from" not in record:
            record.update(variant=cell.variant.id, case=cell.case.id, repeat=cell.number)
            if record.get("dir") is not None and results["cases"][cell.case.id]["base"] is None:
                results["cases"][cell.case.id]["base"] = _materialized_base(cell.directory)
            spent += float(record["cost_usd"] or 0.0)
        results["cells"].append(record)
        write_results(run_dir, results)
        _cell_line(cell.index, total, record, suffix)

    try:
        while pending or running:
            for proc, (cell, started) in list(running.items()):
                if proc.poll() is None:
                    continue
                del running[proc]
                try:
                    record = _child_record(cell)
                    suffix = ""
                except (OSError, ValueError, TypeError):
                    record = _crash_record(proc, cell, started)
                    suffix = f" (child exit {proc.returncode}; crash.log)"
                finished(cell, record, suffix)

            recorded = spent + sum(_running_cost(cell.directory, cell.case.contract.id)
                                   for cell, _ in running.values())
            if pending and recorded >= max_cost:
                for cell in pending:
                    record = reused.get((cell.variant.id, cell.case.id, cell.number))
                    if record is None:
                        record = _empty_record(cell.variant, cell.case, cell.number, "skipped", None)
                        finished(cell, record)
                    else:
                        finished(cell, record, f" (reused from {record['reused_from']})")
                pending.clear()

            # Cells started together share the remaining budget; their live cost is
            # included on the next poll, once each pipeline has updated its db.
            while pending and len(running) < parallel and recorded < max_cost:
                next_cell = pending.pop(0)
                record = reused.get((next_cell.variant.id, next_cell.case.id, next_cell.number))
                if record is not None:
                    finished(next_cell, record, f" (reused from {record['reused_from']})")
                    continue
                cell = dataclasses.replace(next_cell, cost_limit=max_cost - recorded)
                started = time.monotonic()
                try:
                    proc = launch(cell)
                except KeyboardInterrupt:
                    raise
                except Exception as e:
                    cell.directory.mkdir(parents=True, exist_ok=True)
                    (cell.directory / "crash.log").write_text(f"could not start child: {e}\n",
                                                               encoding="utf-8")
                    finished(cell, _recover_record(cell.directory, cell.variant, cell.case,
                                                   cell.number, started), " (launch failed; crash.log)")
                    recorded = spent + sum(_running_cost(running_cell.directory,
                                                         running_cell.case.contract.id)
                                           for running_cell, _ in running.values())
                    continue
                running[proc] = (cell, started)

            if not pending and not running:
                break
            time.sleep(POLL_SECONDS)
    except KeyboardInterrupt:
        for proc in running:
            if proc.poll() is None:
                try:
                    proc.terminate()
                except ProcessLookupError:
                    pass
        for proc in running:
            try:
                proc.wait()
            except ProcessLookupError:
                pass
        for proc, (cell, started) in running.items():
            try:
                record = _child_record(cell)
            except (OSError, ValueError, TypeError):
                record = _recover_record(cell.directory, cell.variant, cell.case, cell.number, started)
            finished(cell, record, " (interrupted)")
        running.clear()


def _suite_dir(cases_dir: str | None) -> Path:
    return Path(cases_dir).resolve() if cases_dir else cases.FIXTURES.resolve()


def _screen_cases(home: Path, suite: Path, selected: list[cases.Case], limit: int) -> list[cases.Case]:
    """Rank the selected split by its recorded solve-rate variance."""
    cells = {case.id: [] for case in selected}
    try:
        entries = report.read_ledger(home)
        for entry in entries:
            if not entry.get("suite") or Path(entry["suite"]).resolve() != suite:
                continue
            for cell in report.ledger_cells(home, entry):
                if cell.get("case") in cells and cell.get("outcome") in report.ELIGIBLE:
                    cells[cell["case"]].append(cell)
    except report.ReportError as e:
        raise BenchError(str(e)) from None

    rates = {}
    for case_id, recorded in cells.items():
        rates[case_id] = (sum(cell["outcome"] == "solved" for cell in recorded) / len(recorded)
                          if recorded else 0.5)
    ranked = sorted(selected, key=lambda case: (-rates[case.id] * (1 - rates[case.id]), case.id))
    chosen = ranked[:limit]
    for case in chosen:
        print(f"screen: {case.id} p={rates[case.id]:.3f}")
    return chosen


def _warn_holdout(home: Path, suite: Path) -> None:
    manifest = suite / "suite.yaml"
    suite_mtime = manifest.stat().st_mtime if manifest.is_file() else None
    try:
        entries = report.read_ledger(home)
    except report.ReportError as e:
        raise BenchError(str(e)) from None
    uses = 0
    for entry in entries:
        if entry.get("split") != "holdout" or not entry.get("suite"):
            continue
        if Path(entry["suite"]).resolve() != suite:
            continue
        if "suite_mtime" in entry:
            if entry["suite_mtime"] != suite_mtime:
                continue
        elif suite_mtime is not None:
            timestamp = entry.get("ended_at") or entry.get("started_at")
            if timestamp:
                changed = dt.datetime.fromisoformat(timestamp)
                if changed.tzinfo is None:
                    changed = changed.replace(tzinfo=dt.timezone.utc)
                if changed.timestamp() < suite_mtime:
                    continue
        uses += 1
    if uses > HOLDOUT_WARN:
        print(f"the holdout has been used {uses} times; choosing between variants on it overfits it",
              file=sys.stderr)


def run_bench(root: Path, *, cases_dir: str | None = None, case_ids: list[str] | None = None,
              flow_names: list[str] | None = None, models: list[str] | None = None,
              repeat: int = 1, max_cost: float | None = None, max_attempts: int = 3,
              dry_run: bool = False, no_sandbox: bool = False, parallel: int = 1,
              require_solved: bool = False, split: str = "all", baseline: str | None = None,
              note: str = "", screen: int | None = None) -> int:
    """Run the selected case × variant × repeat cells within one total budget."""
    if max_cost is None and not dry_run:
        raise BenchError("--max-cost is required (bench runs spend real money); pass --dry-run to preview")
    if repeat < 1:
        raise BenchError("--repeat must be at least 1")
    if max_attempts < 1:
        raise BenchError("--max-attempts must be at least 1")
    if parallel < 1:
        raise BenchError("--parallel must be at least 1")
    if max_cost is not None and max_cost < 0:
        raise BenchError("--max-cost must not be negative")
    if split not in ("dev", "holdout", "all"):
        raise BenchError("--split must be dev, holdout or all")
    if screen is not None and screen < 1:
        raise BenchError("--screen must be at least 1")
    root = Path(root)
    try:
        cfg = C.load(root)
        selected_variants = variants(cfg, flow_names, models)
        loaded = cases.load_cases([cases_dir] if cases_dir else None)
    except (C.ConfigError, cases.CaseError) as e:
        raise BenchError(str(e)) from None

    by_id = {case.id: case for case in loaded}
    for case_id in case_ids or []:
        if case_id not in by_id:
            raise BenchError(f"unknown case {case_id} (cases: {', '.join(sorted(by_id))})")
    wanted = set(case_ids or [])
    try:
        selected_cases = [
            case for case in loaded
            if (not wanted or case.id in wanted) and (split == "all" or cases.case_split(case) == split)
        ]
    except cases.CaseError as e:
        raise BenchError(str(e)) from None

    suite = _suite_dir(cases_dir)
    if screen is not None:
        selected_cases = _screen_cases(factory_home(), suite, selected_cases, screen)

    baseline_id, baseline_results = _load_baseline(baseline)
    reused: dict[tuple[str, str, int], dict] = {}
    reasons: list[str] = []
    if dry_run:
        if baseline_results is not None:
            factory = _version()
            case_records = {case.id: {"fixture_sha": fixture_sha(case)} for case in selected_cases}
            variant_records = _variant_records(root, cfg, selected_variants, max_attempts, factory)
            reused = _reused_cells(baseline_id, baseline_results, variant_records, case_records, repeat)
            reasons = _reuse_reasons(baseline_id, baseline_results, variant_records, case_records)
        _check_test_paths(selected_cases, selected_variants)
        for line in reasons:
            print(line)
        return _dry_run(root, cfg, selected_cases, selected_variants, repeat, reused)

    if split == "holdout":
        _warn_holdout(factory_home(), suite)
    sandbox_on = not no_sandbox
    image_ids = preflight(root, cfg, selected_cases, selected_variants, sandbox_on)
    _warn_unpriced(root, cfg, selected_variants)

    factory = _version()
    case_records = {
        case.id: {"kind": case.kind, "base": None, "fixture_sha": fixture_sha(case)}
        for case in selected_cases
    }
    for case in selected_cases:
        if case.swe_rebench is not None:
            case_records[case.id].update(instance=case.swe_rebench.instance,
                                         image_id=image_ids[case.id])
    variant_records = _variant_records(root, cfg, selected_variants, max_attempts, factory)
    if baseline_results is not None:
        reused = _reused_cells(baseline_id, baseline_results, variant_records, case_records, repeat)
        reasons = _reuse_reasons(baseline_id, baseline_results, variant_records, case_records)

    started = dt.datetime.now(dt.timezone.utc)
    run_id = started.strftime("%Y%m%d-%H%M%S")
    run_dir = factory_home() / "bench" / run_id
    if run_dir.exists():
        raise BenchError(f"bench run directory already exists: {run_dir}")
    results = {
        "run": {
            "id": run_id,
            "started_at": started.isoformat(timespec="seconds"),
            "ended_at": None,
            "factory": factory,
            "sandbox": sandbox_on,
            "max_cost": max_cost,
            "max_attempts": max_attempts,
            "repeat": repeat,
            "split": split,
            "baseline": baseline_id,
            "suite": str(suite),
        },
        "cases": case_records,
        "variants": variant_records,
        "cells": [],
    }
    run_dir.mkdir(parents=True, exist_ok=False)
    total = len(selected_cases) * len(selected_variants) * repeat
    print(f"bench {run_id}: {len(selected_cases)} cases × {len(selected_variants)} variants × "
          f"{repeat} = {total} cells, budget ${max_cost:.2f}", flush=True)
    for line in reasons:
        print(line)
    write_results(run_dir, results)

    if parallel <= 1:
        _run_sequential(root, run_dir, results, selected_cases, selected_variants, repeat, total,
                        max_cost, max_attempts, sandbox_on, reused)
    else:
        launch = default_launch(root, cases_dir=cases_dir, max_attempts=max_attempts, sandbox_on=sandbox_on)
        _run_parallel(root, run_dir, results, selected_cases, selected_variants, repeat, total,
                      max_cost, max_attempts, sandbox_on, parallel, launch, reused)

    results["run"]["ended_at"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    write_results(run_dir, results)
    report.append_ledger(run_dir, results, suite=suite, split=split, note=note)
    print()
    print(report.summary(results))
    if require_solved:
        for cell in results["cells"]:
            if cell["outcome"] != "solved":
                print(f"not solved: {cell['case']} ({cell['outcome']})")
    return report.exit_code(results, require_solved=require_solved)


if __name__ == "__main__":
    sys.exit(cell_main(sys.argv[1:]))
