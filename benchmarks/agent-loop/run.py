#!/usr/bin/env python3
"""Run or rescore the paired agent-loop evaluation without publishing bench results.

The trusted driver checkout supplies both source revisions and the frozen native
case suite.  Live cells use ``factory.bench.run``'s one-cell interface; the
verdict is always recomputed from the saved cells by ``loop_verdict``.
"""

from __future__ import annotations

import argparse
import copy
import datetime as dt
import fcntl
import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
import uuid

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

import yaml

from factory import config as C, prices
from factory.bench import cases, loop_verdict, run as bench


ARMS = ("baseline", "candidate")
FLOWS = ("default", "strict")
CASE_IDS = ("loop-prbody", "loop-pytest", "loop-spec")
REPEATS = 3
MAX_ATTEMPTS = 3
SOURCE_FIELDS = ("arm_commit", "commit", "source_sha", "source_revision", "revision")
COMMIT_RE = re.compile(r"[0-9a-f]{40}")


class EvaluationError(RuntimeError):
    """A refusal or setup failure which must happen before a paid cell."""


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _factory_version(root: Path) -> str:
    """Read the arm's project version; fixture-only checkouts use the installed driver."""
    try:
        project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8")).get("project", {})
        version = project.get("version")
        if isinstance(version, str) and version:
            return version
    except (OSError, tomllib.TOMLDecodeError):
        pass
    try:
        return importlib.metadata.version("software-factory")
    except importlib.metadata.PackageNotFoundError:
        return "0.1.0"


def _resolve_commit(driver: Path, ref: str) -> str:
    result = subprocess.run(["git", "rev-parse", "--verify", f"{ref}^{{commit}}"],
                            cwd=driver, capture_output=True, text=True)
    sha = result.stdout.strip()
    if result.returncode or not COMMIT_RE.fullmatch(sha):
        detail = result.stderr.strip() or "not a commit"
        raise EvaluationError(f"cannot resolve source ref {ref!r}: {detail}")
    return sha


def _remove_worktree(driver: Path, path: Path) -> None:
    if path.exists():
        subprocess.run(["git", "worktree", "remove", "--force", str(path)],
                       cwd=driver, capture_output=True)
    subprocess.run(["git", "worktree", "prune"], cwd=driver, capture_output=True)


def _checkout_arms(driver: Path, parent: Path, revisions: dict[str, str]) -> dict[str, Path]:
    roots = {}
    try:
        for arm in ARMS:
            root = parent / "checkouts" / arm
            roots[arm] = root  # Include a partially created checkout in interrupt cleanup.
            root.parent.mkdir(parents=True, exist_ok=True)
            result = subprocess.run(["git", "worktree", "add", "--detach", str(root), revisions[arm]],
                                    cwd=driver, capture_output=True, text=True)
            if result.returncode:
                raise EvaluationError(f"cannot check out {arm} revision {revisions[arm]}: "
                                      f"{result.stderr.strip()}")
        return roots
    except BaseException:
        for root in roots.values():
            _remove_worktree(driver, root)
        raise


def _hidden_digest(case_dir: Path) -> str:
    digest = hashlib.sha256()
    hidden = case_dir / "hidden"
    for path in sorted(hidden.rglob("*")):
        if path.is_file():
            digest.update(path.relative_to(hidden).as_posix().encode("utf-8"))
            digest.update(b"\0")
            digest.update(path.read_bytes())
            digest.update(b"\0")
    return digest.hexdigest()


