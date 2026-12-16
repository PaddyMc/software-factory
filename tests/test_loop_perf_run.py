"""The agent-loop evaluation runner (docs/plans/agent-loop-perf.md#operating-the-evaluation).

`benchmarks/agent-loop/run.py` is the operator's entry point, run from a trusted driver
checkout.  Each test below builds one as a throwaway git repository holding the runner
itself (copied byte for byte from this repository), the pinned three-case suite
(`benchmarks/agent-loop/cases`) and the two arm revisions, so nothing here talks to a
network.  The pinned interface:

    python3 benchmarks/agent-loop/run.py preview --baseline-ref BASE --candidate-ref CANDIDATE
    python3 benchmarks/agent-loop/run.py run --baseline-ref BASE --candidate-ref CANDIDATE --max-cost USD
    python3 benchmarks/agent-loop/run.py run --confirm FIRST.json --max-cost USD
    python3 benchmarks/agent-loop/run.py report --evidence RESULT.json

Exit codes are 0 for pass, 1 for regression and 2 for everything else: an inconclusive
or unusable window, and every refusal made before a single cell is scheduled.

Both flows (`default` and `strict`) run over every case of the driver checkout's own
`benchmarks/agent-loop/cases` with three repeats per arm -- 36 cells, scheduled serially,
one cell at a time, the arm order counterbalanced.  Each arm is that arm's ref resolved
once to an immutable commit and checked out on its own: its own checkout and its own
state directory, even when both refs resolve to the same commit.  Each cell runs the
arm's bench in the arm's checkout, with the one-cell interface of `factory.bench.run`:

    --case ID --cases DIR --flow NAME --dir DIR --max-attempts N --cost-limit USD
    [--no-sandbox only when the sandbox is off]     (never --model: the override stays unset)

and the cell's `--dir` path -- or the bench's working directory -- names its arm,
`baseline` or `candidate`.

$AGENT_LOOP_BENCH is the test seam: an executable that replaces the arm's bench for
every cell.  When it is set the runner treats each arm as provisioned -- no uv, pip or
venv is run -- and starts exactly `[<that executable>, <the cell arguments>]` per
scheduled cell.  Provider credentials never reach a preview.  Prices are known through
factory's cached OpenRouter table ($FACTORY_HOME/cache/openrouter-prices-v2.json); a
model without a price fails preview and run alike, named in the message.  A live run
requires an explicit positive `--max-cost`.  Each cell's `--cost-limit` is the remaining
allowance -- the budget minus the spend recorded so far -- and scheduling stops once the
allowance is gone; a window that ran out still records the cells it never started.

The bench owns the outcome: it leaves `<dir>/cell.json` (outcome, attempts, cost_usd,
wall `seconds`, failure) and `<dir>/factory.db` (one runs row per role invocation, with
started_at/ended_at, the way `run_cell` leaves one behind).  The runner owns cell
identity: cell.json's variant/case/repeat are distrusted and overridden from the
schedule.  Each cell's saved durations come from its own database -- `model` (the summed
non-gates role seconds), `gates` (the gates step's seconds) and `setup` (the wall
remainder) -- under a `durations` key of the saved cell.

The verdict is `factory.bench.loop_verdict.verdict`'s record: computed over the two arm
records of a window, and over the first window plus its confirmation for `run --confirm`,
which re-pins the revisions recorded in the first window's evidence and runs a fresh
window.  One evidence file is saved per window, outside git, its location printed as an
`evidence: <path>` line, into its own result directory:

    {"baseline": <arm record>, "candidate": <arm record>,   # loop_verdict's input shape
     "verdict": <the verdict record>,                        # verdict, flow, reasons, flows
     "status": "complete" | "exhausted" | "interrupted" | "partial",
     "budget_usd": <the shared budget>, "spent_usd": <total spend>,
     "confirm_of": <the confirmed window's evidence>}        # only when run with --confirm

An arm record carries its pinned revision under one of loop_verdict's source fields
(arm_commit/commit/source_sha/source_revision/revision), its run identity (id, repeat,
sandbox, max_attempts, ended_at), the resolved per-flow steps -- model, max_steps and
prompt_sha per step: the per-role config and prompt identities from that revision -- the
case digests (shared across the arms: the workload is fixed) and every planned cell,
finished or not-run, with outcome, wall seconds, cost_usd and the setup/model/gates
durations.

`run` and `report` print the verdict for each flow -- a `verdict: <outcome>` line, then
`default: <outcome>` and `strict: <outcome>` lines -- the changed role configuration
(both the baseline and the candidate model spec of every role whose resolved config
moved between the two revisions), a time breakdown naming setup, model and gates, and
the window's spend as a `spend: $<usd>` line.  `report` rescoring is offline: it
recomputes the verdict from the recorded cells of one evidence file -- an edited record
changes the answer -- and never starts a bench cell.  A second `run` while another is
still executing is refused on the same runner (the same driver checkout and
$FACTORY_HOME), without starting a single cell, and the one-run lock is released when the
run ends, however it ends.

The fixture bench executable these tests install scripts its cells from
$AGENT_LOOP_BENCH_SCRIPT -- `defaults` (outcome, cost_usd, seconds, failure) plus `rules`
that may match arm, flow, case and the repeat index within the window (1-based, in
schedule order) -- records every invocation to $AGENT_LOOP_BENCH_LOG (one JSON line per
cell, its t0 at start and t1 patched in when the cell ends), and, while the file named by
$AGENT_LOOP_BENCH_BLOCK exists, waits.  Each window gets its own log file, so counters
and line counts stay per window.
"""

import contextlib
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

from conftest import git
from factory import prices

REPO = Path(__file__).resolve().parents[1]
RUNNER = REPO / "benchmarks" / "agent-loop" / "run.py"
SUITE = REPO / "benchmarks" / "agent-loop" / "cases"
FLOWS = ("default", "strict")
REPEATS = 3
CASE_IDS = tuple(sorted(path.name for path in SUITE.iterdir() if path.is_dir()))
CELLS_PER_ARM = len(FLOWS) * len(CASE_IDS) * REPEATS          # 18
PLANNED_CELLS = 2 * CELLS_PER_ARM                             # 36
BASE_REF = "baseline-arm"
CAND_REF = "candidate-arm"
BASELINE_BUILDER = "openrouter:baseline-builder"
CANDIDATE_BUILDER = "openrouter:candidate-builder"
SHARED_MODELS = {"plan": "openrouter:agentloop-planner", "test": "openrouter:agentloop-tester",
                 "review": "openrouter:agentloop-reviewer", "verify": "openrouter:agentloop-verifier"}
