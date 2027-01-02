"""`factory start`: the worker that runs the board's ready tasks across every plan until stopped.

The loop is driven through `factory.worker.run(root, home, a, launch, clock, sleep)` — the same
seam `factory.scheduler.run` gives the plan-run tests (tests/test_scheduler.py):

    worker.run(root, home, a, launch=None, clock=time.monotonic, sleep=time.sleep) -> exit code

`root` is the checkout, `home` is $FACTORY_HOME, and `a` carries the `factory start` flags as the
CLI's parser produces them: budget, plan (a list), parallel, poll, until_idle, base, flow, model,
max_cost, max_attempts, network_for, skip_gates and no_sandbox, plus the run flags a plan run
passes to its children (network, no_pr, full_e2e, notify), off by default. `launch` starts one
child `factory run TASK --quiet` process, exactly as scheduler.default_launch does; the tests
replace it to watch what the worker starts. `clock`/`sleep` are the worker's sense of time, so a
test steps through polls and 5-second checks without waiting.

Updating the checkout (devbox-t04) adds two parameters of the same kind: `execv` (default
os.execv) is the process replacement of a restart — the worker calls `execv(path, args)` with the
same command line it was started with, so its pid and worker.json carry over — and `package_dir`
(default: the directory of the factory package this worker runs from) is where that package
lives, so a test can stand an editable install inside its checkout:

    worker.run(root, home, a, launch=None, clock=time.monotonic, sleep=time.sleep,
               execv=os.execv, package_dir=None) -> exit code
"""

import argparse
import datetime as dt
import io
import itertools
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from factory import agents, claims, contracts, worker
from factory.cli import main
from factory.db import open_db
from factory.pipeline import stopped_note

from conftest import DEMO_CONFIG, git, plan_text

_PR = itertools.count(1)          # every fake child's PR gets its own url


# --------------------------------------------------------------- plans and config

def _task(tid, deps=(), verification=("true",)):
    """One contract, as a plan's yaml block carries it."""
    cmds = ", ".join(f'"{v}"' for v in verification)
    return (f"- id: {tid}\n  goal: \"Do {tid}\"\n  spec_refs: []\n  depends_on: [{', '.join(deps)}]\n"
            f"  non_goals: []\n  acceptance: [\"{tid} done\"]\n  verification: [{cmds}]\n"
            f"  risk: low\n")


def _plans(repo, **files):
    """Replace the checkout's plans with `files` (plan name -> yaml body), committed and pushed."""
    plans = repo / "docs/plans"
    for old in plans.rglob("*.md"):
        old.unlink()
    for name, body in files.items():
        path = plans / name / f"{name}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(plan_text(body))
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "plans for the worker")
    git(repo, "push", "-q", "origin", "main")
    return sorted(files)


def _add_plan(repo, name, body):
    """Add one plan to the checkout (committed and pushed), leaving the other plans alone."""
    path = repo / "docs/plans" / name / f"{name}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(plan_text(body))
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", f"plan {name}")
    git(repo, "push", "-q", "origin", "main")


def _config(repo, tail=""):
    """Rewrite .factory/config.yaml as DEMO_CONFIG plus `tail`, committed and pushed."""
    (repo / ".factory/config.yaml").write_text(DEMO_CONFIG + tail)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "config for the worker")
    git(repo, "push", "-q", "origin", "main")


def _sha(repo):
    return git(repo, "rev-parse", "HEAD")


def _load(repo, home):
    """Load every contract into the board, as `factory sync` does."""
    db = open_db(home)
    db.sync(contracts.load_all(repo))
    return db


def _args(**over):
    """The `factory start` flags the worker reads, as the CLI's parser produces them."""
    a = argparse.Namespace(budget=8.0, plan=[], parallel=3, poll=120.0, until_idle=True,
                           base=None, flow=None, model=None, max_cost=None, max_attempts=3,
                           network_for=None, skip_gates="", no_sandbox=False,
                           network=False, no_pr=False, full_e2e=False, notify=False)
    for k, v in over.items():
        setattr(a, k, v)
    return a


def _cli(argv):
    """main()'s exit code, with argparse's own error exit (SystemExit) unfolded."""
    try:
        return main(argv)
    except SystemExit as e:
        return int(e.code or 0)


@pytest.fixture
def provider_keys(monkeypatch):
    """Every provider's key set, so the worker doesn't refuse to start over a missing one."""
    for var in agents.PROVIDER_KEYS.values():
        monkeypatch.setenv(var, "x")


@pytest.fixture
def priced(home):
    """A cached OpenRouter price for the default flow's model, so its runs count toward --budget."""
    cache = home / "cache" / "openrouter-prices-v2.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"z-ai/glm-5.3": {"prompt": 1e-6, "completion": 2e-6}}))
    return cache


@pytest.fixture
def board(repo, home, fake_gh, provider_keys, monkeypatch):
    """A checked-out repo with cwd inside it, and the (empty) board at $FACTORY_HOME."""
    monkeypatch.chdir(repo)
    return open_db(home)


# --------------------------------------------------------------- the fake clock

class Halted(Exception):
    """Raised by the fake clock to stop a worker that would otherwise run forever in a test."""


class Clock:
    """The worker's sense of time: each sleep advances it, and a hook runs between its checks."""

    def __init__(self, on_sleep=None, horizon=900.0, real_budget=90.0):
        self.t = 0.0
        self.slept = []
        self.on_sleep = on_sleep
        self.horizon = horizon
        self.deadline = time.monotonic() + real_budget

    def time(self):
        if time.monotonic() > self.deadline:
            raise Halted("the worker outlasted this test's real-time budget")
        return self.t

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.t += max(0.0, seconds)
        if self.on_sleep is not None:
            self.on_sleep(self)
        if self.t > self.horizon or time.monotonic() > self.deadline:
            raise Halted(f"the worker was still going at t={self.t:.0f}s")


def _chain(*hooks):
    def on_sleep(clock):
        for hook in hooks:
            hook(clock)
    return on_sleep


def _do_at(when, act):
    """A sleep hook running `act` once the fake clock reaches `when` (between two checks)."""
    done = []

    def on_sleep(clock):
        if clock.t >= when and not done:
            done.append(True)
            act()
    return on_sleep


def _halt_at(when):
    """A sleep hook stopping the worker (Halted) once the fake clock reaches `when`."""
    def on_sleep(clock):
        if clock.t >= when:
            raise Halted(f"halted at t={clock.t:.0f}s")
    return on_sleep


def _signal_at(when, sig):
    """A sleep hook sending this process `sig` once the fake clock reaches `when`, as a stop would."""
    sent = []

    def on_sleep(clock):
        if clock.t >= when and not sent:
            sent.append(True)
            os.kill(os.getpid(), sig)
    return on_sleep


def _watcher(home):
    """A sleep hook collecting worker.json as the worker rewrites it, so a test can see its state."""
    seen = []

    def on_sleep(clock):
        p = home / "worker.json"
        if p.is_file():
            try:
                seen.append(json.loads(p.read_text()))
            except ValueError:
                pass
    return on_sleep, seen


# --------------------------------------------------------------- the fake children

class Child:
    """A fake `factory run TASK --quiet` child process.

    It claims its task as a real child does, runs for `seconds` of fake time, then ends on the
    board as `outcome` says: "pr" (a PR, stacked on the task's open dependencies), "failed", or
    "queued" (refused before it began: the task stays queued and the child's stderr says why), or
    "claimed" (it lost the claim race: exit 75, the task staying queued with the claim's note).
    """

    def __init__(self, db, clock, task_id, args, sha, seconds=10.0, outcome="pr", cost=None,
                 stderr="", note=""):
        self.db, self.clock, self.task_id, self.args = db, clock, task_id, args
        self.sha = sha
        self.launched_at, self.ends_at = clock.t, clock.t + seconds
        self.outcome, self.cost, self.note = outcome, cost, note
        self.terminated = False
        self.finished_at, self.returncode = None, None
        self.stderr = io.StringIO(stderr)
        if outcome in ("queued", "claimed"):   # a refused or claim-losing child never claims its task
            self.run_id = None
        else:
            self.run_id = db.start_run(task_id, "build", 1, model="openrouter:z-ai/glm-5.3")
            db.claim(task_id, os.getpid())
            db.update(task_id, status="building")

    def poll(self):
        if self.returncode is None and self.clock.t >= self.ends_at:
            self._finish()
        return self.returncode

    def _finish(self):
        if self.returncode is not None:
            return
        self.finished_at = self.clock.t
        if self.outcome == "queued":     # refused: the task stays queued, the stderr explains
            self.returncode = 1
            return
        if self.outcome == "claimed":    # the race was lost: exit 75, as claims.ClaimLost does
            self.db.update(self.task_id, note=self.note, progress=None)
            self.returncode = 75
            return
        if self.run_id is not None:
            self.db.finish_run(self.run_id, "committed")
            if self.cost is not None:
                self.db.conn.execute("UPDATE runs SET cost_usd=? WHERE id=?", (self.cost, self.run_id))
                self.db.conn.commit()
        if self.outcome == "pr":
            fields = dict(status="pr_open", pr_url=f"https://github.test/pr/{next(_PR)}",
                           candidate_sha=self.sha, progress=None)
            stacks = self.db.deps(self.db.contract(self.task_id))[0]
            if stacks:
                fields["stacked_on"] = ",".join(stacks)
            if self.cost is not None:
                fields["cost_usd"] = self.cost
            self.db.update(self.task_id, **fields)
            self.returncode = 0
        else:
            fields = dict(status="failed", note=f"{self.task_id} failed", progress=None)
            if self.cost is not None:
                fields["cost_usd"] = self.cost
            self.db.update(self.task_id, **fields)
            self.returncode = 1

    def terminate(self):
        """SIGTERM, as `factory stop` sends it: the child ends its task failed, with the stop note."""
        self.terminated = True
        if self.returncode is None:
            self.finished_at = self.clock.t
            self.db.update(self.task_id, status="failed", progress=None, note=stopped_note())
            self.returncode = 1

    def wait(self, timeout=None):
        self.poll()
        return self.returncode if self.returncode is not None else 0