def _suite_digest(suite: Path) -> str:
    digest = hashlib.sha256()
    files = sorted((path for path in suite.rglob("*") if path.is_file()),
                   key=lambda path: path.relative_to(suite).as_posix())
    for path in files:
        digest.update(path.relative_to(suite).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def _load_suite(suite: Path) -> tuple[list[cases.Case], dict, str]:
    """Validate the reproducibility manifests and hash the exact frozen inputs."""
    try:
        loaded = cases.load_cases([suite])
    except cases.CaseError as error:
        raise EvaluationError(str(error)) from None
    ids = tuple(case.id for case in loaded)
    if ids != CASE_IDS:
        raise EvaluationError(f"the workload must be exactly {', '.join(CASE_IDS)}; found {', '.join(ids)}")
    records = {}
    for case in loaded:
        try:
            manifest = yaml.safe_load((case.dir / "manifest.yaml").read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as error:
            raise EvaluationError(f"{case.id}: cannot read manifest.yaml: {error}") from None
        if not isinstance(manifest, dict):
            raise EvaluationError(f"{case.id}: manifest.yaml must be a mapping")
        for key in ("base", "reference"):
            sha = manifest.get(key)
            if not isinstance(sha, str) or not COMMIT_RE.fullmatch(sha):
                raise EvaluationError(f"{case.id}: manifest.{key} must be a full Git commit SHA")
        rules = manifest.get("extraction")
        if not isinstance(rules, list) or not rules or not all(isinstance(rule, str) and rule for rule in rules):
            raise EvaluationError(f"{case.id}: manifest.extraction must be a non-empty list of paths")
        if manifest.get("heldout") != _hidden_digest(case.dir):
            raise EvaluationError(f"{case.id}: manifest.heldout does not match hidden/")
        records[case.id] = {
            "kind": case.kind,
            "base": manifest["base"],
            "reference": manifest["reference"],
            "heldout_sha": manifest["heldout"],
            "fixture_sha": bench.fixture_sha(case),
        }
    return loaded, records, _suite_digest(suite)


def _resolve_arms(roots: dict[str, Path], revisions: dict[str, str],
                  case_records: dict, suite_sha: str, window_id: str,
                  started_at: str) -> tuple[dict, dict]:
    """Resolve models, limits and prompt hashes from each arm's own checkout."""
    records = {}
    configs = {}
    for arm in ARMS:
        try:
            cfg = C.load(roots[arm])
            selected = bench.variants(cfg, list(FLOWS))
        except (C.ConfigError, bench.BenchError) as error:
            raise EvaluationError(f"{arm}: {error}") from None
        factory_version = _factory_version(roots[arm])
        variants = {}
        for variant in selected:
            steps = bench.variant_steps(roots[arm], variant.flow, cfg)
            variants[variant.flow_name] = {
                "flow": variant.flow_name,
                "model": None,
                "steps": steps,
                "fingerprint": bench.variant_fingerprint(steps, MAX_ATTEMPTS, factory_version),
            }
        records[arm] = {
            "run": {
                "id": f"{window_id}-{arm}",
                "source_revision": revisions[arm],
                "started_at": started_at,
                "ended_at": None,
                "factory": factory_version,
                "repeat": REPEATS,
                "sandbox": True,
                "max_attempts": MAX_ATTEMPTS,
                "suite_sha": suite_sha,
                "cache_policy": "equally-seeded-offline-v1",
                "status": "complete",
                "interrupted": False,
                "budget_exhausted": False,
            },
            "variants": variants,
            "cases": copy.deepcopy(case_records),
            "cells": [],
        }
        configs[arm] = cfg
    return records, configs


def _check_prices(records: dict) -> None:
    specs = sorted({step["model"] for arm in ARMS for variant in records[arm]["variants"].values()
                    for step in variant["steps"]})
    missing = [spec for spec in specs if prices.per_token(spec) is None]
    if missing:
        raise EvaluationError("no cached price for active model(s): " + ", ".join(missing)
                              + "; refresh the OpenRouter price cache before running")


def _preflight(roots: dict[str, Path], configs: dict, loaded: list[cases.Case]) -> None:
    """Validate every case and both arms' provider requirements before scheduling."""
    for arm in ARMS:
        selected = bench.variants(configs[arm], list(FLOWS))
        try:
            bench.preflight(roots[arm], configs[arm], loaded, selected, sandbox_on=True)
        except bench.BenchError as error:
            raise EvaluationError(f"{arm} preflight: {error}") from None


def _seed_caches(home: Path, run_dir: Path) -> None:
    """Take one cache snapshot, then give both arm state directories the same seed."""
    seed = run_dir / "cache-seed"
    source = home / "cache"
    if source.is_dir():
        shutil.copytree(source, seed, symlinks=True)
    else:
        seed.mkdir(parents=True)
    for arm in ARMS:
        target = run_dir / "state" / arm / "cache"
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(seed, target, symlinks=True, dirs_exist_ok=True)


def _provision(roots: dict[str, Path], run_dir: Path) -> dict[str, list[str]]:
    """Install each revision offline, unless the fixture bench is the explicit test seam."""
    fixture = os.environ.get("AGENT_LOOP_BENCH")
    if fixture:
        executable = Path(fixture).expanduser().resolve()
        if not executable.is_file() or not os.access(executable, os.X_OK):
            raise EvaluationError(f"AGENT_LOOP_BENCH is not an executable file: {fixture}")
        return {arm: [str(executable)] for arm in ARMS}

    commands = {}
    for arm in ARMS:
        env = os.environ.copy()
        env["UV_OFFLINE"] = "1"
        env["UV_CACHE_DIR"] = str(run_dir / "state" / arm / "cache" / "uv")
        result = subprocess.run(["uv", "sync", "--offline", "--frozen"], cwd=roots[arm],
                                env=env, capture_output=True, text=True)
        if result.returncode:
            raise EvaluationError(f"{arm}: offline uv sync failed: "
                                  f"{result.stderr.strip() or result.stdout.strip()}")
        python = roots[arm] / ".venv" / "bin" / "python"
        if not python.is_file():
            raise EvaluationError(f"{arm}: the revision's offline install has no {python}")
        commands[arm] = [str(python), "-m", "factory.bench.run"]
    return commands


def _schedule(loaded: list[cases.Case]) -> list[tuple[str, str, str, int]]:
    """Pair the same case/repeat and alternate which arm goes first."""
    planned = []
    pair = 0
    for repeat in range(1, REPEATS + 1):
        for flow in FLOWS:
            for case in loaded:
                order = ARMS if pair % 2 == 0 else tuple(reversed(ARMS))
                planned.extend((arm, flow, case.id, repeat) for arm in order)
                pair += 1
    return planned


def _empty_cell(flow: str, case: str, repeat: int) -> dict:
    return {
        "variant": flow,
        "case": case,
        "repeat": repeat,
        "outcome": "skipped",
        "attempts": 0,
        "cost_usd": 0.0,
        "seconds": 0.0,
        "failure": "not scheduled",
        "durations": {"setup": 0.0, "model": 0.0, "gates": 0.0},
    }


def _timestamp(value: object) -> dt.datetime | None:
    if not value:
        return None
    try:
        parsed = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=dt.timezone.utc) if parsed.tzinfo is None else parsed


def _durations(directory: Path, wall_seconds: float) -> tuple[dict, list[str]]:
    """Attribute time only to this cell's own closed role rows."""
    warnings = []
    model = gates = 0.0
    database = directory / "factory.db"
    if database.is_file():
        try:
            connection = sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)
            try:
                rows = connection.execute("SELECT step, started_at, ended_at FROM runs ORDER BY id").fetchall()
            finally:
                connection.close()
            for step, started, ended in rows:
                start, finish = _timestamp(started), _timestamp(ended)
                if start is None or finish is None:
                    warnings.append(f"role step {step or 'unknown'} has unknown elapsed time")
                    continue
                elapsed = (finish - start).total_seconds()
                if elapsed < 0:
                    warnings.append(f"role step {step or 'unknown'} has negative elapsed time")
                    continue
                if step == "gates":
                    gates += elapsed
                else:
                    model += elapsed
        except (OSError, sqlite3.Error) as error:
            warnings.append(f"cell database is unreadable: {error}")
    else:
        warnings.append("cell database is missing")
    return {"setup": wall_seconds - model - gates, "model": model, "gates": gates}, warnings