ALL_MODELS = tuple(SHARED_MODELS.values()) + (BASELINE_BUILDER, CANDIDATE_BUILDER)
NOT_RUN_OUTCOMES = ("skipped", "not_run", "not run", "stopped")
WALL_SECONDS = 130.0
MODEL_SECONDS = 110.0
GATES_SECONDS = 10.0
SETUP_SECONDS = WALL_SECONDS - MODEL_SECONDS - GATES_SECONDS
SOURCE_FIELDS = ("arm_commit", "commit", "source_sha", "source_revision", "revision")
MISSING_TOOL = "agentloop-no-such-tool"


# --------------------------------------------------------------- driver fixture


def _models(builder: str) -> dict:
    return {**SHARED_MODELS, "build": builder}


def _config_text(models: dict) -> str:
    return (f"name: agent-loop-driver\n"
            "flow: default\n"
            "flows:\n"
            "  default: [plan, build, review, gates, verify]\n"
            "  strict: [test, build, review, gates, verify]\n"
            "models:\n"
            f"  plan: {models['plan']}\n"
            f"  test: {models['test']}\n"
            f"  build: {models['build']}\n"
            f"  review: {models['review']}\n"
            f"  verify: {models['verify']}\n"
            "max_steps:\n"
            "  plan: 17\n"
            "  build: 12\n")


def _agent_text(role_file: str, model: str, arm: str | None = None) -> str:
    limits = {"planner": 17, "builder": 12, "tester": 20, "reviewer": 20, "verifier": 20}
    tail = (f" of the agent-loop evaluation, {arm} arm.\n" if arm is not None
            else " of the agent-loop evaluation.\n")
    return (f"---\nmodel: {model}\nmax_steps: {limits[role_file]}\n---\n"
            f"You are the {role_file}{tail}")


def build_driver(root: Path) -> tuple[Path, str, str]:
    """A trusted driver checkout: the runner, the pinned suite and both arm revisions.

    Returns the driver directory and the two immutable commits, `baseline` then
    `candidate`.  The candidate revision moves exactly one thing: the build role's
    resolved model and prompt, so a resolved per-role config is provably from the arm's
    own revision.
    """
    driver = root / "driver"
    (driver / "benchmarks/agent-loop").mkdir(parents=True)
    if RUNNER.is_file():
        shutil.copy2(RUNNER, driver / "benchmarks/agent-loop/run.py")
    shutil.copytree(SUITE, driver / "benchmarks/agent-loop/cases")
    agents = driver / ".factory/agents"
    agents.mkdir(parents=True)
    (driver / ".factory/config.yaml").write_text(_config_text(_models(BASELINE_BUILDER)))
    for role_file, kind in (("planner", "plan"), ("tester", "test"), ("builder", "build"),
                            ("reviewer", "review"), ("verifier", "verify")):
        model = BASELINE_BUILDER if kind == "build" else SHARED_MODELS[kind]
        arm = "baseline" if kind == "build" else None
        (agents / f"{role_file}.md").write_text(_agent_text(role_file, model, arm))
    (driver / "AGENTS.md").write_text("# Agent-loop driver fixture\n")
    (driver / ".gitignore").write_text("__pycache__/\n")
    git(driver, "init", "-q", "-b", "main")
    git(driver, "add", "-A")
    git(driver, "commit", "-q", "-m", "the baseline arm revision")
    base = git(driver, "rev-parse", "HEAD")
    git(driver, "branch", BASE_REF)
    (driver / ".factory/config.yaml").write_text(_config_text(_models(CANDIDATE_BUILDER)))
    (agents / "builder.md").write_text(_agent_text("builder", CANDIDATE_BUILDER, "candidate"))
    git(driver, "add", "-A")
    git(driver, "commit", "-q", "-m", "the candidate arm revision")
    candidate = git(driver, "rev-parse", "HEAD")
    git(driver, "tag", CAND_REF)
    return driver, base, candidate


@pytest.fixture
def driver(tmp_path: Path) -> tuple[Path, str, str]:
    """One driver checkout per test: arm checkouts, locks and runs never leak between tests."""
    return build_driver(tmp_path)


@contextlib.contextmanager
def broken_case(driver: Path, case: str = "loop-prbody"):
    """A case whose `requires` names a command no sandbox provides, restored afterwards."""
    path = driver / "benchmarks/agent-loop/cases" / case / "case.yaml"
    original = path.read_text()
    assert "requires:" in original, original
    path.write_text(original.replace("requires:", f"requires:\n- {MISSING_TOOL}", 1))
    try:
        yield
    finally:
        path.write_text(original)


# --------------------------------------------------------------- the fixture bench