class Launcher:
    """launch(task_id, args) as the worker calls it: one recorded fake child per task it starts."""

    def __init__(self, db, clock, sha, seconds=10.0, outcome="pr", cost=None, stderr="", note=""):
        self.db, self.clock, self.sha = db, clock, sha
        self.seconds, self.outcome, self.cost, self.stderr = seconds, outcome, cost, stderr
        self.note = note
        self.children = []
        self.overrides = {}              # task id -> per-child seconds/outcome/cost/stderr/note

    def __call__(self, task_id, args):
        over = self.overrides.get(task_id, {})
        child = Child(self.db, self.clock, task_id, args, self.sha,
                      seconds=over.get("seconds", self.seconds),
                      outcome=over.get("outcome", self.outcome),
                      cost=over.get("cost", self.cost),
                      stderr=over.get("stderr", self.stderr),
                      note=over.get("note", self.note))
        self.children.append(child)
        return child

    @property
    def started(self):
        return [c.task_id for c in self.children]

    def child(self, task_id):
        return next(c for c in self.children if c.task_id == task_id)

    def args(self, task_id):
        return self.child(task_id).args


# --------------------------------------------------------------- assertion helpers

def _flag(args, flag):
    """The value after `flag` in the child args the worker built, or None when it is absent."""
    return args[args.index(flag) + 1] if flag in args else None


def _events(out, word, task):
    """The worker's timestamped `word  TASK` lines: one per event, as a plan run logs them."""
    return [ln for ln in out.splitlines() if re.match(rf"\d\d:\d\d:\d\d {word}\s+{task}\b", ln)]


def _waiting_lines(out):
    """The worker's lines saying what it waits for, and its line when nothing is left to run."""
    return [ln for ln in out.splitlines()
            if re.search(r"waiting", ln, re.I) or "nothing left to run" in ln]


def _said(capsys):
    captured = capsys.readouterr()
    return captured.out + captured.err


def _overlap(children):
    """How many of `children` were running as each one launched: the worker's peak concurrency."""
    return [sum(1 for c in children
                if c.launched_at <= o.launched_at <
                (c.finished_at if c.finished_at is not None else c.ends_at))
            for o in children]


# --------------------------------------------------------------- the worker loop

def test_start_runs_ready_tasks_across_plans_up_to_parallel(repo, home, board, capsys, monkeypatch,
                                                             tmp_path):
    """Every plan's ready tasks start — plans in file-name order, each plan's tasks in dependency
    order — up to --parallel at once, and each ends with a PR. --plan picks which plans run."""
    _plans(repo, alpha=_task("a-t01") + _task("a-t02"), beta=_task("b-t01"))
    clock = Clock()
    launcher = Launcher(board, clock, sha=_sha(repo), seconds=10.0)
    assert worker.run(repo, home, _args(budget=100.0, parallel=2), launch=launcher,
                      clock=clock.time, sleep=clock.sleep) == 0
    out = capsys.readouterr().out

    assert launcher.started == ["a-t01", "a-t02", "b-t01"]      # alpha before beta, in plan order
    assert max(_overlap(launcher.children)) == 2                # never more than --parallel at once
    for tid in ("a-t01", "a-t02", "b-t01"):
        assert len(_events(out, "start", tid)) == 1              # one timestamped line per event
        done = _events(out, "done", tid)
        assert len(done) == 1 and "pr_open" in done[0]
        row = open_db(home).task(tid)
        assert row["status"] == "pr_open" and row["pr_url"]
    assert not (home / "worker.json").exists()                   # gone once the worker exits

    # --plan selects: only the named plans' tasks run, and the worker is idle once they have.
    home2 = tmp_path / "second-board"
    home2.mkdir()
    monkeypatch.setenv("FACTORY_HOME", str(home2))
    db2 = _load(repo, home2)
    clock2 = Clock()
    clock2, launch2 = Clock(), Launcher(db2, clock2, sha=_sha(repo))
    clock2 = launch2.clock
    capsys.readouterr()
    assert worker.run(repo, home2, _args(budget=100.0, parallel=2, plan=["beta"]),
                      launch=launch2, clock=clock2.time, sleep=clock2.sleep) == 0
    out2 = capsys.readouterr().out
    assert launch2.started == ["b-t01"] and "nothing left to run" in out2
    assert db2.task("a-t01")["status"] == "queued"               # not selected: never started


def test_each_task_gets_its_plans_flow_and_a_max_cost_within_the_budget(repo, home, board, capsys):
    """Each child runs on its plan's flow (Config.flow_for; --flow overrides it) with the
    pass-through flags, and its --max-cost is the smaller of --max-cost and the budget left at
    that moment — the budget left alone when --max-cost isn't given."""
    _config(repo, "plan_flows:\n  alpha: solo\n  delta: solo\n  zeta: solo\n"
                  "flow: default\n"          # every flow the run names is configured: none is built in
                  "flows:\n  solo:\n    - build\n    - review\n    - verify\n"
                  "  default: [plan, build, review, gates, verify]\n")
    _plans(repo, alpha=_task("a-t01"), beta=_task("b-t01"), gamma=_task("c-t01"),
           delta=_task("d-t01"), zeta=_task("z-t01"))
    board.sync(contracts.load_all(repo))
    # c-t01 was run to a PR earlier today, by whoever: $3 of today's budget is already spent.
    rid = board.start_run("c-t01", "build", 1, model="openrouter:z-ai/glm-5.3")
    board.finish_run(rid, "committed")
    board.conn.execute("UPDATE runs SET cost_usd=3.0 WHERE id=?", (rid,))
    board.conn.commit()
    board.update("c-t01", status="pr_open", pr_url="https://github.test/pr/older", cost_usd=3.0)

    # --flow overrides every task's plan flow; without --max-cost the budget left caps the child.
    clock = Clock()
    launcher = Launcher(board, clock, sha=_sha(repo), seconds=5.0, cost=1.0)
    assert worker.run(repo, home, _args(budget=8.0, plan=["zeta"], flow="default"),
                      launch=launcher, clock=clock.time, sleep=clock.sleep) == 0
    assert launcher.started == ["z-t01"]
    assert _flag(launcher.args("z-t01"), "--flow") == "default"      # the override, not zeta's solo
    assert float(_flag(launcher.args("z-t01"), "--max-cost")) == 5.0  # 8 budgeted - 3 spent today

    # Each plan's own flow, and --max-cost shrinking as the day's spend grows.
    clock = Clock()
    launcher = Launcher(board, clock, sha=_sha(repo), seconds=5.0, cost=2.0)
    launcher.overrides["b-t01"] = {"cost": 1.0}
    launcher.overrides["d-t01"] = {"cost": 0.5}
    a = _args(budget=8.0, plan=["alpha", "beta", "delta"], parallel=1, max_cost=10.0,
              max_attempts=2, base="main", skip_gates="unit_tests", no_sandbox=True,
              network_for="b-t01")
    assert worker.run(repo, home, a, launch=launcher, clock=clock.time, sleep=clock.sleep) == 0
    assert launcher.started == ["a-t01", "b-t01", "d-t01"]          # plans in file-name order
    assert _flag(launcher.args("a-t01"), "--flow") == "solo"        # plan_flows: alpha -> solo
    assert _flag(launcher.args("b-t01"), "--flow") == "default"    # beta: the config's fallback
    assert _flag(launcher.args("d-t01"), "--flow") == "solo"
    assert float(_flag(launcher.args("a-t01"), "--max-cost")) == 4.0   # min(10, 8 - 4 spent)
    assert float(_flag(launcher.args("b-t01"), "--max-cost")) == 2.0   # min(10, 8 - 6 spent)
    assert float(_flag(launcher.args("d-t01"), "--max-cost")) == 1.0   # min(10, 8 - 7 spent)
    for tid in ("a-t01", "b-t01", "d-t01"):
        args = launcher.args(tid)
        assert _flag(args, "--max-attempts") == "2"
        assert _flag(args, "--base") == "main"
        assert _flag(args, "--skip-gates") == "unit_tests"
        assert "--no-sandbox" in args
    assert "--network" in launcher.args("b-t01") and "--network" not in launcher.args("a-t01")


def test_network_reaches_every_child_once(repo, home, board, capsys):
    """--network gives every child --network, once, even for a task --network-for also names.
    (--network-for alone is the test above's: only its named tasks get network.)"""
    _plans(repo, alpha=_task("a-t01"), beta=_task("b-t01"))
    board.sync(contracts.load_all(repo))
    clock = Clock()
    launcher = Launcher(board, clock, sha=_sha(repo), seconds=5.0)
    assert worker.run(repo, home, _args(budget=100.0, network=True, network_for="b-t01"),
                      launch=launcher, clock=clock.time, sleep=clock.sleep) == 0
    assert launcher.started == ["a-t01", "b-t01"]
    for tid in ("a-t01", "b-t01"):
        assert launcher.args(tid).count("--network") == 1


