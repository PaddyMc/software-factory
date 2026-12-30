"""Drive a complete factory release of the bundled notes project.

The gate deliberately knows the sequence of factory commands, not their implementation. Every
mutating factory step is a child ``python -m factory.cli`` process with its own scrubbed
environment; the only PR this module merges is the final development-to-release promotion.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from dataclasses import asdict
from pathlib import Path

import factory
from factory import agents, config as C, contracts, db as D, flows as F, sandbox as S
from factory.tag_gate import github, project

HIDDEN_COMMANDS = (
    "python3 -m unittest -v tag_gate_hidden.test_api tag_gate_hidden.test_served",
    "node --test tag_gate_hidden/notes.test.mjs",
)
_GITHUB_ENV = ("GH_TOKEN", "GITHUB_TOKEN", "GH_HOST", "GH_ENTERPRISE_TOKEN")
_SPEND_INTERVAL = 5.0
_POLL_INTERVAL = 0.05


class GateFailure(Exception):
    """A failed gate stage, with the public summary's failed_step value."""

    def __init__(self, step: str, detail: str = ""):
        super().__init__(detail or step)
        self.step = step
        self.detail = detail


def launch(argv, *, cwd, env, stdout=None, stderr=None):
    """The replaceable process seam used by lifecycle tests and by the real gate."""
    return subprocess.Popen(argv, cwd=cwd, env=env, stdout=stdout, stderr=stderr,
                            start_new_session=True)


def _flow_data(flow: F.Flow) -> list:
    """The config representation of a flow, retaining every non-default step setting."""
    steps = []
    for step in flow.steps:
        if step.kind == "gates":
            steps.append("gates")
            continue
        raw = {"kind": step.kind, "name": step.name}
        if step.model is not None:
            raw["model"] = step.model
        if step.max_steps is not None:
            raw["max_steps"] = step.max_steps
        if step.loop:
            raw["loop"] = list(step.loop)
        if step.prove:
            raw["prove"] = True
        if step.candidates != 1:
            raw["candidates"] = step.candidates
        # Keep simple configured flows simple in the materialized YAML.
        if step.name == step.kind and len(raw) == 2:
            steps.append(step.kind)
        else:
            steps.append(raw)
    return steps


def _config_overrides(cfg: C.Config, model: str | None) -> dict:
    models = dict(cfg.models)
    if model:
        models.update({role: model for role in C.ROLES})
    overrides = {
        "models": models,
        "max_steps": dict(cfg.max_steps),
        "flow": cfg.flow,
        "flows": {name: _flow_data(flow) for name, flow in cfg.flows.items()},
        "sandbox": asdict(cfg.sandbox),
    }
    if any(step.kind == "test" for flow in cfg.flows.values() for step in flow.steps):
        overrides["test_paths"] = list(cfg.test_paths or ("tests/**",))

    # A host node is an installation, not just one executable. The factory sandbox already
    # mounts / read-only, but naming the installation explicitly also covers custom roots.
    node = shutil.which("node")
    if node:
        binary = Path(node).resolve()
        installation = str(binary.parent.parent)
        box = overrides["sandbox"]
        box["ro_binds"] = list(dict.fromkeys([*box.get("ro_binds", []), installation]))
        box["path"] = list(dict.fromkeys([str(binary.parent), *box.get("path", [])]))
    return overrides


def _role_models(cfg: C.Config, override: str | None) -> dict[str, str]:
    """Every model the task flow, land fixes, lander and releaser may resolve."""
    root = project.REPO  # never import the invoking checkout's prompt overrides
    flow = cfg.flow_for(None)
    models = agents.flow_models(root, flow, cfg, override)
    models.update({f"fix:{name}": value
                   for name, value in agents.flow_models(root, F.FIX, cfg, override).items()})
    models["land"] = agents.role_model(root, "land", cfg, override)
    models["release"] = agents.role_model(root, "release", cfg, override)
    return models


def _needs_node(cfg: C.Config) -> bool:
    """Whether a visible or hidden command invokes node as a shell command."""
    for command in (*cfg.unit_tests, *HIDDEN_COMMANDS):
        if re.search(r"(?:^|[;&|]\s*)(?:\S+/)?node(?:\s|$)", command):
            return True
    return False


