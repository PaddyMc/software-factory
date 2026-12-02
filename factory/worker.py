"""The foreground board worker: keep every selected plan moving, within one UTC-day budget."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import signal
import sys
import time
from pathlib import Path

from . import agents, contracts, gates, prices, scheduler
from . import config as C
from .config import Config
from .db import ACTIVE, DB, now, open_db, pid_alive
from .pipeline import Stopped

STARTABLE = ("queued", "conflict", "ci_failed", "changes_requested", "failed")
WORKER_FILE = "worker.json"


def selected_plans(root: Path, cfg: Config, names: list[str]) -> list[Path]:
    """Selected plan paths in file-name order, whether --plan was given or not."""
    paths = contracts.discover_plans(root, cfg)
    known = {p.stem for p in paths}
    for name in names:
        if name not in known:
            raise contracts.ContractError(f"{name} is not a plan (a plan's file name without .md)")
    return [p for p in paths if not names or p.stem in names]


def live_worker(home: Path) -> dict | None:
    """The live worker named by worker.json, or None (a dead or stale file is not a lock)."""
    path = home / WORKER_FILE
    try:
        data = json.loads(path.read_text())
        pid = int(data["pid"])
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        return None
    return data if pid_alive(pid) else None


def _money(value: float) -> str:
    return f"{value:.2f}"


def _preflight(root: Path, home: Path, cfg: Config, plans: list[Path], a: argparse.Namespace) -> bool:
    """Refuse unusable flows before any child starts, and identify models excluded from the budget."""
    from .cli import _refuse_test_step_without_paths

    models: dict[str, None] = {}
    try:
        for plan in plans:
            flow = cfg.flow_for(plan.stem, a.flow)
            if _refuse_test_step_without_paths(flow, cfg):
                return False
            step_models = agents.flow_models(root, flow, cfg, a.model)
            missing = agents.missing_keys(step_models, os.environ)
            if missing:
                print(f"flow {flow.name}: no provider key; set {', '.join(missing)} first", file=sys.stderr)
                return False
            models.update(dict.fromkeys(step_models.values()))
    except (C.ConfigError, contracts.ContractError) as e:
        print(e, file=sys.stderr)
        return False

    for model in models:
        if prices.per_token(model) is None:
            scheduler.say(f"warning: no price for {model}; its runs don't count toward --budget")
    return True


def _child_args(a: argparse.Namespace, task_id: str, flow: str, budget_left: float) -> list[str]:
    """The plan-run pass-through flags, with this task's flow and its current budget cap."""
    from .cli import _child_args

    child = argparse.Namespace(**vars(a))
    child.flow = flow
    if a.max_cost is None:
        cap = budget_left
    else:
        cap = min(float(a.max_cost), budget_left)
    child.max_cost = str(float(cap))
    args = _child_args(child)
    network_for = set((getattr(a, "network_for", "") or "").split(","))
    if task_id in network_for and "--network" not in args:
        args.append("--network")
    return args