def test_dependents_start_once_their_dependency_has_a_pr(repo, home, board, capsys, monkeypatch,
                                                         tmp_path):
    """A dependent starts only once its dependency has an open PR, stacked on it; while the
    dependency sits failed for the day, the worker starts nothing and names the wait."""
    _plans(repo, alpha=_task("a-t01") + _task("a-t02", deps=("a-t01",)))
    clock = Clock()
    launcher = Launcher(board, clock, sha=_sha(repo), seconds=10.0)
    assert worker.run(repo, home, _args(budget=50.0), launch=launcher,
                      clock=clock.time, sleep=clock.sleep) == 0
    out = capsys.readouterr().out
    dep, kid = launcher.child("a-t01"), launcher.child("a-t02")
    assert launcher.started == ["a-t01", "a-t02"]
    assert kid.launched_at >= dep.finished_at            # only once the dependency has its PR
    assert "stacked on a-t01" in _events(out, "start", "a-t02")[0]
    assert open_db(home).task("a-t02")["stacked_on"] == "a-t01"

    # The dependency failed today: the dependent waits for it, its retry waits for tomorrow, and
    # nothing at all starts.
    home2 = tmp_path / "waiting-board"
    home2.mkdir()
    monkeypatch.setenv("FACTORY_HOME", str(home2))
    db2 = _load(repo, home2)
    rid = db2.start_run("a-t01", "build", 1, model="openrouter:z-ai/glm-5.3")   # it failed today
    db2.claim("a-t01", os.getpid())
    db2.finish_run(rid, "failed")
    db2.update("a-t01", status="failed", note="the build failed")
    clock2 = Clock()
    clock2, launch2 = Clock(), Launcher(db2, clock2, sha=_sha(repo))
    clock2 = launch2.clock
    capsys.readouterr()
    assert worker.run(repo, home2, _args(budget=50.0), launch=launch2,
                      clock=clock2.time, sleep=clock2.sleep) == 0
    lines = _waiting_lines(capsys.readouterr().out)
    assert launch2.started == []                # a task that failed today isn't started again today
    assert len(lines) == 1 and "a-t02" in lines[0] and "a-t01" in lines[0]
    assert lines[0].endswith("1 failed task(s) retry after 00:00 UTC")


def test_open_prs_that_need_rework_are_started(repo, home, board, capsys):
    """conflict, ci_failed and changes_requested tasks are startable: the worker runs each."""
    _plans(repo, alpha=_task("a-t01") + _task("a-t02") + _task("a-t03"))
    board.sync(contracts.load_all(repo))
    sha = _sha(repo)
    for tid, status in (("a-t01", "conflict"), ("a-t02", "ci_failed"), ("a-t03", "changes_requested")):
        board.update(tid, status=status, pr_url=f"https://github.test/pr/{tid}",
                     candidate_sha=sha, base_ref="main", base_sha=sha, note=f"{tid}: {status}")
    clock = Clock()
    launcher = Launcher(board, clock, sha=sha, seconds=5.0)
    assert worker.run(repo, home, _args(budget=50.0), launch=launcher,
                      clock=clock.time, sleep=clock.sleep) == 0
    out = capsys.readouterr().out
    assert launcher.started == ["a-t01", "a-t02", "a-t03"]
    for tid in ("a-t01", "a-t02", "a-t03"):
        assert len(_events(out, "start", tid)) == 1
        assert open_db(home).task(tid)["status"] == "pr_open"     # the rework ended with its PR


def test_the_worker_starts_nothing_at_the_days_budget(repo, home, board, priced, capsys):
    """At the day's budget the worker starts nothing and lets running task runs finish; it says so
    once, and once the day's spend is no longer today's (after UTC midnight) it starts again."""
    _plans(repo, alpha=_task("a-t01") + _task("a-t02") + _task("a-t03"))
    watch, seen = _watcher(home)
    yesterday = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1)).isoformat(timespec="seconds")

    def a_new_day():
        # The day's spend is no longer today's: what ran yesterday doesn't count today.
        board.conn.execute("UPDATE runs SET started_at=?", (yesterday,))
        board.conn.commit()

    clock = Clock(on_sleep=_chain(watch, _do_at(25.0, a_new_day)))
    launcher = Launcher(board, clock, sha=_sha(repo), seconds=10.0)
    launcher.overrides["a-t01"] = {"cost": 3.0}
    launcher.overrides["a-t02"] = {"cost": 2.0}
    launcher.overrides["a-t03"] = {"cost": 1.0, "seconds": 5.0}
    assert worker.run(repo, home, _args(budget=5.0, parallel=2), launch=launcher,
                      clock=clock.time, sleep=clock.sleep) == 0
    out = capsys.readouterr().out

    assert launcher.started[:2] == ["a-t01", "a-t02"]            # started while the day was under budget
    assert out.count("budget reached: $5.00 of $5.00 today; starting nothing until 00:00 UTC") == 1
    assert launcher.started == ["a-t01", "a-t02", "a-t03"]       # a-t03 only once the day rolled over
    assert launcher.child("a-t03").launched_at >= 25.0
    for child in launcher.children:
        assert not child.terminated and child.returncode == 0    # running task runs were left to finish
    states = [s.get("state") for s in seen]
    assert states[0] == "working" and states[-1] == "working"    # worker.json follows the worker
    assert states.count("budget") >= 2
    assert not (home / "worker.json").exists()


def test_held_and_refused_tasks_are_not_started(repo, home, board, capsys):
    """Abandoned tasks never start, manual ones can't be run by the factory and a task that
    failed today waits for tomorrow's retry. A child that ends with its task still queued isn't
    started again, and the worker says why: the last line of the child's stderr."""
    _plans(repo, alpha=_task("a-t01", verification=('gh pr merge 1',)) + _task("a-t02")
           + _task("a-t03") + _task("a-t04"))
    board.sync(contracts.load_all(repo))
    board.update("a-t02", status="abandoned", note="held for good")
    rid = board.start_run("a-t03", "build", 1, model="openrouter:z-ai/glm-5.3")   # it failed today
    board.claim("a-t03", os.getpid())
    board.finish_run(rid, "failed")
    board.update("a-t03", status="failed", note="the build failed")
    clock = Clock(on_sleep=_halt_at(35.0))
    launcher = Launcher(board, clock, sha=_sha(repo), seconds=5.0, outcome="queued",
                        stderr="loading the flow's models\nno key for the flow: set KEY first\n")
    with pytest.raises(Halted):                     # without --until-idle the worker keeps going
        worker.run(repo, home, _args(budget=50.0, until_idle=False), launch=launcher,
                   clock=clock.time, sleep=clock.sleep)
    out = capsys.readouterr().out
    assert launcher.started == ["a-t04"]
    assert "no key for the flow: set KEY first" in out    # the last line of the child's stderr
    assert open_db(home).task("a-t04")["status"] == "queued"   # not started again by this worker


def test_a_failed_task_is_retried_once_a_day(repo, home, board, capsys):
    """A failed task none of whose runs started today is startable, so the worker starts it as a
    `factory run TASK` child — a failed rework with an open PR as much as a plain failed build —
    and logs `retry  TASK (failed: NOTE)`, NOTE the first line of the task's note clipped to 140
    characters. Retries spend from the same daily budget as every other run: the child is capped
    at the budget left and its cost counts toward the day's spend. Once the retries have run
    today the tasks are not started again that day, not even by a fresh worker."""
    _plans(repo, alpha=_task("a-t01") + _task("a-t02") + _task("a-t03"))
    board.sync(contracts.load_all(repo))
    sha = _sha(repo)
    yesterday = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1)).isoformat(timespec="seconds")

    def failed_yesterday(tid, note, **fields):
        """A task that failed in a run that started yesterday: a new UTC day has let it retry."""
        rid = board.start_run(tid, "build", 1, model="openrouter:z-ai/glm-5.3")
        board.claim(tid, os.getpid())                    # as a real run does when it starts
        board.finish_run(rid, "failed")
        board.conn.execute("UPDATE runs SET started_at=? WHERE id=?", (yesterday, rid))
        board.conn.commit()
        board.update(tid, status="failed", note=note, started_at=yesterday, **fields)

    note = "the build failed: " + "d" * 150               # its first line runs past 140 characters
    failed_yesterday("a-t01", note + "\nand a second line the worker must not log")
    failed_yesterday("a-t02", "the rework failed on the open PR\nsecond line never logged",
                     pr_url="https://github.test/pr/1", candidate_sha=sha, base_ref="main",
                     base_sha=sha)
    # a-t03 merged this morning, spending $3 of today's $8: the retries spend from the same budget.
    rid = board.start_run("a-t03", "build", 1, model="openrouter:z-ai/glm-5.3")
    board.finish_run(rid, "committed")
    board.conn.execute("UPDATE runs SET cost_usd=3.0 WHERE id=?", (rid,))
    board.conn.commit()
    board.update("a-t03", status="merged", cost_usd=3.0)

    clock = Clock()
    launcher = Launcher(board, clock, sha=sha, seconds=5.0, outcome="failed", cost=2.0)
    assert worker.run(repo, home, _args(budget=8.0), launch=launcher,
                      clock=clock.time, sleep=clock.sleep) == 0
    out = capsys.readouterr().out
    assert launcher.started == ["a-t01", "a-t02"]    # both retried; a-t03 is done for good
    for tid, first in (("a-t01", note), ("a-t02", "the rework failed on the open PR")):
        lines = _events(out, "retry", tid)
        assert len(lines) == 1 and lines[0].endswith(f"(failed: {first[:140]})")
        assert "second line" not in lines[0]         # the note's first line, and only 140 of it
        assert _flag(launcher.args(tid), "--flow") == "default"        # a `factory run TASK` child
        assert float(_flag(launcher.args(tid), "--max-cost")) == 5.0   # $8 budget less today's $3
    assert open_db(home).spent_today() == 7.0        # the day counts the retries' $2 each too

    # Both failed again, in runs that started today: a fresh worker starts neither again today.
    clock2 = Clock()
    launch2 = Launcher(board, clock2, sha=sha, seconds=5.0)
    assert worker.run(repo, home, _args(budget=8.0), launch=launch2,
                      clock=clock2.time, sleep=clock2.sleep) == 0
    out2 = capsys.readouterr().out
    assert launch2.started == []
    assert _events(out2, "retry", "a-t01") == [] and _events(out2, "retry", "a-t02") == []