# One scripted cell of the arm's bench, invoked per cell with the native one-cell
# interface.  It identifies its arm from the --dir/cwd path, derives the repeat by
# counting this window's earlier invocations of the same (arm, flow, case) in the log,
# scripts the outcome from $AGENT_LOOP_BENCH_SCRIPT, and leaves what a real cell leaves
# behind: cell.json and factory.db.
BENCH_BODY = r'''
import datetime as dt
import json
import os
import re
import sys
import time
from pathlib import Path


def flag(args, name, default=None):
    return args[args.index(name) + 1] if name in args else default


args = sys.argv[1:]
case_id = flag(args, "--case")
flow = flag(args, "--flow")
cases_dir = flag(args, "--cases")
directory = Path(flag(args, "--dir"))
cost_limit = float(flag(args, "--cost-limit"))
sandbox_off = "--no-sandbox" in args
log_path = Path(os.environ["AGENT_LOOP_BENCH_LOG"])
script = json.loads(Path(os.environ["AGENT_LOOP_BENCH_SCRIPT"]).read_text())

hint = set(re.findall(r"baseline|candidate", str(directory) + " " + os.getcwd()))
arm = hint.pop() if len(hint) == 1 else None

log_path.parent.mkdir(parents=True, exist_ok=True)
prior = []
if log_path.is_file():
    for line in log_path.read_text().splitlines():
        try:
            prior.append(json.loads(line))
        except ValueError:
            pass
repeat = 1 + sum(1 for row in prior
                 if row.get("arm") == arm and row.get("flow") == flow and row.get("case") == case_id)

t0 = time.time()
row = {"argv": args, "cwd": os.getcwd(), "arm": arm, "flow": flow, "case": case_id,
       "repeat": repeat, "dir": str(directory), "cases_dir": cases_dir,
       "cost_limit": cost_limit, "sandbox_off": sandbox_off,
       "builder_model": None, "t0": t0, "t1": None}
builder = Path.cwd() / ".factory" / "agents" / "builder.md"
if builder.is_file():
    found = re.search(r"^model:\s*(\S+)", builder.read_text(), re.M)
    if found:
        row["builder_model"] = found.group(1)
with log_path.open("a") as handle:
    handle.write(json.dumps(row) + "\n")

block = os.environ.get("AGENT_LOOP_BENCH_BLOCK")
if block and Path(block).exists():
    deadline = time.time() + 120
    while Path(block).exists() and time.time() < deadline:
        time.sleep(0.02)

cell = dict(script.get("defaults", {"outcome": "solved", "cost_usd": 1.0, "seconds": 130.0}))
for rule in script.get("rules", []):
    if (rule.get("arm") in (None, arm) and rule.get("flow") in (None, flow)
            and rule.get("case") in (None, case_id) and rule.get("repeat") in (None, repeat)):
        cell.update({key: value for key, value in rule.items()
                     if key not in ("arm", "flow", "case", "repeat")})
        break

from factory.contracts import Task
from factory.db import open_db

task = Task(id=case_id + "-t01", goal="Goal of " + case_id, spec_refs=(), depends_on=(),
            non_goals=(), acceptance=("The worked example passes",),
            verification=("uv run --offline pytest -q",), risk="low",
            plan="docs/plans/agent-loop-perf.md")
directory.mkdir(parents=True, exist_ok=True)
db = open_db(directory)
db.upsert_task(task)
db.update(task.id, status="merged" if cell.get("outcome") == "solved" else "failed",
          attempts=1, candidate_sha="c" * 40, base_sha="b" * 40,
          cost_usd=float(cell.get("cost_usd", 1.0)))


def role_model(role_file):
    path = Path.cwd() / ".factory" / "agents" / (role_file + ".md")
    if not path.is_file():
        return None
    found = re.search(r"^model:\s*(\S+)", path.read_text(), re.M)
    return found.group(1) if found else None


STEPS = {
    "default": [("plan", "plan", "planner", 30.0), ("build", "build", "builder", 70.0),
                ("gates", "verify", None, 10.0), ("review", "review", "reviewer", 5.0),
                ("verify", "verify", "verifier", 5.0)],
    "strict": [("test", "test", "tester", 40.0), ("build", "build", "builder", 60.0),
               ("gates", "verify", None, 10.0), ("review", "review", "reviewer", 5.0),
               ("verify", "verify", "verifier", 5.0)],
}
day = dt.datetime(2026, 12, 15, 9, 0, 0, tzinfo=dt.timezone.utc)
clock = 0.0
share = float(cell.get("cost_usd", 1.0)) / 5.0
for step, role, role_file, span in STEPS[flow]:
    model = None if role_file is None else role_model(role_file)
    run_id = db.start_run(task.id, role, 1, model=model, flow=flow, step=step)
    db.progress(task.id, run_id, step + " progress", 1, 10, 5, share)
    db.finish_run(run_id, "pass", "ok")
    started = (day + dt.timedelta(seconds=clock)).isoformat(timespec="seconds")
    clock += span
    ended = (day + dt.timedelta(seconds=clock)).isoformat(timespec="seconds")
    db.conn.execute("UPDATE runs SET started_at=?, ended_at=? WHERE id=?", (started, ended, run_id))
db.conn.commit()
db.close()

(directory / "cell.json").write_text(json.dumps({
    "variant": "child", "case": "child", "repeat": 0,   # the runner owns cell identity
    "outcome": cell.get("outcome", "solved"), "attempts": 1,
    "cost_usd": float(cell.get("cost_usd", 1.0)), "seconds": float(cell.get("seconds", 130.0)),
    "model_calls": 5, "tokens_in": 50, "tokens_out": 25, "failure": cell.get("failure"),
}))

lines = [line for line in log_path.read_text().splitlines() if line.strip()]
if lines:
    rows = [json.loads(line) for line in lines]
    rows[-1]["t1"] = time.time()
    log_path.write_text("".join(json.dumps(entry) + "\n" for entry in rows))
sys.exit(0)
'''


def write_bench(root: Path) -> Path:
    """Install the fixture bench executable, run by the same interpreter as the tests."""
    bench = root / "fixture-bench.py"
    bench.write_text("#!" + sys.executable + "\n" + BENCH_BODY)
    bench.chmod(0o755)
    return bench


def write_script(root: Path, defaults: dict, rules=()) -> Path:
    """The fixture bench's scripted outcomes, one file per window."""
    used = len(list(root.glob("bench-script-*.json")))
    path = root / f"bench-script-{used + 1}.json"
    path.write_text(json.dumps({"defaults": defaults, "rules": list(rules)}))
    return path


def solved_defaults(cost: float = 1.0) -> dict:
    return {"outcome": "solved", "cost_usd": cost, "seconds": WALL_SECONDS, "failure": None}


def seed_prices(home: Path, drop: tuple[str, ...] = ()) -> None:
    """Every active model priced through factory's cached OpenRouter table."""
    os.environ["FACTORY_HOME"] = str(home)
    table = {model.split(":", 1)[1]: {"prompt": 1e-06, "completion": 2e-06}
             for model in ALL_MODELS if model.split(":", 1)[1] not in drop}
    prices.cache_path().parent.mkdir(parents=True, exist_ok=True)
    prices.cache_path().write_text(json.dumps(table))


# --------------------------------------------------------------- driving the runner


def bench_env(home: Path, bench: Path, log: Path, script: Path, *, credentials: bool = True,
              block: Path | None = None) -> dict:
    env = os.environ.copy()
    env["FACTORY_HOME"] = str(home)
    env["AGENT_LOOP_BENCH"] = str(bench)
    env["AGENT_LOOP_BENCH_LOG"] = str(log)
    env["AGENT_LOOP_BENCH_SCRIPT"] = str(script)
    if block is not None:
        env["AGENT_LOOP_BENCH_BLOCK"] = str(block)
    if credentials:
        env["OPENROUTER_API_KEY"] = "agent-loop-test-key"
    else:
        env.pop("OPENROUTER_API_KEY", None)
    return env


def runner_command(driver: Path, *args: str) -> list[str]:
    return [sys.executable, str(driver / "benchmarks/agent-loop/run.py"), *args]


def invoke(driver: Path, *args: str, env: dict, timeout: float = 600.0):
    return subprocess.run(runner_command(driver, *args), cwd=driver, env=env,
                          capture_output=True, text=True, timeout=timeout)


def read_log(log: Path) -> list[dict]:
    if not log.is_file():
        return []
    rows = []
    for line in log.read_text().splitlines():
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except ValueError:      # a cell patching in its end time can be read mid-write
            pass
    return rows


