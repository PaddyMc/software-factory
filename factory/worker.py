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

from . import agents, contracts, gates, prices, runlock, scheduler
from . import config as C
from .config import Config
from .db import ACTIVE, DB, now, open_db, pid_alive
from .pipeline import PipelineError, Stopped, git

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


def _checkout_branch(root: Path) -> str:
    """The branch checked out at root, or the empty string for a detached HEAD."""
    return git(root, "symbolic-ref", "--quiet", "--short", "HEAD", check=False)


class _CheckoutUpdate:
    """A fast-forward to origin's trunk, held until every live task run has finished."""

    def __init__(self, root: Path, trunk: str):
        self.root, self.trunk = root, trunk
        self.pending: tuple[str, str, int] | None = None
        self.reasons: set[str] = set()

    def _not_updating(self, detail: str) -> None:
        self.pending = None
        reason = f"not updating {self.trunk}: {detail}"
        if reason not in self.reasons:
            scheduler.say(reason)
            self.reasons.add(reason)

    def poll(self, fetch: bool = True) -> None:
        """Fetch the trunk and retain an update only when it is a clean fast-forward."""
        self.pending = None
        if fetch:
            try:
                git(self.root, "fetch", "-q", "origin", self.trunk)
            except PipelineError as e:
                error = " ".join(str(e).splitlines())
                self._not_updating(f"can't reach origin ({error})")
                return

        branch = _checkout_branch(self.root) or "HEAD"
        if branch != self.trunk:
            self._not_updating(f"the checkout is on {branch}")
            return
        if git(self.root, "status", "--porcelain", "--untracked-files=no"):
            self._not_updating("the checkout has changes to tracked files")
            return

        remote = f"origin/{self.trunk}"
        local = int(git(self.root, "rev-list", "--count", f"{remote}..HEAD"))
        if local:
            self._not_updating(f"it has {local} commit(s) origin doesn't")
            return
        old = git(self.root, "rev-parse", "HEAD")
        new = git(self.root, "rev-parse", remote)
        ahead = int(git(self.root, "rev-list", "--count", f"{old}..{new}"))
        if ahead:
            self.pending = (old, new, ahead)

    def merge(self) -> list[str]:
        """Apply the retained fast-forward and return the paths it changed."""
        old, new, ahead = self.pending
        changed = git(self.root, "diff", "--name-only", old, new).splitlines()
        git(self.root, "merge", "--ff-only", f"origin/{self.trunk}")
        self.pending = None
        scheduler.say(f"updated {self.trunk}: {old[:12]}..{new[:12]} ({ahead} commits)")
        return changed


def _live_task_runs(db: DB, running: dict) -> set[str]:
    """Every task with a live child here or elsewhere, across the whole board."""
    live = {task_id for task_id, proc in running.items() if proc.poll() is None}
    live.update(row["id"] for row in db.tasks() if _running_elsewhere(db, row, running))
    return live


def _factory_package_changed(root: Path, package_dir: Path, changed: list[str]) -> bool:
    """Whether an update touched an editable factory package inside this checkout."""
    try:
        relative = package_dir.resolve().relative_to(root.resolve())
    except ValueError:
        return False
    prefix = relative.as_posix().rstrip("/") + "/"
    return any(path.startswith(prefix) for path in changed)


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


def _running_elsewhere(db: DB, row, running: dict) -> bool:
    """A live run this worker didn't start, including one still `queued` before its first agent."""
    return row["id"] not in running and (
        row["status"] in ACTIVE and row["pid"] is not None and pid_alive(row["pid"])
        or row["status"] in STARTABLE and runlock.running(db.path.parent, row["id"]))