def test_a_task_that_failed_today_waits_for_tomorrow(repo, home, board, capsys):
    """A failed task whose latest run started today isn't started again that day, whoever ran it:
    not one that failed this morning in a run someone started at a terminal, not one that failed
    in a run the worker itself started. While they wait for the next UTC midnight the worker's
    waiting line ends with the count of failed tasks waiting to retry, and once the day rolls
    over — none of their runs started today anymore — it retries both."""
    _plans(repo, alpha=_task("a-t01") + _task("a-t02"))
    board.sync(contracts.load_all(repo))
    # a-t01 failed this morning in a run someone started at a terminal (`factory run a-t01`).
    rid = board.start_run("a-t01", "build", 1, model="openrouter:z-ai/glm-5.3")
    board.claim("a-t01", os.getpid())
    board.finish_run(rid, "failed")
    board.update("a-t01", status="failed", note="the morning run failed")

    clock = Clock(on_sleep=_halt_at(30.0))
    launcher = Launcher(board, clock, sha=_sha(repo), seconds=5.0, outcome="failed")
    with pytest.raises(Halted):      # without --until-idle the worker keeps waiting for tomorrow
        worker.run(repo, home, _args(budget=50.0, until_idle=False), launch=launcher,
                   clock=clock.time, sleep=clock.sleep)
    out = capsys.readouterr().out
    assert launcher.started == ["a-t02"]   # a-t01 already ran today; a-t02 isn't started twice
    assert _events(out, "retry", "a-t01") == []
    assert _events(out, "retry", "a-t02") == []
    lines = _waiting_lines(out)
    assert len(lines) == 1                  # the wait doesn't change, so it is named once
    assert lines[0].endswith("2 failed task(s) retry after 00:00 UTC")

    # After the next UTC midnight none of their runs started today anymore: both are startable.
    yesterday = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1)).isoformat(timespec="seconds")
    board.conn.execute("UPDATE runs SET started_at=?", (yesterday,))
    board.conn.commit()
    board.update("a-t01", started_at=yesterday)
    board.update("a-t02", started_at=yesterday)
    clock2 = Clock()
    launch2 = Launcher(board, clock2, sha=_sha(repo), seconds=5.0)
    assert worker.run(repo, home, _args(budget=50.0), launch=launch2,
                      clock=clock2.time, sleep=clock2.sleep) == 0
    out2 = capsys.readouterr().out
    assert launch2.started == ["a-t01", "a-t02"]     # both retried once the day rolled over
    for tid, first in (("a-t01", "the morning run failed"), ("a-t02", "a-t02 failed")):
        retries = _events(out2, "retry", tid)
        assert len(retries) == 1 and retries[0].endswith(f"(failed: {first})")
    assert open_db(home).task("a-t02")["status"] == "pr_open"     # the retry rebuilt it to a PR


def test_held_tasks_are_never_retried(repo, home, board, capsys):
    """An abandoned task is never started, whatever its runs: not one whose only run started
    yesterday — the very condition that would retry a failed task — not one that has never run,
    not one that ran today. Held tasks don't count among the failed tasks waiting to retry."""
    _plans(repo, alpha=_task("a-t01") + _task("a-t02") + _task("a-t03") + _task("a-t04"))
    board.sync(contracts.load_all(repo))
    yesterday = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1)).isoformat(timespec="seconds")

    # a-t02 is held without ever having run; a-t01 is held with its only run from yesterday; a-t03
    # is held with a run that started today; a-t04 failed in a run that started today, for contrast.
    board.update("a-t02", status="abandoned", note="held for good")
    for tid in ("a-t01", "a-t03", "a-t04"):
        rid = board.start_run(tid, "build", 1, model="openrouter:z-ai/glm-5.3")
        board.claim(tid, os.getpid())
        board.finish_run(rid, "failed")
    board.conn.execute("UPDATE runs SET started_at=? WHERE task_id=?", (yesterday, "a-t01"))
    board.conn.commit()
    board.update("a-t01", status="abandoned", note="held for good", started_at=yesterday)
    board.update("a-t03", status="abandoned", note="held for good")
    board.update("a-t04", status="failed", note="it failed this morning")

    clock = Clock()
    launcher = Launcher(board, clock, sha=_sha(repo), seconds=5.0)
    assert worker.run(repo, home, _args(budget=50.0), launch=launcher,
                      clock=clock.time, sleep=clock.sleep) == 0
    out = capsys.readouterr().out
    assert launcher.started == []                        # the hold holds, whatever the runs
    for tid in ("a-t01", "a-t02", "a-t03"):
        assert _events(out, "retry", tid) == []          # never started, so never logged as a retry
    lines = _waiting_lines(out)
    assert len(lines) == 1
    assert lines[0].endswith("1 failed task(s) retry after 00:00 UTC")   # the held ones don't count


def test_until_idle_exits_once_nothing_runs_or_can_start(repo, home, board, fake_gh, capsys):
    """Without --until-idle the worker waits, logging what it waits for only while that stays the
    same; with --until-idle it waits for its running task and exits 0 once nothing can start."""
    _plans(repo, alpha=_task("a-t01"))
    board.sync(contracts.load_all(repo))
    board.update("a-t01", status="pr_open", pr_url="https://github.test/pr/1",
                 candidate_sha=_sha(repo), base_ref="main")
    fake_gh.write_text(json.dumps({"prs": {}, "calls": []}))
    state = json.loads(fake_gh.read_text())
    state["prs"]["factory/a-t01"] = {"url": "https://github.test/pr/1", "state": "OPEN",
                                    "base": "main", "title": "a-t01", "body": ""}
    fake_gh.write_text(json.dumps(state))

    def the_pr_merges():
        s = json.loads(fake_gh.read_text())
        s["prs"]["factory/a-t01"]["state"] = "MERGED"
        fake_gh.write_text(json.dumps(s))

    clock = Clock(on_sleep=_chain(_do_at(12.0, the_pr_merges), _halt_at(60.0)))
    with pytest.raises(Halted):                     # no --until-idle: still waiting at t=60
        worker.run(repo, home, _args(budget=50.0, poll=30.0, until_idle=False),
                   launch=Launcher(board, clock, sha=_sha(repo)), clock=clock.time, sleep=clock.sleep)
    lines = _waiting_lines(capsys.readouterr().out)
    assert len(lines) == 2                          # one line per reason, over many checks
    assert "https://github.test/pr/1" in lines[0] and "a-t01" in lines[0]   # the PR waits for a human
    assert "nothing left to run" in lines[1]        # the poll's refresh picked the merge up

    # --until-idle: it exits 0, but only after its task run finished and nothing can start.
    board.update("a-t01", status="queued")
    clock2 = Clock()
    launch2 = Launcher(board, clock2, sha=_sha(repo), seconds=10.0)
    assert worker.run(repo, home, _args(budget=50.0), launch=launch2,
                      clock=clock2.time, sleep=clock2.sleep) == 0
    assert launch2.started == ["a-t01"] and launch2.child("a-t01").returncode == 0
    assert clock2.t >= launch2.child("a-t01").finished_at
    assert not (home / "worker.json").exists()