def wait_for_lines(log: Path, count: int, timeout: float = 120.0) -> list[dict]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        rows = read_log(log)
        if len(rows) >= count:
            return rows
        time.sleep(0.05)
    raise AssertionError(f"only {len(read_log(log))} bench invocations after {timeout}s")


# --------------------------------------------------------------- printed output


def combined(result) -> str:
    text = result.stdout if hasattr(result, "stdout") else ""
    text += "\n" + (result.stderr if hasattr(result, "stderr") else "")
    return text


def evidence_path_of(text: str) -> Path:
    match = re.search(r"^evidence:\s+(\S+)\s*$", text, re.M)
    assert match, f"no saved evidence location was printed:\n{text}"
    path = Path(match.group(1))
    assert path.is_file(), f"the printed evidence file does not exist: {path}"
    return path


def assert_no_evidence_line(text: str) -> None:
    assert not re.search(r"^evidence:\s", text, re.M), f"nothing should have been saved:\n{text}"


def overall_verdict_of(text: str) -> str:
    match = re.search(r"^verdict:\s+(\S+)\s*$", text, re.M)
    assert match, f"no overall verdict was printed:\n{text}"
    return match.group(1)


def flow_verdicts_of(text: str) -> dict:
    verdicts = {}
    for flow in FLOWS:
        match = re.search(rf"^{flow}:\s+(\S+)\s*$", text, re.M)
        assert match, f"no {flow} verdict was printed:\n{text}"
        verdicts[flow] = match.group(1)
    return verdicts


def printed_spend_of(text: str) -> float:
    match = re.search(r"spend[^\n]*?\$\s*([\d.,]+)", text, re.I)
    assert match, f"no spend was printed:\n{text}"
    return float(match.group(1).replace(",", ""))


def assert_printed_text(text: str, *, overall: str, flows: dict, spend: float | None,
                        changed: tuple[str, ...] = (BASELINE_BUILDER, CANDIDATE_BUILDER)) -> None:
    """The verdict for each flow, the changed role configuration, the time breakdown, spend."""
    assert overall_verdict_of(text) == overall
    assert flow_verdicts_of(text) == flows
    if spend is not None:
        assert printed_spend_of(text) == pytest.approx(spend, abs=0.01)
    else:
        assert re.search(r"spend", text, re.I), "no spend was printed"
    for model in changed:
        assert model in text, f"the changed role configuration does not name {model}"
    for phase in ("setup", "model", "gates"):
        assert re.search(phase, text, re.I), f"the time breakdown does not name {phase}"


# --------------------------------------------------------------- the bench log


def _ordered(rows: list[dict]) -> list[dict]:
    return sorted(rows, key=lambda row: row["t0"])


def assert_native_cell_interface(rows: list[dict]) -> None:
    """Every cell runs the arm's bench with the native one-cell interface, no model override."""
    for row in rows:
        for arg in ("--case", "--cases", "--flow", "--dir", "--max-attempts", "--cost-limit"):
            assert arg in row["argv"], f"a cell was started without {arg}: {row['argv']}"
        assert "--model" not in row["argv"], row["argv"]


def assert_full_coverage(rows: list[dict]) -> None:
    """Every arm runs every flow over every case, three repeats each."""
    assert len(rows) == PLANNED_CELLS, f"{len(rows)} cells, not {PLANNED_CELLS}"
    counts = {}
    for row in rows:
        assert row["arm"] in ("baseline", "candidate"), row
        assert row["builder_model"], f"the bench did not run from an arm checkout: {row}"
        key = (row["arm"], row["flow"], row["case"])
        counts[key] = counts.get(key, 0) + 1
    assert set(counts) == {(arm, flow, case) for arm in ("baseline", "candidate")
                           for flow in FLOWS for case in CASE_IDS}
    assert set(counts.values()) == {REPEATS}, counts


def assert_arm_models(rows: list[dict], expected: dict) -> None:
    """Each arm's cells ran from a checkout of that arm's own revision."""
    for row in rows:
        assert row["builder_model"] == expected[row["arm"]], row


def assert_separate_checkouts(rows: list[dict]) -> None:
    cwds = {arm: {row["cwd"] for row in rows if row["arm"] == arm}
            for arm in ("baseline", "candidate")}
    assert cwds["baseline"] and cwds["candidate"], cwds
    assert cwds["baseline"].isdisjoint(cwds["candidate"]), (
        "the two arms must not share one checkout, even at the same revision")


def assert_same_sandbox(rows: list[dict]) -> None:
    assert len({row["sandbox_off"] for row in rows}) == 1, "the arms ran under different sandboxes"


def assert_serial(rows: list[dict]) -> None:
    finished = [row for row in _ordered(rows) if row["t1"] is not None]
    for earlier, later in zip(finished, finished[1:]):
        assert later["t0"] >= earlier["t1"] - 0.01, "cells overlapped: they must run one at a time"


def assert_counterbalanced(rows: list[dict]) -> None:
    balance = 0
    for row in _ordered(rows):
        balance += 1 if row["arm"] == "baseline" else -1
        assert abs(balance) <= 2, "one arm ran far ahead of the other: the order is not balanced"


def assert_remaining_allowance(rows: list[dict], budget: float, cost_per_cell: float) -> None:
    """Each cell starts against the allowance left, and only while some is left."""
    for index, row in enumerate(_ordered(rows)):
        assert row["cost_limit"] == pytest.approx(budget - index * cost_per_cell), row
        assert row["cost_limit"] > 0, row


def assert_frozen_suite(rows: list[dict]) -> None:
    for cases_dir in {row["cases_dir"] for row in rows}:
        path = Path(cases_dir)
        assert path.is_dir(), cases_dir
        assert sorted(p.name for p in path.iterdir() if p.is_dir()) == list(CASE_IDS), cases_dir


def assert_cell_evidence_preserved(rows: list[dict]) -> None:
    for row in rows:
        assert (Path(row["dir"]) / "cell.json").is_file(), f"finished cell evidence was lost: {row}"


# --------------------------------------------------------------- the saved evidence


def load_evidence(path: Path) -> dict:
    return json.loads(path.read_text())


def arm_revision(record: dict) -> str | None:
    run = record.get("run", {})
    for field in SOURCE_FIELDS:
        value = run.get(field)
        if isinstance(value, str) and value:
            return value
    return None


def variant_of(evidence: dict, arm: str, flow: str) -> dict:
    variants = evidence[arm]["variants"]
    if isinstance(variants.get(flow), dict):
        return variants[flow]
    for record in variants.values():
        if isinstance(record, dict) and record.get("flow") == flow:
            return record
    raise AssertionError(f"no resolved {flow} variant for the {arm} arm: {sorted(variants)}")