def _ran_today(db: DB, row) -> bool:
    """Any run or failed claim since 00:00 UTC today, on this board or another."""
    midnight = dt.datetime.now(dt.timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    if row["claim_failed_at"]:
        try:
            failed_at = dt.datetime.fromisoformat(row["claim_failed_at"].replace("Z", "+00:00"))
            failed_at = failed_at.replace(tzinfo=dt.timezone.utc) if failed_at.tzinfo is None else failed_at
            if failed_at.astimezone(dt.timezone.utc) >= midnight:
                return True
        except ValueError:
            pass
    return db.conn.execute(
        "SELECT 1 FROM runs WHERE task_id=? AND started_at>=? LIMIT 1",
        (row["id"], midnight.isoformat(timespec="seconds")),
    ).fetchone() is not None


def _startable(db: DB, cfg: Config, row, refused: set[str], running: dict, claim_lost: set[str]) -> bool:
    return (row["status"] in STARTABLE and scheduler.live_claim(row) is None
            and row["id"] not in refused and row["id"] not in running and row["id"] not in claim_lost
            and (row["status"] != "failed" or not _ran_today(db, row))
            and not gates.manual_reason(db.contract(row["id"]), cfg)
            and not _running_elsewhere(db, row, running) and db.ready(row["id"]))


def _waiting_detail(db: DB, rows: list, refused: set[str], running: dict, started: set[str]) -> tuple[str, bool]:
    """Why this poll is idle. The bool says a process outside this worker is still running."""
    retries = sum(row["status"] == "failed" and _ran_today(db, row) for row in rows)
    claimed = sum(scheduler.live_claim(row) is not None for row in rows)
    suffix = f"; {retries} failed task(s) retry after 00:00 UTC" if retries else ""
    suffix += f"; {claimed} task(s) claimed by other boards" if claimed else ""
    for row in rows:
        if _running_elsewhere(db, row, running):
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
        if row["status"] not in STARTABLE or row["id"] in refused or _running_elsewhere(db, row, running):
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


def _reap(db: DB, running: dict, refused: set[str], claim_lost: set[str]) -> None:
    for task_id, proc in list(running.items()):
        if proc.poll() is None:
            continue
        running.pop(task_id)
        row = db.task(task_id)
        if proc.returncode == 75:
            note = (row["note"] or "").splitlines()[0] if row is not None and row["note"] else ""
            reason = _last_stderr(proc)
            scheduler.say(f"claimed  {task_id}: {note or reason or 'claim lost'}")
            claim_lost.add(task_id)                 # retry only after a poll has refreshed the claim
            continue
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
        sleep=time.sleep, execv=os.execv, package_dir: Path | None = None) -> int:
    """Run selected plans until idle or stopped; task children are the same as `factory run TASK --quiet`."""
    trunk = a.base or _checkout_branch(root)
    if not trunk:
        print("the checkout has no branch checked out: check out the trunk or pass --base", file=sys.stderr)
        return 1
    try:
        cfg = C.load(root)
        plans = selected_plans(root, cfg, a.plan)
    except (C.ConfigError, contracts.ContractError) as e:
        print(e, file=sys.stderr)
        return 1

    home.mkdir(parents=True, exist_ok=True)
    # execv keeps the pid and worker.json, so the restarted image is not a second worker.
    current = live_worker(home)
    if current is not None and int(current["pid"]) != os.getpid():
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
    claim_lost: set[str] = set()
    started: set[str] = set()
    budget_blocked = False
    last_waiting: str | None = None
    checkout = _CheckoutUpdate(root, trunk)
    package_dir = package_dir or Path(__file__).parent
    previous_term = signal.getsignal(signal.SIGTERM)

    def _load_board() -> None:
        nonlocal plans
        _refresh_board(root, db)
        claim_lost.clear()
        if not a.plan:
            plans = selected_plans(root, cfg, [])

    def _finish_update() -> bool:
        """Merge and sync as soon as the board has drained; restart on new editable code."""
        if checkout.pending is None or _live_task_runs(db, running):
            return False
        checkout.poll(fetch=False)       # nothing may have made the checkout unsafe while it drained
        if checkout.pending is None:
            return False
        try:
            changed = checkout.merge()
        except PipelineError as e:
            error = " ".join(str(e).splitlines())
            checkout._not_updating(f"merge failed ({error})")
            return False
        _load_board()
        if "pyproject.toml" in changed or "uv.lock" in changed:
            scheduler.say("pyproject.toml or uv.lock changed: reinstall the factory if its dependencies changed")
        if _factory_package_changed(root, package_dir, changed):
            scheduler.say("restarting on the updated factory code")
            execv(sys.argv[0], list(sys.argv))
        return True

    def _stopped(signum, frame):
        raise Stopped("stopped by factory stop worker")

    signal.signal(signal.SIGTERM, _stopped)
    try:
        checkout.poll()
        if not _finish_update():
            _load_board()
        next_poll = clock() + a.poll
        polled = False
        while True:
            if clock() >= next_poll:
                checkout.poll()
                if not _finish_update():
                    _load_board()
                next_poll = clock() + a.poll
                polled = True

            _reap(db, running, refused, claim_lost)
            _finish_update()
            draining = checkout.pending is not None
            rows = _tasks(db, plans)
            spent = db.spent_today()
            over_budget = spent >= float(a.budget)
            if over_budget and not budget_blocked:
                scheduler.say(f"budget reached: ${_money(spent)} of ${_money(float(a.budget))} today; "
                              "starting nothing until 00:00 UTC")
            budget_blocked = over_budget

            while not draining and len(running) < a.parallel and not over_budget:
                rows = _tasks(db, plans)
                ready = [row for row in rows if _startable(db, cfg, row, refused, running, claim_lost)]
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
            can_start = any(_startable(db, cfg, row, refused, running, claim_lost) for row in rows)
            detail, external = _waiting_detail(db, rows, refused, running, started)
            if draining:
                state = "draining"
                last_waiting = None
                ahead = checkout.pending[2]
                live = len(_live_task_runs(db, running))
                detail = (f"origin/{trunk} is {ahead} commit(s) ahead; updating once {live} "
                          "task run(s) finish")
            elif over_budget:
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
            if a.until_idle and not draining and not running and not can_start and not external:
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