def _preflight(cfg: C.Config, project_cfg: C.Config, *, model: str | None,
               no_sandbox: bool) -> list[str]:
    """Print every prerequisite's state and return the missing item names."""
    env = os.environ
    checks = [(key, bool(env.get(key)))
              for key in agents.missing_keys(_role_models(cfg, model), env)]
    for executable in ("git", "python3"):
        checks.append((executable, shutil.which(executable) is not None))
    if not no_sandbox:
        checks.append(("bwrap", shutil.which("bwrap") is not None))
    if _needs_node(project_cfg):
        checks.append(("node", shutil.which("node") is not None))
    missing = []
    for name, present in checks:
        print(f"{'ok' if present else 'missing'} {name}")
        if not present:
            missing.append(name)
    return missing


def _gate_env(out: Path) -> dict[str, str]:
    env = dict(os.environ)
    for name in _GITHUB_ENV:
        env.pop(name, None)
    env["FACTORY_HOME"] = str(out / "home")
    env["PATH"] = str(out / "bin") + os.pathsep + env.get("PATH", "")
    env.update({
        "GIT_AUTHOR_NAME": "factory tag-gate",
        "GIT_AUTHOR_EMAIL": "tag-gate@localhost",
        "GIT_COMMITTER_NAME": "factory tag-gate",
        "GIT_COMMITTER_EMAIL": "tag-gate@localhost",
        "GH_CONFIG_DIR": str(out / "gh-config"),
    })
    return env


def _spend(home: Path) -> float:
    path = home / "factory.db"
    if not path.is_file():
        return 0.0
    try:
        connection = sqlite3.connect(path, timeout=1.0)
        try:
            row = connection.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM runs").fetchone()
            return float(row[0] or 0)
        finally:
            connection.close()
    except sqlite3.Error:
        # A writer may be between schema creation and its first commit. The next five-second
        # sample still sees the committed total; never mistake a transient read for a pass.
        return 0.0


def _board(home: Path) -> tuple[list[dict], list[dict]]:
    path = home / "factory.db"
    if not path.is_file():
        return [], []
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        connection.row_factory = sqlite3.Row
        try:
            tasks = [dict(row) for row in connection.execute("SELECT * FROM tasks ORDER BY id")]
            runs = [dict(row) for row in connection.execute("SELECT * FROM runs ORDER BY id")]
            return tasks, runs
        finally:
            connection.close()
    except sqlite3.Error:
        return [], []


def _task_summary(home: Path) -> list[dict]:
    tasks, runs = _board(home)
    summaries = []
    for task in tasks:
        own = [run for run in runs if run.get("task_id") == task["id"]]
        builds = [run for run in own if run.get("role") == "build"]
        land_runs = [run for run in own if run.get("role") == "land"]
        verdicts = [{"outcome": run.get("outcome"), "notes": run.get("notes") or ""}
                    for run in land_runs]
        lander = ""
        for run in reversed(land_runs):
            match = re.search(r"VERDICT:\s*(\w+)", run.get("report") or "")
            if match:
                lander = match.group(1).upper()
                break
            if (run.get("outcome") or "").lower() in ("merge", "merged"):
                lander = "MERGE"
                break
        cost = sum(float(run.get("cost_usd") or 0) for run in own)
        summaries.append({
            "id": task["id"],
            "status": task.get("status"),
            "builds": len(builds),
            "build_runs": [{"outcome": run.get("outcome"), "notes": run.get("notes") or ""}
                           for run in builds],
            "cost": cost,
            "pr": task.get("pr_url") or "",
            "lander": lander,
            "lander_verdicts": verdicts,
            "attempts": task.get("attempts") or 0,
            "note": task.get("note") or "",
        })
    return summaries


def _snapshot(home: Path) -> tuple:
    tasks, _ = _board(home)
    return tuple((task.get("id"), task.get("status"), task.get("candidate_sha"),
                  task.get("pr_url"), task.get("pr_state")) for task in tasks)


def _terminate(child) -> None:
    if child.poll() is not None:
        child.wait()
        return
    try:
        os.killpg(child.pid, signal.SIGTERM)
    except (AttributeError, OSError, ProcessLookupError):
        try:
            child.terminate()
        except (AttributeError, OSError, ProcessLookupError):
            pass
    try:
        child.wait(timeout=2)
        return
    except (subprocess.TimeoutExpired, AttributeError):
        pass
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except (AttributeError, OSError, ProcessLookupError):
        try:
            child.kill()
        except (AttributeError, OSError, ProcessLookupError):
            pass
    try:
        child.wait(timeout=2)
    except (subprocess.TimeoutExpired, AttributeError):
        pass