def steps_of(evidence: dict, arm: str, flow: str) -> dict:
    return {step["name"]: step for step in variant_of(evidence, arm, flow)["steps"]}


def expected_cell_keys() -> set:
    return {(flow, case, repeat) for flow in FLOWS for case in CASE_IDS for repeat in (1, 2, 3)}


def durations_of(cell: dict) -> dict:
    for key in ("durations", "breakdown", "seconds_breakdown"):
        value = cell.get(key)
        if isinstance(value, dict):
            return value
    raise AssertionError(f"the cell carries no setup/model/gates breakdown: {sorted(cell)}")


def assert_window_shape(evidence: dict, *, revisions: dict, builders: dict,
                        moved: tuple[str, ...] = ("build",), cost: float = 1.0) -> None:
    """Both arms' records: pinned revisions, per-revision role configs, the full schedule."""
    assert {"baseline", "candidate", "verdict", "status", "budget_usd", "spent_usd"} <= set(evidence)
    for arm in ("baseline", "candidate"):
        assert arm_revision(evidence[arm]) == revisions[arm], arm
    ids = {evidence[arm]["run"]["id"] for arm in ("baseline", "candidate")}
    assert len(ids) == 2, "the two arms must not share one bench run id"
    for arm in ("baseline", "candidate"):
        run = evidence[arm]["run"]
        assert run.get("sandbox") is True, f"{arm}: the run must be recorded sandboxed"
        assert run.get("repeat") == REPEATS
        assert isinstance(run.get("max_attempts"), int) and run["max_attempts"] >= 1
        assert run.get("ended_at"), f"{arm}: the run never ended"
        for flow in FLOWS:
            expected_steps = ({"test", "build", "review", "verify"} if flow == "strict"
                              else {"plan", "build", "review", "verify"})
            steps = steps_of(evidence, arm, flow)
            assert set(steps) == expected_steps, (arm, flow, sorted(steps))
            for name, step in steps.items():
                assert step.get("model"), (arm, flow, name)
                assert isinstance(step.get("max_steps"), int) and step["max_steps"] >= 1
                assert re.fullmatch(r"[0-9a-f]{64}", step.get("prompt_sha") or ""), (arm, flow, name)
            assert steps["build"]["model"] == builders[arm], (arm, flow, steps["build"])
        cells = evidence[arm]["cells"]
        assert len(cells) == CELLS_PER_ARM, f"{arm}: {len(cells)} cells, not {CELLS_PER_ARM}"
        assert {(c["variant"], c["case"], c["repeat"]) for c in cells} == expected_cell_keys()
        for cell in cells:
            assert cell["variant"] in FLOWS
            assert cell["cost_usd"] == pytest.approx(cost), cell
            assert cell["seconds"] == pytest.approx(WALL_SECONDS), cell
            durations = durations_of(cell)
            assert durations["model"] == pytest.approx(MODEL_SECONDS), cell
            assert durations["gates"] == pytest.approx(GATES_SECONDS), cell
            assert (durations["model"] + durations["gates"] + durations["setup"]
                    == pytest.approx(WALL_SECONDS)), cell
    for flow in FLOWS:
        for name in steps_of(evidence, "baseline", flow):
            same = (steps_of(evidence, "baseline", flow)[name]["prompt_sha"]
                    == steps_of(evidence, "candidate", flow)[name]["prompt_sha"])
            assert same == (name not in moved), (flow, name)
    assert evidence["baseline"]["cases"] == evidence["candidate"]["cases"]
    assert set(evidence["baseline"]["cases"]) == set(CASE_IDS)


def assert_outcomes(evidence: dict, arm: str, flow: str, case: str,
                    outcomes: tuple) -> list[dict]:
    cells = [c for c in evidence[arm]["cells"] if (c["variant"], c["case"]) == (flow, case)]
    assert len(cells) == REPEATS, cells
    assert tuple(sorted(c["outcome"] for c in cells)) == tuple(sorted(outcomes)), cells
    return cells


# =============================================================== the tests


def test_preview_resolves_both_real_configurations_without_calls(driver, home, tmp_path):
    """Preview pins both revisions and lists the whole workload, paid for nothing.

    The dry run resolves both refs to immutable commits, lists every case, both arms'
    resolved role assignments (the changed build role's model included), the resolved
    limits and the cell count -- all without provider credentials and without one bench
    call.  A ref that does not resolve, and a model whose price the budget must bound
    but nobody knows, are preview failures that name the cause.
    """
    assert RUNNER.is_file(), "benchmarks/agent-loop/run.py is missing (agent-loop-perf-t04)"
    driver_dir, base_sha, candidate_sha = driver
    bench = write_bench(tmp_path)
    script = write_script(tmp_path, solved_defaults())
    log = tmp_path / "preview-bench-log.jsonl"
    seed_prices(home)
    env = bench_env(home, bench, log, script, credentials=False)

    result = invoke(driver_dir, "preview", "--baseline-ref", BASE_REF,
                    "--candidate-ref", CAND_REF, env=env)
    assert result.returncode == 0, combined(result)
    text = combined(result)
    assert read_log(log) == [], "a preview must not start one bench cell"
    assert_no_evidence_line(text)
    for case in CASE_IDS:
        assert case in text, f"the preview does not list the case {case}"
    assert base_sha in text and candidate_sha in text, "both refs must resolve to commits"
    assert re.search(r"cells", text, re.I) and str(PLANNED_CELLS) in text
    for model in (BASELINE_BUILDER, CANDIDATE_BUILDER, *SHARED_MODELS.values()):
        assert model in text, f"the preview does not list the resolved model {model}"
    for step in ("plan", "test", "build", "review", "verify"):
        assert re.search(rf"\b{step}\b", text), f"the preview does not list the {step} role"
    assert "12" in text and "17" in text and re.search(r"max|steps", text, re.I), \
        "the preview does not list the resolved limits"
    assert re.search(r"baseline", text, re.I) and re.search(r"candidate", text, re.I)

    # no price for a model the budget must bound is a preview failure, naming the model
    seed_prices(home, drop=("candidate-builder",))
    refused = invoke(driver_dir, "preview", "--baseline-ref", BASE_REF,
                     "--candidate-ref", CAND_REF, env=env)
    assert refused.returncode == 2, combined(refused)
    assert "candidate-builder" in combined(refused)
    assert read_log(log) == []
    assert_no_evidence_line(combined(refused))

    seed_prices(home)
    again = invoke(driver_dir, "preview", "--baseline-ref", BASE_REF,
                   "--candidate-ref", CAND_REF, env=env)
    assert again.returncode == 0, combined(again)

    # a ref that does not resolve is a preview failure naming the ref
    unresolved = invoke(driver_dir, "preview", "--baseline-ref", "no-such-arm",
                        "--candidate-ref", CAND_REF, env=env)
    assert unresolved.returncode == 2, combined(unresolved)
    assert "no-such-arm" in combined(unresolved)
    assert read_log(log) == []
    assert_no_evidence_line(combined(unresolved))