def test_one_worker_per_board_and_stop_worker_stops_it(repo, home, board, capsys, monkeypatch,
                                                       tmp_path):
    """worker.json names the worker; a second `factory start` refuses while it lives; `factory stop
    worker` SIGTERMs it (its task runs end failed with the stop note, the file goes, it exits 1);
    Ctrl-C leaves its task runs running and exits 0; with no worker, stop says so."""
    _plans(repo, alpha=_task("a-t01"))
    board.sync(contracts.load_all(repo))
    board.update("a-t01", status="abandoned", note="held")     # nothing may start on this board

    # A worker.json naming a dead process blocks nobody.
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    (home / "worker.json").write_text(json.dumps({"pid": gone.pid, "state": "waiting"}))
    assert main(["start", "--budget", "5", "--until-idle"]) == 0
    assert "already running" not in _said(capsys)
    assert not (home / "worker.json").exists()

    # One worker per board: a second `factory start` refuses while the first lives.
    out_f, err_f = tmp_path / "worker.log", tmp_path / "worker.err"
    with open(out_f, "w") as o, open(err_f, "w") as e:
        proc = subprocess.Popen([sys.executable, "-m", "factory.cli", "start", "--budget", "5",
                                 "--plan", "alpha"], cwd=repo, stdin=subprocess.DEVNULL,
                                stdout=o, stderr=e)
    snapshot = None
    for _ in range(150):                            # the worker announces itself within seconds
        if (home / "worker.json").is_file():
            try:
                snapshot = json.loads((home / "worker.json").read_text())
                break
            except ValueError:
                pass
        assert proc.poll() is None, (out_f.read_text(), err_f.read_text())
        time.sleep(0.1)
    assert snapshot is not None
    assert snapshot["pid"] == proc.pid and float(snapshot["budget"]) == 5.0
    assert snapshot["plans"] == ["alpha"] and snapshot["state"] == "waiting"
    assert snapshot["detail"] and "\n" not in snapshot["detail"]
    assert snapshot.get("started_at") and snapshot.get("updated_at")

    capsys.readouterr()
    assert main(["start", "--budget", "5"]) == 1
    assert f"a worker is already running on this board (pid {proc.pid}); " \
           f"factory stop worker stops it" in _said(capsys)

    assert main(["stop", "worker"]) == 0                       # SIGTERM, as `factory stop` sends
    assert proc.wait(timeout=20) == 1                          # a stopped worker exits 1
    assert not (home / "worker.json").exists()                 # and takes its file with it
    capsys.readouterr()
    assert main(["stop", "worker"]) == 0
    assert "nothing to stop: no worker is running" in _said(capsys)

    # SIGTERM reaches the worker's task runs: they end failed with the stop note, as a plan run's do.
    board.update("a-t01", status="queued")
    watch, seen = _watcher(home)
    clock = Clock(on_sleep=_chain(watch, _signal_at(10.0, signal.SIGTERM)))
    launcher = Launcher(board, clock, sha=_sha(repo), seconds=60.0)
    assert worker.run(repo, home, _args(budget=50.0), launch=launcher,
                      clock=clock.time, sleep=clock.sleep) == 1
    assert launcher.child("a-t01").terminated
    row = open_db(home).task("a-t01")
    assert row["status"] == "failed" and row["note"].startswith("stopped by factory stop")
    assert not (home / "worker.json").exists()
    assert seen and seen[0]["pid"] == os.getpid() and seen[0]["state"] == "working"
    assert float(seen[0]["budget"]) == 50.0

    # Ctrl-C stops the worker but leaves its task runs running in the background, and exits 0.
    board.update("a-t01", status="queued")
    clock2 = Clock(on_sleep=_signal_at(10.0, signal.SIGINT))
    launch2 = Launcher(board, clock2, sha=_sha(repo), seconds=60.0)
    assert worker.run(repo, home, _args(budget=50.0), launch=launch2,
                      clock=clock2.time, sleep=clock2.sleep) == 0
    kid = launch2.child("a-t01")
    assert not kid.terminated and kid.poll() is None           # still running in the background
    assert not (home / "worker.json").exists()


def test_start_until_idle_runs_the_backlog_to_prs(repo, home, board, capsys):
    """The backlog runs to PRs: every ready task of every plan ends with an open PR, each
    dependent stacked on its dependency's PR, and the worker exits 0 once nothing is left."""
    _plans(repo, alpha=_task("a-t01") + _task("a-t02", deps=("a-t01",))
           + _task("a-t03", deps=("a-t02",)) + _task("a-t04"),
           beta=_task("b-t01"))
    clock = Clock()
    launcher = Launcher(board, clock, sha=_sha(repo), seconds=10.0)
    assert worker.run(repo, home, _args(budget=100.0, parallel=2), launch=launcher,
                      clock=clock.time, sleep=clock.sleep) == 0
    db = open_db(home)
    assert sorted(launcher.started) == ["a-t01", "a-t02", "a-t03", "a-t04", "b-t01"]
    for tid in ("a-t01", "a-t02", "a-t03", "a-t04", "b-t01"):
        row = db.task(tid)
        assert row["status"] == "pr_open" and row["pr_url"], tid
    assert db.task("a-t02")["stacked_on"] == "a-t01"
    assert db.task("a-t03")["stacked_on"] == "a-t02"
    out = capsys.readouterr().out
    assert "stacked on a-t01" in _events(out, "start", "a-t02")[0]
    assert "stacked on a-t02" in _events(out, "start", "a-t03")[0]


def test_each_poll_loads_the_contracts_and_refreshes(repo, home, board, fake_gh, capsys):
    """At start and then every --poll seconds the worker loads every contract — a plan that lands
    in the checkout mid-run is picked up at the next poll, not at a 5-second check — and runs the
    refresh; between polls it only checks its task runs, every 5 seconds."""
    _plans(repo, alpha=_task("a-t01"))
    board.sync(contracts.load_all(repo))
    board.update("a-t01", status="pr_open", pr_url="https://github.test/pr/1",
                 candidate_sha=_sha(repo), base_ref="main")
    fake_gh.write_text(json.dumps({"prs": {}, "calls": []}))
    state = json.loads(fake_gh.read_text())
    state["prs"]["factory/a-t01"] = {"url": "https://github.test/pr/1", "state": "OPEN",
                                    "base": "main", "title": "a-t01", "body": ""}
    fake_gh.write_text(json.dumps(state))

    def views():
        # `gh pr view` calls on the PR above: one per refresh, so a count of refreshes.
        return sum(1 for call in json.loads(fake_gh.read_text())["calls"]
                   if call[:2] == ["pr", "view"] and any("pr/1" in part for part in call))

    assert views() == 0
    clock = Clock(on_sleep=_do_at(15.0, lambda: _add_plan(repo, "late", _task("late-t01"))))
    launcher = Launcher(board, clock, sha=_sha(repo), seconds=5.0)
    assert worker.run(repo, home, _args(budget=50.0, poll=30.0, parallel=2), launch=launcher,
                      clock=clock.time, sleep=clock.sleep) == 0
    assert "late-t01" in launcher.started
    assert 30.0 <= launcher.child("late-t01").launched_at <= 35.0   # at the poll, not at a check
    assert views() == 2                        # refreshed at start and at the poll, not per check
    assert len(clock.slept) >= 6 and all(0 < s <= 5.0 for s in clock.slept)   # 5-second checks


def test_the_worker_warns_about_models_without_a_price(repo, home, board, capsys, monkeypatch,
                                                       tmp_path):
    """At start the worker names each model of the selected plans' flows it cannot price: those
    runs don't count toward --budget. A priced model isn't named."""
    _config(repo, "models:\n  plan: openrouter:m/one\n  build: openrouter:m/one\n"
                  "  review: openrouter:m/one\n  verify: openrouter:m/one\n")
    _plans(repo, alpha=_task("a-t01"))
    clock = Clock()
    launcher = Launcher(board, clock, sha=_sha(repo), seconds=5.0)
    assert worker.run(repo, home, _args(budget=50.0), launch=launcher,
                      clock=clock.time, sleep=clock.sleep) == 0
    said = _said(capsys)
    assert "warning: no price for openrouter:m/one; its runs don't count toward --budget" in said
    assert said.count("no price for") == 1        # one line per model, once

    home2 = tmp_path / "priced-board"
    home2.mkdir()
    monkeypatch.setenv("FACTORY_HOME", str(home2))
    cache = home2 / "cache" / "openrouter-prices-v2.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"m/one": {"prompt": 1e-6, "completion": 2e-6}}))
    db2 = _load(repo, home2)
    clock2 = Clock()
    clock2, launch2 = Clock(), Launcher(db2, clock2, sha=_sha(repo), seconds=5.0)
    clock2 = launch2.clock
    capsys.readouterr()
    assert worker.run(repo, home2, _args(budget=50.0), launch=launch2,
                      clock=clock2.time, sleep=clock2.sleep) == 0
    assert "no price for" not in _said(capsys)


# --------------------------------------------------------------- updating the checkout (t04)

_PUSHES = itertools.count()          # each push to origin gets its own scratch clone


def _origin_tip(repo):
    """Where origin's trunk points, read from the bare repository itself rather than the checkout's
    (possibly stale) remote-tracking ref."""
    return git(Path(git(repo, "remote", "get-url", "origin")), "rev-parse", "main")


def _origin_advances(repo, *commits):
    """Someone else merges onto origin's trunk: each dict (path -> text) lands as one commit, pushed
    from a second clone so the checkout's own history never gains them. Returns origin's new tip."""
    origin = Path(git(repo, "remote", "get-url", "origin"))
    other = repo.parent / f"upstream-{next(_PUSHES)}"
    subprocess.run(["git", "clone", "-q", str(origin), str(other)], check=True)
    for changes in commits:
        for path, text in changes.items():
            file = other / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(text)
        git(other, "add", "-A")
        git(other, "commit", "-q", "-m", "merged onto the trunk")
    git(other, "push", "-q", "origin", "HEAD:main")
    shutil.rmtree(other)
    return git(origin, "rev-parse", "main")


def _head_watcher(repo):
    """A sleep hook recording the checkout's HEAD at each check, so a test can time the merge."""
    seen = []

    def on_sleep(clock):
        seen.append((clock.t, _sha(repo)))

    return on_sleep, seen


class _HeadAtLaunch:
    """launch() as the worker calls it, recording the checkout's HEAD each time it starts a task."""

    def __init__(self, repo, launch):
        self.repo, self.launch, self.heads = repo, launch, {}

    def __call__(self, task_id, args):
        self.heads[task_id] = _sha(self.repo)
        return self.launch(task_id, args)

    def __getattr__(self, name):
        return getattr(self.launch, name)


class Restarted(Exception):
    """Raised by the injected execv, so a test sees the restart without replacing its own process."""


class Exec:
    """execv(path, args) as a restart calls it: recorded — along with worker.json as it stands at
    the moment of the replacement, since a real execv never returns — then stopped."""

    def __init__(self, home):
        self.home, self.calls = home, []

    def __call__(self, path, args):
        data = None
        if (self.home / "worker.json").is_file():
            data = json.loads((self.home / "worker.json").read_text())
        self.calls.append((path, list(args), data))
        raise Restarted()


def _not_updating(out):
    """The worker's `not updating TRUNK: ...` lines, timestamps stripped."""
    return [re.sub(r"^\d\d:\d\d:\d\d ", "", ln) for ln in out.splitlines() if " not updating " in ln]