def _stop_tasks(notes: Path, env: dict, logs: Path) -> None:
    """Use the factory's own stop command so plan and land-fix children are both stopped."""
    argv = [sys.executable, "-m", "factory.cli", "stop", "notes", "--wait", "5"]
    with (logs / "stop.log").open("a", encoding="utf-8") as output:
        try:
            child = launch(argv, cwd=notes, env=env, stdout=output, stderr=subprocess.STDOUT)
            child.wait(timeout=10)
        except (subprocess.TimeoutExpired, OSError):
            if "child" in locals():
                _terminate(child)


def _run_step(name: str, args: list[str], *, notes: Path, env: dict, home: Path,
              logs: Path, cap: float, deadline: float, log_name: str | None = None) -> int:
    argv = [sys.executable, "-m", "factory.cli", name, *args]
    print(f"==> factory {name}" + (" " + " ".join(args) if args else ""), flush=True)
    with (logs / f"{log_name or name}.log").open("w", encoding="utf-8") as output:
        child = launch(argv, cwd=notes, env=env, stdout=output, stderr=subprocess.STDOUT)
        next_spend = time.monotonic()
        try:
            while True:
                now = time.monotonic()
                reason = None
                if now >= deadline:
                    reason = "timed_out"
                elif now >= next_spend:
                    if _spend(home) > cap:
                        reason = "over_budget"
                    next_spend = now + _SPEND_INTERVAL
                if reason:
                    _stop_tasks(notes, env, logs)
                    _terminate(child)
                    raise GateFailure(reason, f"{name} exceeded the gate's {reason.replace('_', ' ')}")
                code = child.poll()
                if code is not None:
                    child.wait()
                    if _spend(home) > cap:
                        _stop_tasks(notes, env, logs)
                        raise GateFailure("over_budget", f"{name} finished over the spend cap")
                    return int(code)
                time.sleep(_POLL_INTERVAL)
        except Exception:
            if child.poll() is None:
                _terminate(child)
            raise


def _wait_idle(home: Path, *, notes: Path, env: dict, logs: Path,
               cap: float, deadline: float) -> None:
    while True:
        tasks, _ = _board(home)
        running = [task for task in tasks
                   if task.get("status") in D.ACTIVE and D.pid_alive(task.get("pid"))]
        if not running:
            return
        if _spend(home) > cap:
            _stop_tasks(notes, env, logs)
            raise GateFailure("over_budget", "a land background fix exceeded the spend cap")
        if time.monotonic() >= deadline:
            _stop_tasks(notes, env, logs)
            raise GateFailure("timed_out", "timed out waiting for task runs to finish")
        time.sleep(0.1)


def _land(notes: Path, env: dict, home: Path, logs: Path, cap: float, deadline: float,
          model: str | None, no_sandbox: bool) -> None:
    args = ["--plan", "notes"]
    if model:
        args += ["--model", model]
    if no_sandbox:
        args.append("--no-sandbox")
    unchanged = 0
    passes = 0
    while True:
        tasks, _ = _board(home)
        if tasks and all(task.get("status") == "merged" for task in tasks):
            return
        _wait_idle(home, notes=notes, env=env, logs=logs, cap=cap, deadline=deadline)
        before = _snapshot(home)
        passes += 1
        code = _run_step("land", args, notes=notes, env=env, home=home, logs=logs,
                         cap=cap, deadline=deadline, log_name=f"land-{passes}")
        if code:
            raise GateFailure("land", f"factory land exited {code}; see logs/land-{passes}.log")
        tasks, _ = _board(home)
        if tasks and all(task.get("status") == "merged" for task in tasks):
            return
        unchanged = unchanged + 1 if _snapshot(home) == before else 0
        if unchanged >= 2:
            raise GateFailure("stuck", "two land passes in a row changed nothing on the board")


def _merge_promotion(notes: Path, env: dict, out: Path, deadline: float) -> None:
    transcript = []

    def call(argv: list[str]) -> subprocess.CompletedProcess:
        try:
            result = subprocess.run(argv, cwd=notes, env=env, capture_output=True, text=True,
                                    timeout=max(0.1, deadline - time.monotonic()))
        except subprocess.TimeoutExpired as error:
            raise GateFailure("timed_out", "the promotion merge exceeded the gate timeout") from error
        transcript.append(result.stdout + result.stderr)
        (out / "logs" / "merge.log").write_text("".join(transcript), encoding="utf-8")
        if result.returncode:
            raise GateFailure("merge", f"promotion command failed: {result.stdout}{result.stderr}".strip())
        return result

    listed = call(["gh", "pr", "list", "--head", "dev", "--base", "main", "--state", "open",
                   "--json", "number,headRefName,baseRefName,headRefOid"])
    try:
        promotions = json.loads(listed.stdout)
    except ValueError as error:
        raise GateFailure("merge", f"gh pr list returned invalid JSON: {error}") from error
    if len(promotions) != 1:
        raise GateFailure("merge", f"expected one open dev -> main promotion PR, found {len(promotions)}")
    pr = promotions[0]
    call(["gh", "api", "-X", "PUT", f"repos/local/notes/pulls/{pr['number']}/merge",
          "-f", "merge_method=merge", "-f", f"sha={pr.get('headRefOid') or ''}"])