def test_run_and_report_use_the_same_recorded_cells(driver, home, tmp_path):
    """One live window, its offline report, and a second window that confirms it.

    The run refuses an unsound workload before the first paid call, then runs the whole
    schedule -- both revisions, both flows, all three cases, three repeats per arm,
    serially and counterbalanced, from each arm's own checkout -- and saves the recorded
    cells.  `report` rescoring recomputes the verdict from exactly those recorded cells
    offline, and `run --confirm` re-pins the same revisions for a fresh window whose
    repeated loss turns the first window's inconclusive verdict into a regression.
    """
    assert RUNNER.is_file(), "benchmarks/agent-loop/run.py is missing (agent-loop-perf-t04)"
    driver_dir, base_sha, candidate_sha = driver
    bench = write_bench(tmp_path)
    seed_prices(home)
    run_args = ("run", "--baseline-ref", BASE_REF, "--candidate-ref", CAND_REF, "--max-cost", "50")

    # the sandbox preflight validates every case before the first paid call
    log = tmp_path / "preflight-log.jsonl"
    script = write_script(tmp_path, solved_defaults())
    with broken_case(driver_dir):
        refused = invoke(driver_dir, *run_args, env=bench_env(home, bench, log, script))
    assert refused.returncode == 2, combined(refused)
    assert "loop-prbody" in combined(refused) and MISSING_TOOL in combined(refused)
    assert read_log(log) == [], "a refused workload must not start one cell"
    assert_no_evidence_line(combined(refused))

    # the window: the candidate loses exactly one repeat of one strict case, so the
    # window alone stays inconclusive pending confirmation
    log = tmp_path / "window-log.jsonl"
    script = write_script(tmp_path, solved_defaults(), rules=[{
        "arm": "candidate", "flow": "strict", "case": "loop-spec", "repeat": 3,
        "outcome": "failed", "failure": "hidden tests"}])
    first = invoke(driver_dir, *run_args, env=bench_env(home, bench, log, script))
    assert first.returncode == 2, combined(first)
    assert_printed_text(combined(first), overall="inconclusive",
                        flows={"default": "pass", "strict": "inconclusive"}, spend=PLANNED_CELLS * 1.0)

    rows = read_log(log)
    assert_native_cell_interface(rows)
    assert_full_coverage(rows)
    assert_arm_models(rows, {"baseline": BASELINE_BUILDER, "candidate": CANDIDATE_BUILDER})
    assert_separate_checkouts(rows)
    assert_same_sandbox(rows)
    assert_serial(rows)
    assert_counterbalanced(rows)
    assert_remaining_allowance(rows, budget=50.0, cost_per_cell=1.0)
    assert_frozen_suite(rows)

    first_path = evidence_path_of(combined(first))
    assert not first_path.resolve().is_relative_to(driver_dir.resolve()), \
        "the evidence file must be saved outside git"
    evidence = load_evidence(first_path)
    assert_window_shape(evidence, revisions={"baseline": base_sha, "candidate": candidate_sha},
                        builders={"baseline": BASELINE_BUILDER, "candidate": CANDIDATE_BUILDER})
    assert evidence["status"] == "complete"
    assert evidence["budget_usd"] == pytest.approx(50.0)
    assert evidence["spent_usd"] == pytest.approx(PLANNED_CELLS * 1.0)
    assert evidence["verdict"]["verdict"] == "inconclusive"
    assert evidence["verdict"]["flows"]["default"]["verdict"] == "pass"
    assert evidence["verdict"]["flows"]["strict"]["verdict"] == "inconclusive"
    for arm in ("baseline", "candidate"):
        for flow in FLOWS:
            for case in CASE_IDS:
                if (arm, flow, case) == ("candidate", "strict", "loop-spec"):
                    continue          # the scripted loss, asserted below
                assert_outcomes(evidence, arm, flow, case, ("solved",) * REPEATS)
    lost = assert_outcomes(evidence, "candidate", "strict", "loop-spec",
                           ("solved",) * (REPEATS - 1) + ("failed",))
    failed = [cell for cell in lost if cell["outcome"] == "failed"]
    assert len(failed) == 1 and failed[0].get("failure") == "hidden tests", failed

    # the report rescores the same recorded cells, offline, without one bench call
    report_log = tmp_path / "report-log.jsonl"
    report = invoke(driver_dir, "report", "--evidence", str(first_path),
                    env=bench_env(home, bench, report_log, script))
    assert report.returncode == 2, combined(report)
    assert_printed_text(combined(report), overall="inconclusive",
                        flows={"default": "pass", "strict": "inconclusive"}, spend=PLANNED_CELLS * 1.0)
    assert read_log(report_log) == []

    # the verdict follows the recorded cells, not a saved copy of it
    edited_path = tmp_path / "edited-evidence.json"
    edited = json.loads(first_path.read_text())
    for cell in edited["candidate"]["cells"]:
        if (cell["variant"], cell["case"]) == ("strict", "loop-spec") and cell["outcome"] == "failed":
            cell.update(outcome="solved", failure=None, seconds=WALL_SECONDS)
    edited_path.write_text(json.dumps(edited))
    rescored = invoke(driver_dir, "report", "--evidence", str(edited_path),
                      env=bench_env(home, bench, report_log, script))
    assert rescored.returncode == 0, combined(rescored)
    assert_printed_text(combined(rescored), overall="pass",
                        flows={"default": "pass", "strict": "pass"}, spend=PLANNED_CELLS * 1.0)

    # a fresh second window confirms the first: the same revisions, new observations,
    # and the repeated loss is a regression
    confirm_log = tmp_path / "confirm-log.jsonl"
    first_bytes = first_path.read_bytes()
    confirm = invoke(driver_dir, "run", "--confirm", str(first_path), "--max-cost", "50",
                    env=bench_env(home, bench, confirm_log, script))
    assert confirm.returncode == 1, combined(confirm)
    assert_printed_text(combined(confirm), overall="regression",
                        flows={"default": "pass", "strict": "regression"}, spend=PLANNED_CELLS * 1.0)
    confirm_rows = read_log(confirm_log)
    assert_full_coverage(confirm_rows)
    assert_arm_models(confirm_rows, {"baseline": BASELINE_BUILDER, "candidate": CANDIDATE_BUILDER})
    assert {row["dir"] for row in confirm_rows}.isdisjoint({row["dir"] for row in rows}), \
        "a confirmation must observe fresh cells"

    second_path = evidence_path_of(combined(confirm))
    assert second_path != first_path
    assert second_path.parent != first_path.parent, "each run needs its own result directory"
    assert first_path.read_bytes() == first_bytes, "the first window's evidence was overwritten"
    second = load_evidence(second_path)
    assert_window_shape(second, revisions={"baseline": base_sha, "candidate": candidate_sha},
                        builders={"baseline": BASELINE_BUILDER, "candidate": CANDIDATE_BUILDER})
    assert second["status"] == "complete"
    assert second["verdict"]["verdict"] == "regression"
    assert second["verdict"]["flows"]["strict"]["verdict"] == "regression"
    assert any(second.get(key) for key in ("confirm_of", "first", "confirmation")), \
        "the confirmation must record the window it confirmed"
    ids = ([evidence[arm]["run"]["id"] for arm in ("baseline", "candidate")]
           + [second[arm]["run"]["id"] for arm in ("baseline", "candidate")])
    assert len(set(ids)) == 4, "a confirmation must be fresh observations, not a replay"
    assert_outcomes(second, "candidate", "strict", "loop-spec",
                    ("solved",) * (REPEATS - 1) + ("failed",))

    # the confirmed regression survives offline rescoring
    rescored_second = invoke(driver_dir, "report", "--evidence", str(second_path),
                             env=bench_env(home, bench, report_log, script))
    assert rescored_second.returncode == 1, combined(rescored_second)
    assert_printed_text(combined(rescored_second), overall="regression",
                        flows={"default": "pass", "strict": "regression"}, spend=PLANNED_CELLS * 1.0)
    assert read_log(report_log) == []