def _finite_number(value: object, *, positive: bool = False) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number < 0 or (positive and number == 0):
        return None
    return number


def _read_cell(directory: Path, flow: str, case: str, repeat: int,
               returncode: int, elapsed: float) -> dict:
    """The bench owns outcomes; the schedule owns identity and the DB owns durations."""
    path = directory / "cell.json"
    try:
        native = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(native, dict):
            raise ValueError("cell.json must contain an object")
    except (OSError, ValueError) as error:
        native = {
            "outcome": "error",
            "attempts": 0,
            "cost_usd": 0.0,
            "seconds": elapsed,
            "failure": f"bench cell exited {returncode} without usable cell.json: {error}",
        }
    record = dict(native)
    record.update(variant=flow, case=case, repeat=repeat)
    cost = _finite_number(record.get("cost_usd"))
    seconds = _finite_number(record.get("seconds"))
    outcome = record.get("outcome")
    if cost is None or seconds is None or not isinstance(outcome, str) or not outcome:
        record.update(outcome="error", failure="cell.json has invalid outcome, cost_usd or seconds",
                      cost_usd=cost or 0.0, seconds=seconds or elapsed)
    else:
        record["cost_usd"] = cost
        record["seconds"] = seconds
    if record["outcome"] == "solved" and _finite_number(record["seconds"], positive=True) is None:
        record.update(outcome="error", failure="a solved cell has no positive wall timing")
    durations, warnings = _durations(directory, float(record["seconds"]))
    record["durations"] = durations
    if warnings:
        record["warnings"] = warnings
        if record["outcome"] == "solved" and not (directory / "factory.db").is_file():
            record.update(outcome="error", failure="solved cell is missing its factory.db")
    return record