def _updated_main(out):
    """The worker's `updated main: OLD..NEW (N commits)` lines, timestamps stripped."""
    return [re.sub(r"^\d\d:\d\d:\d\d ", "", ln) for ln in out.splitlines() if "updated main:" in ln]


def test_the_worker_fast_forwards_the_trunk_once_runs_finish(repo, home, board, capsys):
    """A poll that finds origin's trunk ahead of a clean checkout on the trunk drains the board —
    nothing new starts, worker.json says `draining` and names the wait — and once no task on the
    board runs in a live process it fast-forwards (only that: no commit, push, reset, stash or
    clean), logs `updated TRUNK: OLD..NEW (N commits)` with short hashes, and loads the contracts,
    so a plan that arrived with the update is picked up in the same pass."""
    _plans(repo, alpha=_task("a-t01") + _task("a-t02") + _task("a-t03", deps=("a-t02",)))
    old = _sha(repo)
    board.sync(contracts.load_all(repo))
    capsys.readouterr()

    landed = []

    def someone_merges_onto_the_trunk():
        # two commits land on origin mid-run; the first carries a whole new plan with it
        landed.append(_origin_advances(
            repo, {"docs/plans/late/late.md": plan_text(_task("late-t01"))},
            {"landed.txt": "merged onto the trunk\n"}))

    watch, seen = _watcher(home)
    heads_hook, heads = _head_watcher(repo)
    clock = Clock(on_sleep=_chain(watch, heads_hook, _do_at(15.0, someone_merges_onto_the_trunk)))
    launch = _HeadAtLaunch(repo, Launcher(board, clock, sha=old, seconds=5.0))
    launch.overrides["a-t01"] = {"seconds": 55.0}
    launch.overrides["a-t02"] = {"seconds": 35.0}
    assert worker.run(repo, home, _args(budget=100.0, parallel=2, poll=30.0), launch=launch,
                      clock=clock.time, sleep=clock.sleep) == 0
    out = capsys.readouterr().out
    new = landed[0]

    # the checkout moved to exactly origin's tip — a fast-forward, nothing the worker made itself —
    # and origin is where the merge left it: no push, no stash, no working-tree change.
    assert _sha(repo) == new == _origin_tip(repo)
    assert git(repo, "status", "--porcelain") == "" and git(repo, "stash", "list") == ""

    # `updated main: OLD..NEW (N commits)`, short hashes, said once.
    assert len(_updated_main(out)) == 1
    m = re.fullmatch(r"updated main: ([0-9a-f]+)\.\.([0-9a-f]+) \((\d+) commits\)", _updated_main(out)[0])
    assert m and old.startswith(m.group(1)) and len(m.group(1)) >= 7
    assert new.startswith(m.group(2)) and m.group(3) == "2"
    assert "not updating" not in out and "restarting" not in out
    assert "pyproject.toml or uv.lock changed" not in out

    # it drained first: worker.json said so, with the trunk's lead and the runs it waited for.
    assert any(s.get("state") == "draining" and
               s["detail"] == "origin/main is 2 commit(s) ahead; updating once 2 task run(s) finish"
               for s in seen), seen

    # nothing new started while it drained: a-t03 was startable with a free slot from t=35 (a-t02's
    # PR opened), yet it first runs from the updated checkout — after a-t01, the last run, finished.
    assert launch.started == ["a-t01", "a-t02", "a-t03", "late-t01"]
    assert launch.heads["a-t01"] == old and launch.heads["a-t02"] == old
    assert launch.heads["a-t03"] == new and launch.heads["late-t01"] == new
    merged_seen_at = next(t for t, head in heads if head == new)
    assert merged_seen_at >= launch.child("a-t01").ends_at
    assert launch.child("a-t03").launched_at >= launch.child("a-t01").ends_at

    # the contracts were loaded once the update landed: the plan it brought runs in the same pass.
    assert open_db(home).task("late-t01")["status"] == "pr_open"


def test_a_checkout_it_cannot_fast_forward_is_left_alone_and_reported(repo, home, board, capsys,
                                                                      monkeypatch, tmp_path):
    """A checkout the worker cannot fast-forward is left alone and keeps working, and each reason
    is logged once however many polls see it: tracked changes, local commits, another branch, an
    origin it can't reach. Nothing is done to the checkout — the tip stays, the local edit stays,
    the untracked file stays. Untracked files alone don't hold an update back: that one
    fast-forwards."""
    _plans(repo, alpha=_task("a-t01"))
    board.sync(contracts.load_all(repo))
    capsys.readouterr()

    def a_board(name):
        """A fresh board for one scenario, in its own $FACTORY_HOME."""
        h = tmp_path / name
        h.mkdir()
        monkeypatch.setenv("FACTORY_HOME", str(h))
        return h, _load(repo, h)

    def one_pass(h, db, **over):
        """One worker pass that starts and finishes the plan's one task: (exit code, output, started)."""
        clock = Clock()
        launch = Launcher(db, clock, sha=_sha(repo), seconds=45.0)
        code = worker.run(repo, h, _args(budget=50.0, parallel=2, poll=15.0, **over), launch=launch,
                          clock=clock.time, sleep=clock.sleep)
        return code, capsys.readouterr().out, launch.started

    # Untracked files don't block an update: the trunk moves, the checkout follows, the file stays.
    (repo / "notes.txt").write_text("a note no command asked for\n")
    before = _sha(repo)
    ahead = _origin_advances(repo, {"trunk.txt": "landing 1\n"})
    code, out, started = one_pass(home, board)
    assert code == 0 and started == ["a-t01"]                  # it keeps working
    assert _not_updating(out) == []
    assert _sha(repo) == ahead
    assert (repo / "notes.txt").read_text() == "a note no command asked for\n"
    assert len(_updated_main(out)) == 1
    m = re.fullmatch(r"updated main: ([0-9a-f]+)\.\.([0-9a-f]+) \((\d+) commits\)", _updated_main(out)[0])
    assert m and before.startswith(m.group(1)) and ahead.startswith(m.group(2)) and m.group(3) == "1"

    # Tracked changes hold it back, said once, and the edit is left exactly as it was.
    tracked = repo / "AGENTS.md"
    clean = tracked.read_text()
    tracked.write_text(clean + "a local edit in progress\n")
    _origin_advances(repo, {"trunk.txt": "landing 2\n"})
    h, db = a_board("dirty-board")
    code, out, started = one_pass(h, db)
    assert code == 0 and started == ["a-t01"]
    assert _not_updating(out) == ["not updating main: the checkout has changes to tracked files"]
    assert _sha(repo) == ahead and tracked.read_text() == clean + "a local edit in progress\n"
    assert git(repo, "stash", "list") == ""
    tracked.write_text(clean)

    # On another branch: --base names the trunk, the checkout isn't on it.
    git(repo, "checkout", "-q", "-b", "feature")
    _origin_advances(repo, {"trunk.txt": "landing 3\n"})
    h, db = a_board("off-trunk-board")
    code, out, started = one_pass(h, db, base="main")
    assert code == 0 and started == ["a-t01"]
    assert _not_updating(out) == ["not updating main: the checkout is on feature"]
    assert git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "feature" and _sha(repo) == ahead
    git(repo, "checkout", "-q", "main")

    # Local commits origin doesn't have: no fast-forward, and the commits stay.
    for i in (1, 2):
        git(repo, "commit", "--allow-empty", "-q", "-m", f"local work {i}")
    local = _sha(repo)
    _origin_advances(repo, {"trunk.txt": "landing 4\n"})
    h, db = a_board("diverged-board")
    code, out, started = one_pass(h, db)
    assert code == 0 and started == ["a-t01"]
    assert _not_updating(out) == ["not updating main: it has 2 commit(s) origin doesn't"]
    assert _sha(repo) == local
    assert git(repo, "status", "--porcelain") == "?? notes.txt"

    # An origin that can't be reached: the fetch's error is named, the work carries on.
    git(repo, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    h, db = a_board("offline-board")
    code, out, started = one_pass(h, db)
    assert code == 0 and started == ["a-t01"]
    reasons = _not_updating(out)
    assert len(reasons) == 1 and reasons[0].startswith("not updating main: can't reach origin (")
    assert _sha(repo) == local


def test_a_merge_refusal_is_reported_and_the_worker_keeps_working(repo, home, board, capsys):
    """An untracked file can pass the tracked-files check yet make git refuse the fast-forward.
    The worker reports that once, leaves both the checkout and the file alone, and keeps working."""
    _plans(repo, alpha=_task("a-t01"))
    board.sync(contracts.load_all(repo))
    old = _sha(repo)
    (repo / "collision.txt").write_text("local, untracked work\n")
    ahead = _origin_advances(repo, {"collision.txt": "the same path lands on the trunk\n"})
    capsys.readouterr()

    clock = Clock()
    launch = Launcher(board, clock, sha=old, seconds=45.0)
    assert worker.run(repo, home, _args(budget=50.0, poll=15.0), launch=launch,
                      clock=clock.time, sleep=clock.sleep) == 0
    out = capsys.readouterr().out
    reasons = _not_updating(out)
    assert len(reasons) == 1
    assert reasons[0].startswith("not updating main: merge failed (git merge --ff-only origin/main:")
    assert _sha(repo) == old and _origin_tip(repo) == ahead
    assert (repo / "collision.txt").read_text() == "local, untracked work\n"
    assert launch.started == ["a-t01"]
    assert open_db(home).task("a-t01")["status"] == "pr_open"
    assert not (home / "worker.json").exists()


def test_new_factory_code_restarts_the_worker(repo, home, board, capsys, monkeypatch, tmp_path):
    """An update that changed the factory package the worker runs from restarts it: `restarting on
    the updated factory code`, then the same command line replaces the process — so the pid and
    worker.json carry over. An update that changed pyproject.toml or uv.lock is a dependency
    change, not code: the worker says so once and carries on working."""
    package = repo / "factory"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "worker.py").write_text("# the code this worker runs from\n")
    _plans(repo, alpha=_task("a-t01"))
    board.sync(contracts.load_all(repo))
    monkeypatch.setattr(sys, "argv",
                        ["factory", "start", "--budget", "5", "--plan", "alpha", "--poll", "15"])
    capsys.readouterr()

    # The factory package changed on the trunk: the checkout is brought up to date, then the worker
    # replaces its process with the same command line rather than running on stale code.
    merged = _origin_advances(repo, {"factory/worker.py": "# the code this worker runs from, merged\n"})
    restart = Exec(home)
    clock = Clock(on_sleep=_halt_at(120.0))          # a missing restart must not outlast the test
    launch = Launcher(board, clock, sha=merged, seconds=60.0)
    with pytest.raises(Restarted):
        worker.run(repo, home, _args(budget=5.0, plan=["alpha"], poll=15.0, until_idle=False),
                   launch=launch, clock=clock.time, sleep=clock.sleep, execv=restart,
                   package_dir=package)
    out = capsys.readouterr().out
    assert out.count("restarting on the updated factory code") == 1
    assert _sha(repo) == merged                        # the update happened first
    assert "pyproject.toml or uv.lock changed" not in out
    (path, args, worker_json), = restart.calls
    assert path                                        # an executable to become
    assert "start" in args                             # the same command line it was started with
    assert args[args.index("start"):] == ["start", "--budget", "5", "--plan", "alpha", "--poll", "15"]
    assert worker_json and worker_json["pid"] == os.getpid()   # the pid and worker.json carry over

    # The image that replaces it sees its own live pid in worker.json. That is the same worker,
    # not another one holding the board's lock: it rewrites the file and runs the loaded backlog.
    (home / "worker.json").write_text(json.dumps(worker_json))
    restarted_db = open_db(home)
    restarted_clock = Clock()
    restarted_launch = Launcher(restarted_db, restarted_clock, sha=merged, seconds=5.0)
    assert worker.run(repo, home, _args(budget=5.0, plan=["alpha"], poll=15.0),
                      launch=restarted_launch, clock=restarted_clock.time, sleep=restarted_clock.sleep,
                      execv=restart, package_dir=package) == 0
    restarted_out = capsys.readouterr().out
    assert "already running" not in restarted_out
    assert restarted_launch.started == ["a-t01"]
    assert open_db(home).task("a-t01")["status"] == "pr_open"
    assert len(restart.calls) == 1                 # the up-to-date image does not restart again

    # A dependency change is not code: the reminder is logged once and the worker carries on.
    h2 = tmp_path / "deps-board"
    h2.mkdir()
    monkeypatch.setenv("FACTORY_HOME", str(h2))
    db2 = _load(repo, h2)
    deps = _origin_advances(repo, {"pyproject.toml": "# a dependency pin moved on the trunk\n"})
    restart_again = Exec(h2)
    clock_again = Clock()
    launch_again = Launcher(db2, clock_again, sha=deps, seconds=25.0)
    assert worker.run(repo, h2, _args(budget=50.0, plan=["alpha"], poll=15.0),
                      launch=launch_again, clock=clock_again.time, sleep=clock_again.sleep,
                      execv=restart_again, package_dir=package) == 0
    out_again = capsys.readouterr().out
    assert out_again.count("pyproject.toml or uv.lock changed: "
                           "reinstall the factory if its dependencies changed") == 1
    assert restart_again.calls == []                   # no restart for dependencies
    assert "restarting" not in out_again
    assert _sha(repo) == deps
    assert launch_again.started == ["a-t01"]          # it keeps working
    assert open_db(h2).task("a-t01")["status"] == "pr_open"