def test_budget_and_interruption_cannot_turn_green(driver, home, tmp_path):
    """No budget, unknown prices, unsound cases, exhaustion or interruption stay red.

    A live run needs an explicit positive shared budget and a price for every active
    model; each refusal happens before one cell is scheduled.  Cells run one at a time
    against the remaining allowance, scheduling stops when the allowance is gone, the
    partial window is recorded -- the cells that never ran included -- and neither the
    run nor its offline report can come back green.  A provider error in one cell and a
    mid-run interruption land the same way, and the interruption leaves the runner free
    to start the next run.
    """
    assert RUNNER.is_file(), "benchmarks/agent-loop/run.py is missing (agent-loop-perf-t04)"
    driver_dir, base_sha, candidate_sha = driver
    bench = write_bench(tmp_path)
    seed_prices(home)
    run_args = ("run", "--baseline-ref", BASE_REF, "--candidate-ref", CAND_REF)
    refusal_log = tmp_path / "refusal-log.jsonl"
    script = write_script(tmp_path, solved_defaults())

    def refuse(*args, message=()):
        result = invoke(driver_dir, *run_args, *args, env=bench_env(home, bench, refusal_log, script))
        assert result.returncode == 2, combined(result)
        text = combined(result)
        assert read_log(refusal_log) == [], "a refused run must not start one cell"
        assert_no_evidence_line(text)
        for part in message:
            assert part in text, f"the refusal does not mention {part}"
        return result

    # an explicit positive budget is required for a live run
    refuse()
    refuse("--max-cost", "0", message=("max-cost", "budget"))
    refuse("--max-cost", "-5", message=("max-cost", "budget"))

    # known prices for the active models
    seed_prices(home, drop=("baseline-builder",))
    refuse("--max-cost", "5", message=("baseline-builder",))
    seed_prices(home)

    # the sandbox preflight validates every case before the first paid call
    with broken_case(driver_dir):
        refuse("--max-cost", "50", message=("loop-prbody", MISSING_TOOL))

    # exhaustion: three-dollar cells against a ten-dollar budget stop after four cells,
    # overspending the last in-flight one, and the partial window is recorded
    log = tmp_path / "exhausted-log.jsonl"
    script = write_script(tmp_path, solved_defaults(cost=3.0))
    exhausted = invoke(driver_dir, *run_args, "--max-cost", "10",
                      env=bench_env(home, bench, log, script))
    assert exhausted.returncode == 2, combined(exhausted)
    assert_printed_text(combined(exhausted), overall="inconclusive",
                        flows={"default": "inconclusive", "strict": "inconclusive"}, spend=12.0)
    rows = read_log(log)
    assert len(rows) == 4, f"{len(rows)} cells ran; scheduling must stop on exhaustion"
    assert_remaining_allowance(rows, budget=10.0, cost_per_cell=3.0)
    assert_cell_evidence_preserved(rows)

    exhausted_path = evidence_path_of(combined(exhausted))
    evidence = load_evidence(exhausted_path)
    assert evidence["status"] in ("exhausted", "partial", "interrupted")
    assert evidence["budget_usd"] == pytest.approx(10.0)
    assert evidence["spent_usd"] == pytest.approx(12.0)
    cells = evidence["baseline"]["cells"] + evidence["candidate"]["cells"]
    assert len(cells) == PLANNED_CELLS, "the evidence must account for every planned cell"
    solved = [cell for cell in cells if cell["outcome"] == "solved"]
    assert len(solved) == 4, solved
    for cell in cells:
        if cell["outcome"] != "solved":
            assert cell["outcome"] in NOT_RUN_OUTCOMES, cell
    assert evidence["verdict"]["verdict"] in ("inconclusive", "unusable")

    report_log = tmp_path / "report-log.jsonl"
    report = invoke(driver_dir, "report", "--evidence", str(exhausted_path),
                    env=bench_env(home, bench, report_log, script))
    assert report.returncode == 2, combined(report)
    assert read_log(report_log) == []

    # a provider error in one cell is recorded, and the window is never green
    log = tmp_path / "error-log.jsonl"
    script = write_script(tmp_path, solved_defaults(), rules=[{
        "arm": "baseline", "flow": "strict", "case": "loop-prbody", "repeat": 1,
        "outcome": "error", "failure": "provider 529"}])
    errored = invoke(driver_dir, *run_args, "--max-cost", "50",
                     env=bench_env(home, bench, log, script))
    assert errored.returncode == 2, combined(errored)
    assert_printed_text(combined(errored), overall="inconclusive",
                        flows={"default": "pass", "strict": "inconclusive"}, spend=PLANNED_CELLS * 1.0)
    assert len(read_log(log)) == PLANNED_CELLS
    evidence = load_evidence(evidence_path_of(combined(errored)))
    assert evidence["status"] == "complete"
    errors = [cell for cell in evidence["baseline"]["cells"] if cell["outcome"] == "error"]
    assert len(errors) == 1, errors
    assert (errors[0]["variant"], errors[0]["case"]) == ("strict", "loop-prbody")
    assert errors[0].get("failure") == "provider 529", errors[0]
    assert evidence["verdict"]["verdict"] in ("inconclusive", "unusable")
    report = invoke(driver_dir, "report", "--evidence", str(evidence_path_of(combined(errored))),
                    env=bench_env(home, bench, report_log, script))
    assert report.returncode == 2, combined(report)

    # an interruption mid-cell: scheduling stops, the partial window is recorded, and
    # the runner is free to start the next run once this one is gone
    log = tmp_path / "interrupted-log.jsonl"
    script = write_script(tmp_path, solved_defaults())
    block = tmp_path / "block-first-cell"
    block.write_text("hold the first cell\n")
    out, err = tmp_path / "interrupted-out.txt", tmp_path / "interrupted-err.txt"
    with open(out, "w") as stdout, open(err, "w") as stderr:
        proc = subprocess.Popen(runner_command(driver_dir, *run_args, "--max-cost", "50"),
                                cwd=driver_dir, env=bench_env(home, bench, log, script, block=block),
                                stdout=stdout, stderr=stderr)
    try:
        wait_for_lines(log, 1)
        proc.send_signal(signal.SIGINT)
    finally:
        block.unlink()
    assert proc.wait(timeout=240) == 2
    text = out.read_text() + "\n" + err.read_text()
    assert len(read_log(log)) == 1, "an interrupted run must stop scheduling cells"
    assert_printed_text(text, overall="inconclusive",
                        flows={"default": "inconclusive", "strict": "inconclusive"}, spend=None)
    interrupted_path = evidence_path_of(text)
    evidence = load_evidence(interrupted_path)
    assert evidence["status"] in ("interrupted", "partial")
    cells = evidence["baseline"]["cells"] + evidence["candidate"]["cells"]
    assert len(cells) == PLANNED_CELLS, "the evidence must account for every planned cell"
    assert sum(cell["outcome"] == "solved" for cell in cells) <= 1
    assert evidence["verdict"]["verdict"] in ("inconclusive", "unusable")
    report = invoke(driver_dir, "report", "--evidence", str(interrupted_path),
                    env=bench_env(home, bench, report_log, script))
    assert report.returncode == 2, combined(report)

    # the one-run lock is gone: the next run goes through and comes back green
    log = tmp_path / "after-interruption-log.jsonl"
    after = invoke(driver_dir, *run_args, "--max-cost", "50",
                   env=bench_env(home, bench, log, script))
    assert after.returncode == 0, combined(after)
    assert len(read_log(log)) == PLANNED_CELLS