def _terminate_cell(process: subprocess.Popen) -> None:
    """Stop the whole cell process group, including a uv/python descendant."""
    if process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGINT)
    except (ProcessLookupError, PermissionError):
        process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            process.kill()
        process.wait()


def _run_cell(command: list[str], root: Path, directory: Path, *, cases_dir: Path,
              flow: str, case: str, repeat: int, allowance: float, env: dict) -> tuple[dict, bool]:
    args = [*command,
            "--case", case,
            "--cases", str(cases_dir),
            "--flow", flow,
            "--dir", str(directory),
            "--max-attempts", str(MAX_ATTEMPTS),
            "--cost-limit", repr(allowance)]
    started = time.monotonic()
    process = None
    interrupted = False
    try:
        process = subprocess.Popen(args, cwd=root, env=env, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True, start_new_session=True)
        stdout, stderr = process.communicate()
        returncode = process.returncode
    except KeyboardInterrupt:
        interrupted = True
        if process is not None:
            _terminate_cell(process)
            stdout, stderr = process.communicate()
        else:
            stdout, stderr = "", "interrupted before the cell started\n"
        returncode = process.returncode if process is not None else -signal.SIGINT
    elapsed = time.monotonic() - started
    try:
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "runner.log").write_text(stdout + stderr, encoding="utf-8")
    except OSError:
        pass
    record = _read_cell(directory, flow, case, repeat, returncode, elapsed)
    if interrupted:
        if not (directory / "cell.json").is_file():
            record.update(outcome="stopped", failure="interrupted", cost_usd=0.0,
                          seconds=elapsed, attempts=0)
            record["durations"] = {"setup": elapsed, "model": 0.0, "gates": 0.0}
        record["interrupted"] = True
    return record, interrupted