def test_a_detached_checkout_needs_base(repo, home, board, capsys, monkeypatch, tmp_path):
    """The worker's trunk is `--base`, else the branch checked out. A detached HEAD has no branch,
    so `factory start` refuses before it starts anything; `--base` names the trunk and the worker
    runs the backlog on it."""
    _plans(repo, alpha=_task("a-t01"))
    sha = _sha(repo)
    board.sync(contracts.load_all(repo))
    board.update("a-t01", status="abandoned", note="held")    # nothing for the worker to start
    git(repo, "checkout", "-q", "--detach")

    capsys.readouterr()
    assert main(["start", "--budget", "5", "--until-idle"]) == 1
    assert "the checkout has no branch checked out: check out the trunk or pass --base" in _said(capsys)
    assert open_db(home).runs("a-t01") == []           # nothing was started
    assert not (home / "worker.json").exists()

    # --base names the trunk: the worker runs the backlog on it, from the detached checkout.
    h2 = tmp_path / "base-board"
    h2.mkdir()
    monkeypatch.setenv("FACTORY_HOME", str(h2))
    db2 = _load(repo, h2)
    clock = Clock()
    launch = Launcher(db2, clock, sha=sha, seconds=5.0)
    assert worker.run(repo, h2, _args(budget=50.0, base="main"), launch=launch,
                      clock=clock.time, sleep=clock.sleep) == 0
    assert launch.started == ["a-t01"]
    assert open_db(h2).task("a-t01")["status"] == "pr_open"


# --------------------------------------------------------------- the CLI surface

def test_start_takes_its_flags_and_refuses_an_unknown_plan_or_budget(repo, home, board, capsys,
                                                                     monkeypatch):
    """--budget is required and positive; --plan repeats and defaults to every plan; --parallel,
    --poll and --until-idle default to 3, 120 and off; the run flags pass through; an unknown
    --plan names the mistake."""
    _plans(repo, alpha=_task("a-t01"), beta=_task("b-t01"))
    seen = {}

    def fake_run(root, home_, a, launch=None, **_):
        assert a.budget and a.budget > 0, "--budget must be positive before the worker starts"
        seen.clear()
        seen.update(vars(a))
        return 0

    monkeypatch.setattr(worker, "run", fake_run)
    assert main(["start", "--budget", "5"]) == 0
    (home / "worker.json").unlink(missing_ok=True)
    assert seen["budget"] == 5.0 and seen["plan"] == []
    assert seen["parallel"] == 3 and seen["poll"] == 120
    assert seen["until_idle"] is False and seen["network"] is False

    assert main(["start", "--budget", "5", "--plan", "alpha", "--plan", "beta", "--parallel", "2",
                 "--poll", "30", "--until-idle", "--base", "dev", "--model", "openrouter:m/x",
                 "--max-cost", "2.5", "--max-attempts", "2", "--network", "--network-for", "a-t01",
                 "--skip-gates", "unit_tests", "--no-sandbox"]) == 0
    (home / "worker.json").unlink(missing_ok=True)
    assert seen["plan"] == ["alpha", "beta"] and seen["parallel"] == 2 and seen["poll"] == 30
    assert seen["until_idle"] is True
    assert seen["base"] == "dev" and seen["model"] == "openrouter:m/x"
    assert seen["max_cost"] == 2.5 and seen["max_attempts"] == 2
    assert seen["network"] is True and seen["network_for"] == "a-t01"
    assert seen["skip_gates"] == "unit_tests"
    assert seen["no_sandbox"] is True and seen["flow"] is None

    capsys.readouterr()                          # an unknown --plan names the mistake
    assert main(["start", "--budget", "5", "--plan", "ghost"]) == 1
    assert "ghost is not a plan (a plan's file name without .md)" in _said(capsys)
    (home / "worker.json").unlink(missing_ok=True)

    for bad in ("0", "-3"):                       # --budget must be greater than 0
        capsys.readouterr()
        assert _cli(["start", "--budget", bad]) != 0
        assert "budget" in _said(capsys).lower()
        (home / "worker.json").unlink(missing_ok=True)


def test_start_refuses_up_front_like_a_plan_run(repo, home, fake_gh, capsys, monkeypatch):
    """A provider key a selected plan's flow needs, or a flow with a test step and no test_paths,
    stops the worker before it starts anything, with `factory run PLAN`'s message."""
    monkeypatch.chdir(repo)
    _plans(repo, alpha=_task("a-t01"))
    for var in agents.PROVIDER_KEYS.values():
        monkeypatch.delenv(var, raising=False)
    assert main(["start", "--budget", "5", "--until-idle"]) == 1
    assert "set OPENROUTER_API_KEY first" in _said(capsys)
    assert open_db(home).runs("a-t01") == []            # nothing was started

    for var in agents.PROVIDER_KEYS.values():
        monkeypatch.setenv(var, "x")
    _config(repo, "flow: tested\nflows:\n  tested:\n    - plan\n    - test\n    - build\n"
                  "    - review\n    - verify\n"
                  "plan_flows:\n  alpha: tested\n")
    capsys.readouterr()
    assert main(["start", "--budget", "5", "--until-idle"]) == 1
    assert "flow tested has a test step: set test_paths in .factory/config.yaml" in _said(capsys)
    assert open_db(home).runs("a-t01") == []            # nothing was started


# --------------------------------------------------------------- claims (devbox-t11)