class _DeadlineBox:
    """Apply the gate deadline to each hidden command without changing project.score."""

    def __init__(self, box, deadline: float):
        self.box = box
        self.deadline = deadline

    def run(self, command: str, timeout: int = 1800) -> S.Result:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            return S.Result(124, "tag-gate timeout expired before the hidden command ran")
        return self.box.run(command, timeout=max(1, min(timeout, int(remaining + 0.999))))


def _tail(text: str, lines: int = 120) -> str:
    return "\n".join((text or "").splitlines()[-lines:])


def _markdown(summary: dict) -> str:
    result = "PASSED" if summary["passed"] else "FAILED"
    lines = [f"# factory tag-gate: {result}", "",
             f"- Result: **{summary['status']}**",
             f"- Failed step: `{summary['failed_step'] or 'none'}`",
             f"- Spend: **${summary['spend']:.6f} / ${summary['max_cost']:.6f}**",
             f"- Elapsed: {summary['elapsed']:.1f} seconds", "", "## Tasks", ""]
    if not summary["tasks"]:
        lines.append("(no task rows on the board)")
    for task in summary["tasks"]:
        lines += [f"### {task['id']}", "",
                  f"- Status: `{task['status']}`",
                  f"- Builds: {task['builds']}; cost: ${task['cost']:.6f}",
                  f"- PR: {task['pr'] or '(none)'}"]
        if task["lander_verdicts"]:
            for verdict in task["lander_verdicts"]:
                lines.append(f"- Lander: {verdict['outcome']} {verdict['notes']}".rstrip())
        else:
            lines.append("- Lander: no verdict recorded")
        lines.append("")
    lines += ["## Hidden checks", ""]
    if not summary["checks"]:
        lines.append("(not run)")
    for check in summary["checks"]:
        lines.append(f"- `{check['cmd']}`: **{check['outcome']}**")
        if check["outcome"] != "pass" and check.get("output"):
            lines += ["", "```text", _tail(check["output"]), "```"]
    lines += ["", "## Paths", "", f"- Board: `{summary['board']}`",
              f"- Logs: `{summary['logs']}`", "", "## Unsupported gh calls", ""]
    unsupported = summary.get("unsupported") or []
    lines.extend([f"- `{call}`" for call in unsupported] or ["(none)"])
    return "\n".join(lines) + "\n"