def _atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name("." + path.name + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def _decision(evidence: dict, first: dict | None = None) -> dict:
    if first is None:
        return loop_verdict.verdict(evidence["baseline"], evidence["candidate"])
    return loop_verdict.verdict(first["baseline"], first["candidate"],
                                confirmation=(evidence["baseline"], evidence["candidate"]))


def _changed_roles(evidence: dict) -> None:
    print("changed role configuration:")
    changed = False
    for flow in FLOWS:
        baseline = evidence["baseline"].get("variants", {}).get(flow, {}).get("steps", [])
        candidate = evidence["candidate"].get("variants", {}).get(flow, {}).get("steps", [])
        before_steps = {step.get("name"): step for step in baseline}
        after_steps = {step.get("name"): step for step in candidate}
        for name in dict.fromkeys([*before_steps, *after_steps]):
            before = before_steps.get(name, {})
            other = after_steps.get(name, {})
            if all(before.get(key) == other.get(key) for key in ("model", "max_steps", "prompt_sha")):
                continue
            changed = True
            print(f"  {flow}/{name}: model {before.get('model')} -> {other.get('model')}; "
                  f"max_steps {before.get('max_steps')} -> {other.get('max_steps')}; "
                  f"prompt_sha {before.get('prompt_sha')} -> {other.get('prompt_sha')}")
    if not changed:
        print("  none")


def _print_time_breakdown(evidence: dict) -> None:
    print("time breakdown (median recorded cell, seconds):")
    for arm in ARMS:
        cells = [cell for cell in evidence[arm].get("cells", [])
                 if isinstance(cell.get("seconds"), (int, float)) and cell["seconds"] > 0]
        values = {}
        for phase in ("setup", "model", "gates"):
            samples = [float(cell.get("durations", {}).get(phase, 0.0)) for cell in cells]
            values[phase] = statistics.median(samples) if samples else 0.0
        print(f"  {arm}: setup={values['setup']:.2f} model={values['model']:.2f} "
              f"gates={values['gates']:.2f}")


def _print_result(evidence: dict, decision: dict) -> None:
    print(f"verdict: {decision['verdict']}")
    for flow in FLOWS:
        print(f"{flow}: {decision['flows'][flow]['verdict']}")
    for reason in decision.get("reasons", []):
        print(f"reason: {reason}")
    _changed_roles(evidence)
    _print_time_breakdown(evidence)
    print(f"spend: ${float(evidence.get('spent_usd') or 0.0):.2f}")


def _exit_code(decision: dict) -> int:
    return {"pass": 0, "regression": 1}.get(decision["verdict"], 2)


def _execute_window(driver: Path, home: Path, revisions: dict[str, str], budget: float,
                    out: Path | None, first: dict | None, first_path: Path | None) -> int:
    window_id = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S-%f") + "-" + uuid.uuid4().hex[:8]
    parent = out or home / "agent-loop" / "runs"
    run_dir = parent / window_id
    run_dir.mkdir(parents=True, exist_ok=False)
    frozen = run_dir / "cases"
    shutil.copytree(driver / "benchmarks" / "agent-loop" / "cases", frozen, symlinks=True)
    loaded, case_records, suite_sha = _load_suite(frozen)
    roots = {}
    try:
        roots = _checkout_arms(driver, run_dir, revisions)
        started_at = _now()
        records, configs = _resolve_arms(roots, revisions, case_records, suite_sha, window_id, started_at)
        _check_prices(records)
        _preflight(roots, configs, loaded)
        _seed_caches(home, run_dir)
        commands = _provision(roots, run_dir)
        for arm in ARMS:
            records[arm]["run"]["max_cost"] = budget

        planned = _schedule(loaded)
        cells = {}
        for arm in ARMS:
            records[arm]["cells"] = [_empty_cell(flow, case, repeat)
                                     for scheduled_arm, flow, case, repeat in planned
                                     if scheduled_arm == arm]
            for cell in records[arm]["cells"]:
                cells[arm, cell["variant"], cell["case"], cell["repeat"]] = cell
        evidence = {
            "baseline": records["baseline"],
            "candidate": records["candidate"],
            "verdict": None,
            "status": "complete",
            "budget_usd": budget,
            "spent_usd": 0.0,
        }
        if first_path is not None:
            evidence["confirm_of"] = str(first_path)

        spent = 0.0
        status = "complete"
        try:
            for index, (arm, flow, case_id, repeat) in enumerate(planned):
                allowance = budget - spent
                if allowance <= 0:
                    status = "exhausted"
                    break
                directory = run_dir / "cells" / arm / flow / case_id / f"r{repeat}"
                env = os.environ.copy()
                env["FACTORY_HOME"] = str(run_dir / "state" / arm)
                env["UV_OFFLINE"] = "1"
                env["UV_CACHE_DIR"] = str(run_dir / "state" / arm / "cache" / "uv")
                print(f"[{index + 1}/{len(planned)}] {arm} · {flow} · {case_id} #{repeat}: "
                      f"allowance ${allowance:.2f}", flush=True)
                record, interrupted = _run_cell(commands[arm], roots[arm], directory,
                                                cases_dir=frozen, flow=flow, case=case_id,
                                                repeat=repeat, allowance=allowance, env=env)
                cells[arm, flow, case_id, repeat].clear()
                cells[arm, flow, case_id, repeat].update(record)
                spent += float(record.get("cost_usd") or 0.0)
                print(f"  {record['outcome']}: ${float(record.get('cost_usd') or 0.0):.2f}, "
                      f"{float(record.get('seconds') or 0.0):.2f}s", flush=True)
                if interrupted:
                    status = "interrupted"
                    break
        except KeyboardInterrupt:
            status = "interrupted"

        if status != "complete":
            for key, cell in cells.items():
                if cell.get("outcome") == "skipped":
                    cell["failure"] = ("budget exhausted before scheduling" if status == "exhausted"
                                       else "not scheduled after interruption")
        evidence["status"] = status
        evidence["spent_usd"] = spent
        evidence["spend"] = {
            arm: sum(float(cell.get("cost_usd") or 0.0) for cell in records[arm]["cells"])
            for arm in ARMS
        }
        for arm in ARMS:
            records[arm]["run"].update(ended_at=_now(), status=status,
                                       interrupted=status == "interrupted",
                                       budget_exhausted=status == "exhausted")
        decision = _decision(evidence, first)
        evidence["verdict"] = decision
        path = run_dir / "evidence.json"
        _atomic_json(path, evidence)
        print(f"evidence: {path.resolve()}")
        _print_result(evidence, decision)
        return _exit_code(decision)
    finally:
        for root in roots.values():
            _remove_worktree(driver, root)


def _preview(driver: Path, revisions: dict[str, str]) -> int:
    loaded, case_records, suite_sha = _load_suite(driver / "benchmarks" / "agent-loop" / "cases")
    with tempfile.TemporaryDirectory(prefix="agent-loop-preview-") as scratch:
        roots = {}
        try:
            roots = _checkout_arms(driver, Path(scratch), revisions)
            records, _ = _resolve_arms(roots, revisions, case_records, suite_sha,
                                       "preview", _now())
            _check_prices(records)
            print(f"baseline: {revisions['baseline']}")
            print(f"candidate: {revisions['candidate']}")
            print("cases: " + ", ".join(case.id for case in loaded))
            print(f"cells: {len(ARMS) * len(FLOWS) * len(loaded) * REPEATS} "
                  "(2 arms × 2 flows × 3 cases × 3 repeats; serial and counterbalanced)")
            for arm in ARMS:
                for flow in FLOWS:
                    for step in records[arm]["variants"][flow]["steps"]:
                        print(f"{arm} {flow}/{step['name']}: model={step['model']} "
                              f"max_steps={step['max_steps']} prompt_sha={step['prompt_sha']}")
            return 0
        finally:
            for root in roots.values():
                _remove_worktree(driver, root)


def _source_revision(evidence: dict, arm: str) -> str:
    run = evidence.get(arm, {}).get("run", {})
    for field in SOURCE_FIELDS:
        value = run.get(field)
        if isinstance(value, str) and COMMIT_RE.fullmatch(value):
            return value
    raise EvaluationError(f"confirmation evidence has no full {arm} source revision")


def _load_evidence(path: Path) -> dict:
    try:
        evidence = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise EvaluationError(f"cannot read evidence {path}: {error}") from None
    if not isinstance(evidence, dict) or not all(isinstance(evidence.get(arm), dict) for arm in ARMS):
        raise EvaluationError(f"evidence {path} must contain baseline and candidate arm records")
    return evidence


def _report(path: Path) -> int:
    evidence = _load_evidence(path)
    first = None
    if evidence.get("confirm_of"):
        first = _load_evidence(Path(evidence["confirm_of"]))
    try:
        decision = _decision(evidence, first)
    except (TypeError, ValueError, KeyError) as error:
        raise EvaluationError(f"cannot rescore evidence {path}: {error}") from None
    _print_result(evidence, decision)
    return _exit_code(decision)


class _RunLock:
    """An flock is released on normal exit, interruption, or process death."""

    def __init__(self, home: Path, driver: Path):
        identity = hashlib.sha256(str(driver.resolve()).encode("utf-8")).hexdigest()[:16]
        self.path = home / "agent-loop" / "locks" / f"{identity}.lock"
        self.handle = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = self.path.open("a+")
        try:
            fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.handle.close()
            self.handle = None
            raise EvaluationError(f"an agent-loop run is already in progress on this runner "
                                  f"(lock: {self.path})") from None
        self.handle.seek(0)
        self.handle.truncate()
        self.handle.write(f"pid={os.getpid()} started={_now()}\n")
        self.handle.flush()
        return self

    def __exit__(self, exc_type, exc, traceback):
        if self.handle is not None:
            fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
            self.handle.close()


def _positive_budget(value: float | None) -> float:
    if value is None or not math.isfinite(value) or value <= 0:
        shown = "missing" if value is None else str(value)
        raise EvaluationError(f"--max-cost/--budget must be an explicit positive shared budget (got {shown})")
    return float(value)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command in ("preview", "run"):
        sub = subparsers.add_parser(command)
        sub.add_argument("--baseline-ref", "--base-ref", dest="baseline_ref")
        sub.add_argument("--candidate-ref", dest="candidate_ref")
        if command == "run":
            sub.add_argument("--max-cost", "--budget", dest="max_cost", type=float)
            sub.add_argument("--out", type=Path, help="parent for this window's separate result directory")
            sub.add_argument("--confirm", type=Path, metavar="FIRST.json",
                             help="run a fresh window confirming this saved first window")
    report = subparsers.add_parser("report")
    report.add_argument("--evidence", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    driver = Path(__file__).resolve().parents[2]
    try:
        if args.command == "report":
            return _report(args.evidence)
        first = first_path = None
        if args.command == "run" and args.confirm:
            first_path = args.confirm.resolve()
            first = _load_evidence(first_path)
            revisions = {arm: _source_revision(first, arm) for arm in ARMS}
            # Resolve the recorded immutable IDs in this driver before any setup or cell.
            revisions = {arm: _resolve_commit(driver, revisions[arm]) for arm in ARMS}
        else:
            if not args.baseline_ref or not args.candidate_ref:
                raise EvaluationError("--baseline-ref and --candidate-ref are required")
            revisions = {arm: _resolve_commit(driver, ref) for arm, ref in
                         (("baseline", args.baseline_ref), ("candidate", args.candidate_ref))}
        if args.command == "preview":
            return _preview(driver, revisions)
        budget = _positive_budget(args.max_cost)
        cfg = C.load(driver)
        home = cfg.home_dir().expanduser().resolve()
        out = args.out.expanduser().resolve() if args.out is not None else None
        with _RunLock(home, driver):
            return _execute_window(driver, home, revisions, budget, out, first, first_path)
    except EvaluationError as error:
        print(f"agent-loop: {error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("agent-loop: interrupted before a window could be saved", file=sys.stderr)
        return 2
    except Exception as error:
        print(f"agent-loop: unexpected {type(error).__name__}: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