def _claim_block(host="devbox-b", board="0ee33bad3f7c", when=None):
    """Another board's claim block, as its claiming run leaves it at the head of a draft PR's body."""
    if when is None:
        when = dt.datetime.now(dt.timezone.utc)
    since = when.isoformat(timespec="seconds") if isinstance(when, dt.datetime) else str(when)
    return {"board": board, "host": host, "kind": "build", "since": since, "heartbeat": since}


def _claimed_pr(fake_gh, task_id, block):
    """A draft PR on factory/TASK carrying `block`'s claim, as GitHub would list it."""
    s = json.loads(fake_gh.read_text()) if fake_gh.is_file() else {"prs": {}, "calls": []}
    pr = {"url": f"https://github.test/pr/{len(s['prs']) + 1}", "state": "OPEN", "base": "main",
          "title": f"factory/{task_id}",
          "body": f"<!-- factory-claim {json.dumps(block)} -->\n"
                  f"The factory is building this task on {block['host']} since "
                  f"{block['since'][11:16]} UTC. This draft becomes ready when its gates pass.\n",
          "isDraft": True}
    s["prs"][f"factory/{task_id}"] = pr
    fake_gh.write_text(json.dumps(s))
    return pr


def _claim_over(fake_gh, task_id):
    """The claiming board's draft PR closes carrying no failed-claim block, so its claim is gone."""
    s = json.loads(fake_gh.read_text())
    s["prs"][f"factory/{task_id}"].update(state="CLOSED", isDraft=False, body="")
    fake_gh.write_text(json.dumps(s))


def test_the_claimed_draft_pr_fixture_is_recorded_and_goes_silent(repo, home, board, fake_gh):
    """What the tests below build on: a draft PR on factory/TASK whose body starts with another
    board's claim block is recorded by a refresh as that board's claim — never taken up as this
    board's PR — and readiness names the holder while the heartbeat is within claims.TTL, offering
    the claim to a run only once the heartbeat is older."""
    _plans(repo, alpha=_task("a-t01"))
    board.sync(contracts.load_all(repo))
    pr = _claimed_pr(fake_gh, "a-t01", _claim_block())
    assert main(["status", "--refresh"]) == 0                     # as the worker's own refresh does
    row = board.task("a-t01")
    assert row["status"] == "queued" and not row["pr_url"]       # the claimed draft is not taken up
    recorded = json.loads(row["claim"])
    assert recorded["host"] == "devbox-b" and recorded["url"] == pr["url"]
    assert board.readiness("a-t01").startswith("claimed on devbox-b since")

    silent = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=claims.TTL + 60)
               ).isoformat(timespec="seconds")
    _claimed_pr(fake_gh, "a-t01", _claim_block(when=silent))
    body = json.loads(fake_gh.read_text())["prs"]["factory/a-t01"]["body"]
    assert claims.parse(body)["heartbeat"] == silent             # the edit aged the PR's bytes
    assert main(["status", "--refresh"]) == 0
    assert board.readiness("a-t01").startswith("claim on devbox-b silent since")


def test_the_worker_skips_tasks_claimed_by_other_boards(repo, home, board, fake_gh, capsys):
    """A task whose recorded claim heartbeats within claims.TTL — another board's live claim, as the
    refresh records it — never starts, while the rest of the board runs; once nothing can start, the
    worker's waiting line ends with how many tasks other boards claim."""
    _plans(repo, alpha=_task("a-t01") + _task("a-t02"))
    board.sync(contracts.load_all(repo))
    _claimed_pr(fake_gh, "a-t01", _claim_block())              # devbox-b's live claim on a-t01
    clock = Clock()
    launcher = Launcher(board, clock, sha=_sha(repo), seconds=10.0)
    assert worker.run(repo, home, _args(budget=100.0), launch=launcher,
                      clock=clock.time, sleep=clock.sleep) == 0
    out = capsys.readouterr().out

    assert launcher.started == ["a-t02"]                       # the claimed task never starts
    assert _events(out, "start", "a-t01") == []
    row = board.task("a-t01")
    assert row["status"] == "queued" and not row["pr_url"]     # left where the refresh recorded it
    lines = _waiting_lines(out)
    assert len(lines) == 1                                    # said once, at the idle poll
    assert lines[0].endswith("1 task(s) claimed by other boards")


def test_a_stale_claim_is_startable(repo, home, board, fake_gh, capsys):
    """A task whose recorded claim is older than claims.TTL is startable under the other rules, so
    the worker starts it and its run takes the claim over."""
    _plans(repo, alpha=_task("a-t01"))
    board.sync(contracts.load_all(repo))
    silent = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=claims.TTL + 60)
              ).isoformat(timespec="seconds")
    _claimed_pr(fake_gh, "a-t01", _claim_block(when=silent))   # devbox-b went silent mid-claim
    clock = Clock()
    launcher = Launcher(board, clock, sha=_sha(repo), seconds=10.0)
    assert worker.run(repo, home, _args(budget=100.0), launch=launcher,
                      clock=clock.time, sleep=clock.sleep) == 0
    out = capsys.readouterr().out

    assert launcher.started == ["a-t01"]                      # its run takes the claim over
    assert len(_events(out, "start", "a-t01")) == 1
    row = board.task("a-t01")
    assert row["status"] == "pr_open" and row["pr_url"]


def test_a_child_that_lost_its_claim_is_tried_again_later(repo, home, board, fake_gh, capsys):
    """A child that exits 75 — it lost a race the refresh hadn't seen yet — is logged
    `claimed TASK: NOTE`, counts as neither refused nor failed, and is started again at a later
    poll once the refresh no longer records a live claim."""
    _plans(repo, alpha=_task("a-t01"))
    board.sync(contracts.load_all(repo))
    note = (f"claimed by devbox-b since {dt.datetime.now(dt.timezone.utc):%H:%M} UTC: "
            "https://github.test/pr/9")
    holder = []                # [launcher], so the clock's sleep hooks reach the launcher they wind
    clock = Clock(on_sleep=_chain(
        _do_at(2.0, lambda: _claimed_pr(fake_gh, "a-t01", _claim_block())),   # the race, still unseen
        _do_at(45.0, lambda: (_claim_over(fake_gh, "a-t01"),                   # devbox-b's claim ends…
                              holder[0].overrides.update({"a-t01": {"seconds": 10.0, "outcome": "pr"}}))),
        _halt_at(80.0),                       # a daemon worker would keep waiting; that's enough
    ))
    launcher = Launcher(board, clock, sha=_sha(repo))
    holder.append(launcher)
    launcher.overrides["a-t01"] = {"seconds": 10.0, "outcome": "claimed", "note": note,
                                  "stderr": note + "\n"}
    with pytest.raises(Halted):               # no --until-idle: it waits, and the later poll retries
        worker.run(repo, home, _args(budget=100.0, poll=30.0, until_idle=False), launch=launcher,
                   clock=clock.time, sleep=clock.sleep)
    out = capsys.readouterr().out

    assert launcher.started == ["a-t01", "a-t01"]             # tried again once the claim is gone
    assert launcher.children[1].launched_at >= 60.0           # never before the poll that saw it gone
    claimed = _events(out, "claimed", "a-t01")
    assert len(claimed) == 1 and claimed[0].endswith(f"a-t01: {note}")
    assert "stayed queued" not in out                          # the exit is neither a refusal…
    assert _events(out, "retry", "a-t01") == []               # …nor a failure
    assert board.task("a-t01")["status"] == "pr_open"         # and the later run ends with its PR


def test_a_claim_that_failed_today_on_another_board_waits_for_tomorrow(repo, home, board, capsys):
    """devbox-t03's daily rule also counts a claim that failed today — on any board — as a run that
    started today: a failed task whose claim_failed_at is since 00:00 UTC today waits for tomorrow,
    even though none of this board's own runs started today."""
    _plans(repo, alpha=_task("a-t01") + _task("a-t02"))
    board.sync(contracts.load_all(repo))
    yesterday = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1)).isoformat(timespec="seconds")
    rid = board.start_run("a-t01", "build", 1, model="openrouter:z-ai/glm-5.3")
    board.claim("a-t01", os.getpid())                         # it ran here yesterday, and failed
    board.finish_run(rid, "failed")
    board.conn.execute("UPDATE runs SET started_at=? WHERE id=?", (yesterday, rid))
    board.conn.commit()
    # …and its claim failed today, on another board: the refresh keeps the time on this board.
    board.update("a-t01", status="failed", note="the build failed", progress=None, pid=None,
                 claim_failed_at=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"))

    clock = Clock()
    launcher = Launcher(board, clock, sha=_sha(repo), seconds=10.0)
    assert worker.run(repo, home, _args(budget=100.0), launch=launcher,
                      clock=clock.time, sleep=clock.sleep) == 0
    out = capsys.readouterr().out
    assert launcher.started == ["a-t02"]                      # a-t01 waits for tomorrow
    assert _events(out, "start", "a-t01") == []
    lines = _waiting_lines(out)
    assert len(lines) == 1 and lines[0].endswith("1 failed task(s) retry after 00:00 UTC")
    assert board.task("a-t01")["status"] == "failed"

    # Once the failed claim is yesterday's, the daily rule lets the task run again.
    board.update("a-t01", claim_failed_at=yesterday)
    capsys.readouterr()
    clock2 = Clock()
    launcher2 = Launcher(board, clock2, sha=_sha(repo), seconds=10.0)
    assert worker.run(repo, home, _args(budget=100.0), launch=launcher2,
                      clock=clock2.time, sleep=clock2.sleep) == 0
    out2 = capsys.readouterr().out
    assert launcher2.started == ["a-t01"]                      # retried once the day rolls over
    assert len(_events(out2, "retry", "a-t01")) == 1
    assert board.task("a-t01")["status"] == "pr_open"