def _write_summary(out: Path, home: Path, *, started: float, cap: float,
                   passed: bool, failed_step: str | None, checks: list[dict]) -> dict:
    try:
        state = json.loads((out / "github.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    summary = {
        "passed": passed,
        "status": "passed" if passed else "failed",
        "failed_step": failed_step,
        "tasks": _task_summary(home),
        "spend": _spend(home),
        "max_cost": cap,
        "elapsed": max(0.0, time.monotonic() - started),
        "commands": checks,
        "checks": checks,
        "board": str(home / "factory.db"),
        "logs": str(out / "logs"),
        "unsupported": state.get("unsupported") or [],
        "out": str(out),
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    markdown = _markdown(summary)
    (out / "summary.md").write_text(markdown, encoding="utf-8")
    print(markdown, end="")
    return summary


def _dry_run(out: Path, cfg: C.Config, model: str | None, cap: float) -> int:
    try:
        start = project.materialize(out, _config_overrides(cfg, model))
        tasks = contracts.load_all(out / "notes")
        errors = contracts.validate_tasks(list(tasks.values()))
    except (OSError, ValueError, contracts.ContractError) as error:
        print(f"dry run could not materialize a valid notes project: {error}", file=sys.stderr)
        return 1
    if errors:
        print("notes plan is invalid:\n  " + "\n  ".join(errors), file=sys.stderr)
        return 1
    print(f"project: {out / 'notes'}")
    print(f"starting commit: {start}")
    print("steps: sync -> run notes -> land (until merged) -> promote -> merge promotion -> hidden checks")
    for role, value in _role_models(cfg, model).items():
        print(f"model {role}: {value}")
    print(f"budget: ${cap:.2f}")
    return 0


def main(a) -> int:
    started = time.monotonic()
    cap = float(a.max_cost)
    timeout = float(a.timeout)
    if not math.isfinite(cap) or cap <= 0 or not math.isfinite(timeout) or timeout <= 0:
        print("--max-cost and --timeout must be finite numbers greater than 0", file=sys.stderr)
        return 2
    try:
        invoking = factory.repo_root()
        cfg = C.load(invoking)
        project_cfg = C.load(project.REPO)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"tag-gate preflight: {error}", file=sys.stderr)
        return 2

    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = Path(a.out).expanduser().absolute() if a.out else cfg.home_dir() / "tag-gate" / stamp
    missing = _preflight(cfg, project_cfg, model=a.model, no_sandbox=a.no_sandbox)
    if a.dry_run:
        return _dry_run(out, cfg, a.model, cap)
    if missing:
        print("preflight failed: " + ", ".join(missing), file=sys.stderr)
        return 2

    home = out / "home"
    notes = out / "notes"
    logs = out / "logs"
    checks: list[dict] = []
    failed_step = None
    passed = False
    current_step = "sync"
    try:
        project.materialize(out, _config_overrides(cfg, a.model))
        tasks = contracts.load_all(notes)
        errors = contracts.validate_tasks(list(tasks.values()))
        if errors:
            raise GateFailure("sync", "notes plan is invalid: " + "; ".join(errors))
        notes_cfg = C.load(notes)
        logs.mkdir(parents=True, exist_ok=True)
        github.install(out / "bin", out / "github.json", out / "origin.git",
                       list(notes_cfg.unit_tests), notes_cfg.sandbox, not a.no_sandbox)
        env = _gate_env(out)
        deadline = started + timeout * 60

        code = _run_step("sync", [], notes=notes, env=env, home=home, logs=logs,
                         cap=cap, deadline=deadline)
        if code:
            raise GateFailure("sync", f"factory sync exited {code}; see logs/sync.log")

        current_step = "run"
        remaining = cap - _spend(home)
        if remaining <= 0:
            _stop_tasks(notes, env, logs)
            raise GateFailure("over_budget", "no budget remains for factory run")
        args = ["notes", "--max-cost", f"{remaining:.6f}"]
        if a.model:
            args += ["--model", a.model]
        if a.no_sandbox:
            args.append("--no-sandbox")
        code = _run_step("run", args, notes=notes, env=env, home=home, logs=logs,
                         cap=cap, deadline=deadline)
        if code:
            raise GateFailure("run", f"factory run exited {code}; see logs/run.log")

        current_step = "land"
        _land(notes, env, home, logs, cap, deadline, a.model, a.no_sandbox)

        current_step = "promote"
        args = []
        if a.model:
            args += ["--model", a.model]
        code = _run_step("promote", args, notes=notes, env=env, home=home, logs=logs,
                         cap=cap, deadline=deadline)
        if code:
            raise GateFailure("promote", f"factory promote exited {code}; see logs/promote.log")

        current_step = "merge"
        _merge_promotion(notes, env, out, deadline)

        current_step = "checks"
        cache = out / "cache"
        # Unsandboxed checks intentionally share the host, but never the caller's GitHub tokens.
        saved = {name: os.environ.pop(name) for name in _GITHUB_ENV if name in os.environ}
        try:
            scored = project.score(
                out / "origin.git", "main",
                lambda worktree: _DeadlineBox(
                    S.make(worktree, cache, sandbox=not a.no_sandbox, cfg=notes_cfg.sandbox), deadline),
                HIDDEN_COMMANDS)
        finally:
            os.environ.update(saved)
        checks = [asdict(command) for command in scored.commands]
        if time.monotonic() >= deadline:
            raise GateFailure("timed_out", "the hidden checks exceeded the gate timeout")
        if not scored.passed:
            raise GateFailure("checks", "one or more hidden checks failed")
        passed = True
        current_step = None
    except GateFailure as error:
        failed_step = error.step
        if error.detail:
            print(error.detail, file=sys.stderr)
    except Exception as error:
        failed_step = current_step or "checks"
        print(f"tag-gate {failed_step} failed: {type(error).__name__}: {error}", file=sys.stderr)
    finally:
        if out.exists():
            logs.mkdir(parents=True, exist_ok=True)
            _write_summary(out, home, started=started, cap=cap, passed=passed,
                           failed_step=None if passed else failed_step or current_step,
                           checks=checks)
    return 0 if passed else 1