class _WorkerFile:
    """Write worker.json only when its meaningful contents change."""

    def __init__(self, home: Path, a: argparse.Namespace, plans: list[str]):
        self.path = home / WORKER_FILE
        self.started_at = now()
        self.budget = float(a.budget)
        selected = getattr(a, "plan", None)
        self.plans = list(plans if selected is None else selected)
        self.previous: dict | None = None

    def update(self, state: str, detail: str) -> None:
        data = {
            "pid": os.getpid(),
            "started_at": self.started_at,
            "budget": self.budget,
            "plans": self.plans,
            "state": state,
            "detail": detail,
        }
        if data == self.previous:
            return
        data["updated_at"] = now()
        temporary = self.path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(data, indent=2) + "\n")
        temporary.replace(self.path)
        self.previous = data.copy()
        self.previous.pop("updated_at", None)

    def remove(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
        try:
            self.path.with_suffix(".json.tmp").unlink()
        except FileNotFoundError:
            pass


def _refresh_board(root: Path, db: DB) -> None:
    """The sync and GitHub refresh performed at the start and at every poll."""
    from .cli import _refresh

    db.sync(contracts.load_all(root))
    _refresh(db)


def _tasks(db: DB, plans: list[Path]) -> list:
    selected = {p.stem for p in plans}
    rows = [row for row in db.tasks() if Path(row["plan"]).stem in selected]
    by_id = {row["id"]: row for row in rows}
    ordered = []
    for plan in plans:
        tasks = [row for row in rows if Path(row["plan"]) == plan or Path(row["plan"]).stem == plan.stem]
        contracts_for_plan = [db.contract(row["id"]) for row in tasks]
        for task in contracts.plan_order(contracts_for_plan):
            if task.id in by_id:
                ordered.append(by_id[task.id])
    return ordered


def _running_elsewhere(row, running: dict) -> bool:
    return (row["id"] not in running and row["status"] in ACTIVE
            and row["pid"] is not None and pid_alive(row["pid"]))


def _ran_today(db: DB, row) -> bool:
    """Any run of this task started since 00:00 UTC today, whoever started it."""
    midnight = dt.datetime.now(dt.timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    return db.conn.execute(
        "SELECT 1 FROM runs WHERE task_id=? AND started_at>=? LIMIT 1",
        (row["id"], midnight.isoformat(timespec="seconds")),
    ).fetchone() is not None


def _startable(db: DB, cfg: Config, row, refused: set[str], running: dict) -> bool:
    return (row["status"] in STARTABLE and row["id"] not in refused and row["id"] not in running
            and (row["status"] != "failed" or not _ran_today(db, row))
            and not gates.manual_reason(db.contract(row["id"]), cfg)
            and not _running_elsewhere(row, running) and db.ready(row["id"]))


def _waiting_detail(db: DB, rows: list, refused: set[str], running: dict, started: set[str]) -> tuple[str, bool]:
    """Why this poll is idle. The bool says a process outside this worker is still running."""
    retries = sum(row["status"] == "failed" and _ran_today(db, row) for row in rows)
    suffix = f"; {retries} failed task(s) retry after 00:00 UTC" if retries else ""
    for row in rows:
        if _running_elsewhere(row, running):
            return f"{row['id']} is running elsewhere (pid {row['pid']}){suffix}", True

    open_prs = [row for row in rows if row["status"] == "pr_open" and row["pr_url"]
                 and row["id"] not in started]
    if open_prs:
        row = open_prs[0]
        if len(open_prs) == 1:
            return f"{row['id']}'s PR waits for a merge or a review: {row['pr_url']}{suffix}", False
        detail = ", ".join(f"{r['id']} ({r['pr_url']})" for r in open_prs)
        return f"PRs wait for a merge or a review: {detail}{suffix}", False

    for row in rows:
        if row["status"] not in STARTABLE or row["id"] in refused or _running_elsewhere(row, running):
            continue
        unmet = db.deps(db.contract(row["id"]))[1]
        if unmet:
            return f"{row['id']} waits for {', '.join(unmet)}{suffix}", False

    return f"selected plans have nothing left to run{suffix}", False


def _last_stderr(proc) -> str:
    stream = getattr(proc, "stderr", None)
    if stream is None:
        return ""
    try:
        lines = stream.read().splitlines()
        return next((line for line in reversed(lines) if line.strip()), "")
    except (OSError, ValueError):
        return ""
    finally:
        try:
            stream.close()
        except (OSError, ValueError):
            pass


def _reap(db: DB, running: dict, refused: set[str]) -> None:
    for task_id, proc in list(running.items()):
        if proc.poll() is None:
            continue
        running.pop(task_id)
        row = db.task(task_id)
        status = row["status"] if row is not None else "unknown"
        scheduler.say(f"done  {task_id}: {status}")
        if status == "queued":
            refused.add(task_id)
            reason = _last_stderr(proc)
            if reason:
                scheduler.say(f"{task_id} stayed queued; {reason}")
        else:
            _last_stderr(proc)


def _stop_children(running: dict) -> None:
    for proc in running.values():
        if proc.poll() is None:
            proc.terminate()
    for proc in running.values():
        if proc.poll() is None:
            proc.wait()


def run(root: Path, home: Path, a: argparse.Namespace, launch=None, clock=time.monotonic,
        sleep=time.sleep) -> int:
    """Run selected plans until idle or stopped; task children are the same as `factory run TASK --quiet`."""
    try:
        cfg = C.load(root)
        plans = selected_plans(root, cfg, a.plan)
    except (C.ConfigError, contracts.ContractError) as e:
        print(e, file=sys.stderr)
        return 1

    home.mkdir(parents=True, exist_ok=True)
    current = live_worker(home)
    if current is not None:
        print(f"a worker is already running on this board (pid {current['pid']}); factory stop worker stops it",
              file=sys.stderr)
        return 1
    if not _preflight(root, home, cfg, plans, a):
        return 1

    state_file = _WorkerFile(home, a, [p.stem for p in plans])
    state_file.update("waiting", "starting up")
    db = open_db(home)
    launch = launch or scheduler.default_launch(root)
    running: dict[str, object] = {}
    refused: set[str] = set()
    started: set[str] = set()
    budget_blocked = False
    last_waiting: str | None = None
    previous_term = signal.getsignal(signal.SIGTERM)

    def _stopped(signum, frame):
        raise Stopped("stopped by factory stop worker")

    signal.signal(signal.SIGTERM, _stopped)
    try:
        _refresh_board(root, db)
        next_poll = clock() + a.poll
        polled = False
        while True:
            if clock() >= next_poll:
                _refresh_board(root, db)
                if not a.plan:
                    plans = selected_plans(root, cfg, [])
                next_poll = clock() + a.poll
                polled = True

            _reap(db, running, refused)
            rows = _tasks(db, plans)
            spent = db.spent_today()
            over_budget = spent >= float(a.budget)
            if over_budget and not budget_blocked:
                scheduler.say(f"budget reached: ${_money(spent)} of ${_money(float(a.budget))} today; "
                              "starting nothing until 00:00 UTC")
            budget_blocked = over_budget

            while len(running) < a.parallel and not over_budget:
                rows = _tasks(db, plans)
                ready = [row for row in rows if _startable(db, cfg, row, refused, running)]
                if not ready:
                    break
                row = ready[0]
                spent = db.spent_today()
                if spent >= float(a.budget):
                    over_budget = budget_blocked = True
                    scheduler.say(f"budget reached: ${_money(spent)} of ${_money(float(a.budget))} today; "
                                  "starting nothing until 00:00 UTC")
                    break
                try:
                    flow = cfg.flow_for(Path(row["plan"]).stem, a.flow)
                    args = _child_args(a, row["id"], flow.name, float(a.budget) - spent)
                    stacked = db.deps(db.contract(row["id"]))[0]
                    proc = launch(row["id"], args)
                except (OSError, C.ConfigError, contracts.ContractError) as e:
                    scheduler.say(f"start {row['id']} failed: {e}")
                    refused.add(row["id"])
                    break
                running[row["id"]] = proc
                started.add(row["id"])
                scheduler.say(f"start  {row['id']}" + (f" (stacked on {', '.join(stacked)})" if stacked else ""))
                if row["status"] == "failed":
                    note = (row["note"] or "").splitlines()[0][:140] if row["note"] else ""
                    scheduler.say(f"retry  {row['id']} (failed: {note})")

            rows = _tasks(db, plans)
            can_start = any(_startable(db, cfg, row, refused, running) for row in rows)
            detail, external = _waiting_detail(db, rows, refused, running, started)
            if over_budget:
                state = "budget"
                last_waiting = None
                detail = (f"budget reached: ${_money(spent)} of ${_money(float(a.budget))} today; "
                          "starting nothing until 00:00 UTC")
            elif running:
                state = "working"
                last_waiting = None
                detail = "running " + ", ".join(running)
            else:
                state = "waiting"
                if detail != last_waiting:
                    scheduler.say(f"waiting: {detail}")
                    last_waiting = detail
            state_file.update(state, detail)

            waiting_for_pr = any(row["status"] == "pr_open" and row["pr_url"]
                                 and row["id"] not in started for row in rows)
            if a.until_idle and not running and not can_start and not external:
                if polled or not waiting_for_pr:
                    return 0
            remaining = max(0.001, next_poll - clock())
            sleep(min(5, remaining))
    except Stopped:
        _stop_children(running)
        return 1
    except KeyboardInterrupt:
        # As in a plan run, Ctrl-C leaves task runs alive so their PRs can still be opened.
        return 0
    finally:
        signal.signal(signal.SIGTERM, previous_term)
        db.close()
        state_file.remove()