def test_schedule_overlap_does_not_start_a_second_run(driver, home, tmp_path):
    """A second timer invocation is refused while a run executes, and freed afterwards.

    These runs use the initial baseline's shape -- both arms pinned to the same commit --
    which also proves the runner keeps the two arms' checkouts separate when the
    revisions coincide.  While the first run is mid-cell, an identical second invocation
    of the same command on the same runner refuses without starting one cell; once the
    first run ends, a third starts into its own result directory and leaves the first
    window's evidence untouched.
    """
    assert RUNNER.is_file(), "benchmarks/agent-loop/run.py is missing (agent-loop-perf-t04)"
    driver_dir, base_sha, candidate_sha = driver
    bench = write_bench(tmp_path)
    seed_prices(home)
    script = write_script(tmp_path, solved_defaults())
    command = runner_command(driver_dir, "run", "--baseline-ref", CAND_REF,
                             "--candidate-ref", CAND_REF, "--max-cost", "50")
    block = tmp_path / "block-first-cell"
    block.write_text("hold the first cell\n")
    first_log = tmp_path / "overlap-first.jsonl"
    second_log = tmp_path / "overlap-second.jsonl"
    third_log = tmp_path / "overlap-third.jsonl"
    out, err = tmp_path / "overlap-out.txt", tmp_path / "overlap-err.txt"

    with open(out, "w") as stdout, open(err, "w") as stderr:
        first = subprocess.Popen(command, cwd=driver_dir,
                                 env=bench_env(home, bench, first_log, script, block=block),
                                 stdout=stdout, stderr=stderr)
    try:
        wait_for_lines(first_log, 1)          # the first run is executing a cell
        second = subprocess.run(command, cwd=driver_dir, timeout=180,
                                 env=bench_env(home, bench, second_log, script, block=block),
                                 capture_output=True, text=True)
        assert block.exists(), "the first run was still executing when the second was refused"
        assert second.returncode != 0, combined(second)
        assert read_log(second_log) == [], "a second run must not start a single cell"
        assert_no_evidence_line(combined(second))
        assert re.search(r"already|in progress|busy|lock", combined(second), re.I), \
            "the refusal must say a run is already going"
    finally:
        block.unlink()
    assert first.wait(timeout=300) == 0

    text = out.read_text() + "\n" + err.read_text()
    assert_printed_text(text, overall="pass", flows={"default": "pass", "strict": "pass"},
                        spend=PLANNED_CELLS * 1.0, changed=())
    rows = read_log(first_log)
    assert_full_coverage(rows)
    assert_arm_models(rows, {"baseline": CANDIDATE_BUILDER, "candidate": CANDIDATE_BUILDER})
    assert_separate_checkouts(rows)
    first_path = evidence_path_of(text)
    evidence = load_evidence(first_path)
    assert evidence["status"] == "complete"
    assert evidence["verdict"]["verdict"] == "pass"
    for arm in ("baseline", "candidate"):
        assert arm_revision(evidence[arm]) == candidate_sha, arm
    assert len({evidence[arm]["run"]["id"] for arm in ("baseline", "candidate")}) == 2

    # the lock is released when the run ends: a later run starts, finishes, and does
    # not touch the finished window's evidence
    first_bytes = first_path.read_bytes()
    third = subprocess.run(command, cwd=driver_dir, timeout=300,
                           env=bench_env(home, bench, third_log, script),
                           capture_output=True, text=True)
    assert third.returncode == 0, combined(third)
    assert len(read_log(third_log)) == PLANNED_CELLS
    third_path = evidence_path_of(combined(third))
    assert third_path != first_path
    assert third_path.parent != first_path.parent, "each run needs its own result directory"
    assert first_path.read_bytes() == first_bytes, "finished evidence was overwritten"
