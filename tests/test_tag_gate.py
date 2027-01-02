"""tag-gate-t03: the `factory tag-gate` command (docs/plans/tag-gate.md#the-tag-gate-command).

`factory tag-gate` takes the notes project (tag-gate-t01) from its starting commit to a merged
release: it preflights what the run needs (the provider keys of its models, git, python3, bwrap
unless --no-sandbox, node when the project's commands use it), materializes the project into
--out, installs the GitHub stand-in (tag-gate-t02) with the project's unit tests as its CI, then
runs the factory's own commands — sync, run, land passes until every task is merged, promote —
as child processes in the project's checkout, merges the promotion PR itself with a merge
commit, and scores main with the hidden checks. All of it inside a spend cap and a timeout,
summarized in --out/summary.json and --out/summary.md, printed, with the failed step named.

Every test here drives the command through `factory.cli.main` in this process, against a
throwaway invoking project, a local origin and the stand-in — never a real model or a real
GitHub. Two seams keep the in-process run honest, both on the command's module
(factory/tag_gate/run.py):

- `launch(argv, cwd=..., env=...)` spawns each step's `python -m factory.cli` child. The
  lifecycle tests replace it to run each step in this process, so the scripted models (installed
  over `agents.build_model`, as tests/test_dev_lifecycle.py installs them) play every role and
  each builder writes its task's solution files. The token test replaces it with a recording
  fake, and the budget test with a real child that spends past the cap and sleeps.
- `HIDDEN_COMMANDS` is the hidden checks the gate scores main with. With the node command left
  out of the project's config and plan the same way when this host has no node, no test skips
  as a whole and the suite stays conclusive without node.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from langchain_core.messages import AIMessage, SystemMessage
from langchain_core.outputs import ChatGeneration, ChatResult

import factory
from conftest import git
from fake_model import ScriptedModel, call

from factory import agents, contracts, scheduler
from factory.cli import main
from factory.db import open_db
from factory.tag_gate import project

SOLUTION = project.NOTES / "solution"
FACTORY_ROOT = Path(factory.__file__).resolve().parents[1]

MODEL = "fake:taggate"
NODE = shutil.which("node") is not None
SANDBOX = [] if shutil.which("bwrap") else ["--no-sandbox"]
TASKS = ("notes-t01", "notes-t02", "notes-t03")

# the project's own tests and the hidden checks that score a release, as tag-gate-t01 states them
UNIT_TESTS = ("python3 -m unittest discover -q -s tests -t .", "node --test tests/*.test.mjs")
HIDDEN_COMMANDS = ("python3 -m unittest -v tag_gate_hidden.test_api tag_gate_hidden.test_served",
                  "node --test tag_gate_hidden/notes.test.mjs")

# each builder writes its task's own files: the reference solution's, split by task
T01_FILES = ("notes/server.py", "notes/store.py", "tests/_server.py", "tests/test_api.py")
T02_FILES = ("web/notes.js", "web/app.js", "web/index.html", "tests/notes.test.mjs")
T03_FILES = ("tests/test_served.py", "README.md")

# the invoking project's effective config: what the materialized project takes from it
INVOKING_CONFIG = """\
name: invoking
trunk: main
flow: default
flows:
  default: [build, review, gates]
models:
  build: fake:builder
  review: fake:reviewer
  land: fake:lander
  release: fake:releaser
max_steps:
  build: 8
  review: 8
"""

# A visible test that never asserts the listing order: what a builder writes while its store
# lists its notes oldest first — the order the hidden check pins. It keeps the rest of the
# API's contract, so land's gates still pass it.
WEAK_TEST_API = '''\
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from tests._server import RunningServer


class ApiTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database = Path(self.temporary.name) / "notes.sqlite3"
        self.server = RunningServer(self.database)
        self.addCleanup(self.server.stop)
        self.server.start()

    def request(self, method, path, value=None, raw=None):
        status, content_type, body = self.server.request(method, path, value, raw)
        self.assertEqual(content_type, "application/json")
        return status, json.loads(body) if body else None, body

    def test_create_and_fetch_notes(self):
        status, first, _ = self.request("POST", "/api/notes", {"title": "First"})
        self.assertEqual(status, 201)
        self.assertEqual(set(first), {"id", "title", "body", "created_at"})
        self.assertIsNotNone(datetime.fromisoformat(first["created_at"]).utcoffset())
        status, second, _ = self.request(
            "POST", "/api/notes", {"title": "Second", "body": "Text"})
        self.assertEqual(status, 201)
        status, notes, _ = self.request("GET", "/api/notes")
        self.assertEqual(status, 200)
        self.assertEqual({note["id"] for note in notes}, {first["id"], second["id"]})
        status, fetched, _ = self.request("GET", "/api/notes/%d" % first["id"])
        self.assertEqual((status, fetched), (200, first))

    def test_missing_notes_have_the_json_404(self):
        status, error, _ = self.request("GET", "/api/notes/999")
        self.assertEqual((status, error), (404, {"error": "not found"}))


if __name__ == "__main__":
    unittest.main()
'''

# The same blindness for the frontend: a visible node test that checks the requests but never
# the escaping, while renderNotes doesn't escape.
WEAK_NOTES_TEST = '''\
import assert from 'node:assert/strict';
import test from 'node:test';

import {createNote, loadNotes} from '../web/notes.js';

function response(status, value) {
  return {
    status,
    ok: status >= 200 && status < 300,
    async json() {
      if (status === 204) throw new Error('no JSON body');
      return value;
    },
  };
}

test('loadNotes and createNote make the documented requests', async () => {
  const calls = [];
  const notes = [{id: 1, title: 'One', body: '', created_at: '2026-01-01T00:00:00+00:00'}];
  const fetchFn = async (path, options) => {
    calls.push([path, options]);
    return response(calls.length === 1 ? 200 : 201, calls.length === 1 ? notes : notes[0]);
  };
  assert.deepEqual(await loadNotes(fetchFn), notes);
  assert.deepEqual(await createNote(fetchFn, 'One', ''), notes[0]);
  assert.deepEqual(calls[0], ['/api/notes', {method: 'GET'}]);
  assert.equal(calls[1][0], '/api/notes');
  assert.equal(calls[1][1].method, 'POST');
  assert.equal(calls[1][1].headers['Content-Type'], 'application/json');
  assert.deepEqual(JSON.parse(calls[1][1].body), {title: 'One', body: ''});
});
'''


# ----------------------------------------------------------------------------------------- helpers


def _gate():
    """The tag-gate command's module, where the two seams live (see the module docstring)."""
    import importlib

    for name in ("run", "gate", "command"):
        try:
            return importlib.import_module(f"factory.tag_gate.{name}")
        except ModuleNotFoundError as error:
            if f"factory.tag_gate.{name}" not in str(error):
                raise
    pytest.fail("factory/tag_gate/run.py (the tag-gate command's module) does not exist yet")


def _commands(cmds):
    """The commands this host may execute: a node command runs only when node is on PATH."""
    return tuple(cmd for cmd in cmds if NODE or not cmd.startswith("node "))


def _invoking_project(root: Path) -> Path:
    """A git repo whose effective config the gate builds the notes project's config from."""
    (root / ".factory").mkdir(parents=True)
    (root / ".factory" / "config.yaml").write_text(INVOKING_CONFIG)
    (root / "AGENTS.md").write_text("# Invoking project\n\nOnly its config matters here.\n")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "init")
    return root


def _nodeless_repo(dest: Path) -> Path | None:
    """The notes project with its node commands left out, for a host that has no node.

    The project's unit tests and the notes-t02 contract's verification run node; without a
    node binary the gate's preflight would refuse to run and its CI could never pass, so the
    node command is taken out of the project's config and its plan — the same accommodation
    the contract's test bullet asks for, so no test is skipped as a whole.
    """
    if NODE:
        return None
    shutil.copytree(project.REPO, dest)
    config = dest / ".factory" / "config.yaml"
    data = yaml.safe_load(config.read_text())
    data["unit_tests"] = [cmd for cmd in data["unit_tests"] if not cmd.startswith("node ")]
    config.write_text(yaml.safe_dump(data, sort_keys=False))
    plan = dest / "docs" / "plans" / "notes.md"
    text = plan.read_text()
    assert "node --test tests/notes.test.mjs" in text, text
    # a shell check of the task's own file, as the sandbox runs every command through bash -c
    plan.write_text(text.replace("node --test tests/notes.test.mjs", "test -f web/notes.js"))
    return dest


def _solution_files(*paths: str) -> dict[str, str]:
    return {path: (SOLUTION / path).read_text() for path in paths}


def _unescaping(notes_js: str) -> str:
    """A web/notes.js whose escapeHtml doesn't escape: the hidden node check's failure."""
    broken = re.sub(r"export function escapeHtml\(text\) \{.*?\n\}",
                   "export function escapeHtml(text) {\n  return String(text);\n}",
                   notes_js, count=1, flags=re.DOTALL)
    assert ".replaceAll('&', '&amp;')" not in broken and "return String(text);" in broken, broken
    return broken


BUILDERS: dict[str, dict[str, str]] = {
    "notes-t01": _solution_files(*T01_FILES),
    "notes-t02": _solution_files(*T02_FILES),
    "notes-t03": _solution_files(*T03_FILES),
}


def _plays(files: dict[str, str]) -> list:
    """A builder script: one write_file per file, then the finishing report."""
    assert files
    messages = [call("write_file", path=path, content=text) for path, text in files.items()]
    messages.append(AIMessage("Wrote the task's files.\nRESULT: DONE"))
    return messages


def _spend_script(home: Path, cost: float = 2.0, sleep: float = 300.0) -> str:
    """The child the budget test runs as its step: a run on the gate's board that already costs
    more than the cap, then a sleep like a slow step."""
    return f"""\
import sys, time
sys.path.insert(0, {str(FACTORY_ROOT)!r})
from pathlib import Path
from factory.db import open_db, now
db = open_db(Path({str(home)!r}))
db.conn.execute("INSERT OR IGNORE INTO tasks (id, plan, contract, status, updated_at) "
                "VALUES ('notes-t01', 'notes', 'contract', 'queued', ?)", (now(),))
db.conn.execute("INSERT INTO runs (task_id, role, attempt, started_at, cost_usd) "
                "VALUES ('notes-t01', 'build', 1, ?, {cost!r})", (now(),))
db.conn.commit()
time.sleep({sleep!r})
"""


class Child:
    """A finished child run, as the gate polls a step and a plan run polls its tasks."""

    def __init__(self, code: int):
        self.returncode, self.stderr = code, ""

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode


STEPS = ("sync", "run", "land", "promote", "stop")   # a stop child is what ends a step's tasks


def _step(args, kwargs) -> tuple[list[str], Path, dict]:
    """One step the gate launched: its CLI argv (any `python -m factory.cli` prefix stripped),
    the checkout it runs in, and the environment it runs with."""
    argv = [str(part) for part in (kwargs.get("argv") if kwargs.get("argv") is not None
                                   else args[0] if args else ())]
    cwd = kwargs.get("cwd", args[1] if len(args) > 1 else None)
    env = kwargs.get("env", args[2] if len(args) > 2 else None)
    if argv and "python" in Path(argv[0]).name:
        argv = argv[1:]
        if argv[:2] == ["-m", "factory.cli"]:
            argv = argv[2:]
    assert argv and argv[0] in STEPS, f"the gate launched something other than a factory step: {argv}"
    return argv, Path(cwd), dict(env)


def _gh_state(out: Path) -> dict | None:
    """The stand-in's state under --out, however the gate laid it out."""
    merged: dict = {}
    for path in sorted(out.rglob("*.json")):
        try:
            data = json.loads(path.read_text())
        except (ValueError, OSError):
            continue
        if not isinstance(data, dict) or not ("prs" in data or "calls" in data):
            continue
        if "prs" in data and "calls" in data:
            return data
        merged.update(data)
    return merged or None


def _merge_calls(state: dict) -> list[tuple[int, str]]:
    """Every merge the stand-in was asked for: (PR number, merge method)."""
    calls = []
    for argv in state.get("calls", []):
        argv = [str(part) for part in argv]
        if argv[:1] != ["api"] or "PUT" not in argv:
            continue
        merge = next((part for part in argv if re.search(r"pulls/\d+/merge$", part)), None)
        if merge is None:
            continue
        number = int(re.search(r"pulls/(\d+)/merge$", merge).group(1))
        method = next((part.split("=", 1)[1] for part in argv if part.startswith("merge_method=")), "")
        calls.append((number, method))
    return calls


def _summary(out: Path) -> dict:
    path = out / "summary.json"
    assert path.is_file(), f"{path} was not written"
    return json.loads(path.read_text())


def _rows(commands) -> list[tuple[str, str, str]]:
    """The summary's hidden-command rows as (cmd, outcome, output)."""
    rows = []
    for row in commands:
        assert isinstance(row, dict), row
        rows.append((row["cmd"], row["outcome"], row.get("output", "")))
    return rows


def _bin_with(root: Path, *names: str) -> str:
    """A PATH holding only the named commands: a host that lacks the others."""
    bin_dir = root / "shrunk-bin"
    bin_dir.mkdir()
    for name in names:
        found = shutil.which(name)
        assert found, name
        (bin_dir / name).symlink_to(found)
    return str(bin_dir)


class GateModel(ScriptedModel):
    """The scripted model playing every role, the lander included.

    Every role but the lander takes its script from the `plays` the fixture writes — the
    builder's per task, swapped in by the plan-run launcher before each task. The lander
    reviews a real diff with the real lander prompt, so its script is one MERGE verdict per
    land review, with each reviewed head recorded in `plays['_landed']`.
    """

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        system = next(m.content for m in messages if isinstance(m, SystemMessage))
        if "You are the LANDER" not in system:
            return super()._generate(messages, stop, run_manager, **kwargs)
        brief = "\n".join(m.content for m in messages if not isinstance(m, AIMessage))
        head = re.search(r"\b[0-9a-f]{40}\b", brief).group(0)
        self.plays.setdefault("_landed", []).append((head, "MERGE"))
        self.plays["_calls"].append(("LANDER", head))
        message = AIMessage("## Findings\n\n- [minor] The change matches its contract.\n\nVERDICT: MERGE")
        return ChatResult(generations=[ChatGeneration(message=message)])


# --------------------------------------------------------------------------------------- fixtures


@pytest.fixture
def invoking(tmp_path, home, monkeypatch) -> Path:
    """The project the gate is invoked from: a git repo whose config the materialized notes
    project takes its models, max_steps, flow and flows from."""
    root = _invoking_project(tmp_path / "invoking")
    monkeypatch.chdir(root)
    return root


@pytest.fixture
def project_repo(invoking, monkeypatch, tmp_path):
    """The notes project as this host can run it (see _nodeless_repo)."""
    repo = _nodeless_repo(tmp_path / "notes-repo")
    if repo is not None:
        monkeypatch.setattr(project, "REPO", repo)
    return repo


@pytest.fixture
def fake_provider(monkeypatch):
    """The fake provider's key, as preflight checks it."""
    monkeypatch.setitem(agents.PROVIDER_KEYS, "fake", "FAKE_API_KEY")
    monkeypatch.setenv("FAKE_API_KEY", "1")


@pytest.fixture
def scripted(invoking, fake_provider, monkeypatch):
    """Scripted models installed over agents.build_model: each builder writes its task's
    solution files, the reviewer approves, the lander merges, the releaser promotes."""
    plays = {
        "_calls": [], "_landed": [],
        "PLANNER": [], "TESTER": [], "SELECTOR": [], "VERIFIER": [],
        "BUILDER": _plays(BUILDERS["notes-t01"]),
        "REVIEWER": [AIMessage("LGTM.\nVERDICT: APPROVE")] * 24,
        "RELEASER": [AIMessage("## Release notes\n\n- The notes app works.\n\n## Findings\n\n"
                               "- [minor] None.\n\nVERDICT: PROMOTE")] * 8,
    }
    model = GateModel(plays=plays)
    monkeypatch.setattr(agents, "build_model", lambda spec: model)
    return SimpleNamespace(plays=plays, model=model,
                           builders={tid: _plays(BUILDERS[tid]) for tid in TASKS})


@pytest.fixture
def gate_in_process(scripted, monkeypatch):
    """The gate's launch seam running every step in this process, so the scripted models play
    every role; each step's argv, cwd and env are recorded. The plan run's task children run in
    this process too, with the builder script that task's own contract calls for."""
    from factory import cli

    gate = _gate()
    steps = []

    def launch(*args, **kwargs):
        argv, cwd, env = _step(args, kwargs)
        steps.append(SimpleNamespace(argv=argv, cwd=cwd, env=env))
        was_cwd, was_env = os.getcwd(), dict(os.environ)
        os.chdir(cwd)
        os.environ.clear()
        os.environ.update(env)
        try:
            code = cli.main(argv)
        finally:
            os.chdir(was_cwd)
            os.environ.clear()
            os.environ.update(was_env)
        return Child(code)

    monkeypatch.setattr(gate, "launch", launch)

    def launch_task(task_id, args):
        scripted.plays["BUILDER"] = scripted.builders[task_id]
        return Child(cli.main(["run", task_id, "--quiet", *args]))

    monkeypatch.setattr(scheduler, "default_launch", lambda root: launch_task)
    monkeypatch.setattr(gate, "HIDDEN_COMMANDS", _commands(HIDDEN_COMMANDS))
    return steps


@pytest.fixture
def fake_launch(invoking, fake_provider, monkeypatch):
    """The gate's launch seam as a recording fake: every step "succeeds" instantly — and the
    sync one loads the plan's tasks onto the board the way the real one does."""
    gate = _gate()
    steps = []

    def launch(*args, **kwargs):
        argv, cwd, env = _step(args, kwargs)
        steps.append(SimpleNamespace(argv=argv, cwd=cwd, env=env))
        if argv[0] == "sync":
            db = open_db(Path(env["FACTORY_HOME"]))
            for task in contracts.load_all(cwd).values():
                db.upsert_task(task)
            db.close()
        return Child(0)

    monkeypatch.setattr(gate, "launch", launch)
    monkeypatch.setattr(gate, "HIDDEN_COMMANDS", _commands(HIDDEN_COMMANDS))
    return steps


@pytest.fixture
def spending_launch(invoking, fake_provider, monkeypatch):
    """The gate's launch seam as a real child that puts a run on the board costing more than
    the cap and then sleeps: the step the gate must stop when the spend passes --max-cost."""
    gate = _gate()
    procs = []

    def launch(*args, **kwargs):
        argv, _cwd, env = _step(args, kwargs)
        if argv[0] == "stop":
            return Child(0)
        script = _spend_script(Path(env["FACTORY_HOME"]))
        procs.append(subprocess.Popen([sys.executable, "-c", script]))
        return procs[-1]

    monkeypatch.setattr(gate, "launch", launch)
    monkeypatch.setattr(gate, "HIDDEN_COMMANDS", _commands(HIDDEN_COMMANDS))
    return procs


# ----------------------------------------------------------------------------------------- tests


def test_preflight_names_what_is_missing_before_spending(invoking, home, monkeypatch, capsys,
                                                         tmp_path):
    """Preflight comes first: every missing item is named, the exit is 2 and nothing is
    written, no model is called, and --no-sandbox takes bwrap off the list."""
    monkeypatch.setitem(agents.PROVIDER_KEYS, "fake", "FAKE_API_KEY")
    monkeypatch.setattr(agents, "build_model",
                        lambda spec: (_ for _ in ()).throw(AssertionError("preflight called a model")))

    def run(patcher, out: Path, *extra: str) -> tuple[int, str]:
        patcher.delenv("FAKE_API_KEY", raising=False)
        code = main(["tag-gate", "--out", str(out), "--model", MODEL, *extra])
        captured = capsys.readouterr()
        return code, captured.out + captured.err

    out = tmp_path / "gate"
    code, text = run(monkeypatch, out)
    assert code == 2, text
    assert "FAKE_API_KEY" in text, text
    if not NODE:                      # the project's own commands use node, and this host lacks it
        assert "node" in text, text
    assert not out.exists(), "a failed preflight must write nothing"

    # every missing item is named: with git and python3 on PATH but no bwrap, the key and bwrap
    # are both named — and --no-sandbox leaves bwrap out
    shrunk = _bin_with(tmp_path, "git", "python3")
    with monkeypatch.context() as patcher:
        patcher.setenv("PATH", shrunk)
        out = tmp_path / "gate2"
        code, text = run(patcher, out)
        assert code == 2, text
        assert "FAKE_API_KEY" in text and "bwrap" in text, text
        assert not out.exists()
    with monkeypatch.context() as patcher:
        patcher.setenv("PATH", shrunk)
        out = tmp_path / "gate3"
        code, text = run(patcher, out, "--no-sandbox")
        assert code == 2, text
        assert "FAKE_API_KEY" in text and "bwrap" not in text, text
        assert not out.exists()


def test_dry_run_spends_nothing_and_lists_the_steps(invoking, project_repo, fake_provider, home,
                                                    monkeypatch, capsys, tmp_path):
    """--dry-run reports the preflight items without stopping, materializes the project with
    the invoking config's models, max_steps, flow and flows, prints the steps, each role's
    model and the budget, and spends nothing: no model, no board run, no gh call."""
    monkeypatch.setattr(agents, "build_model",
                        lambda spec: (_ for _ in ()).throw(AssertionError("a dry run called a model")))
    out = tmp_path / "dry"
    assert main(["tag-gate", "--dry-run", "--out", str(out), "--model", MODEL, *SANDBOX]) == 0
    text = capsys.readouterr()
    text = text.out + text.err
    for token in ("sync", "run", "land", "promote", "merge", "checks", MODEL, "10"):
        assert token in text, token

    notes = out / "notes"
    assert git(notes, "rev-parse", "--abbrev-ref", "HEAD") == "dev"
    data = yaml.safe_load((notes / ".factory" / "config.yaml").read_text())
    assert set(data["models"].values()) == {MODEL} and "build" in data["models"]
    assert data["flow"] == "default"
    assert data["flows"] == {"default": ["build", "review", "gates"]}
    assert data["max_steps"] == {"build": 8, "review": 8}
    tasks = contracts.load_all(notes)                       # the plan it materialized validates
    assert set(tasks) == set(TASKS) and contracts.validate_tasks(list(tasks.values())) == []

    board = out / "home" / "factory.db"                    # nothing was spent
    if board.is_file():
        db = open_db(out / "home", readonly=True)
        try:
            assert db.conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0
        finally:
            db.close()
    state = _gh_state(out)
    assert state is None or not state["calls"], state and state["calls"]

    monkeypatch.delenv("FAKE_API_KEY")                     # a missing item doesn't stop a dry run
    out = tmp_path / "dry2"
    assert main(["tag-gate", "--dry-run", "--out", str(out), "--model", MODEL, *SANDBOX]) == 0
    text = capsys.readouterr()
    assert "FAKE_API_KEY" in text.out + text.err
    assert (out / "notes" / ".factory" / "config.yaml").is_file()


def test_the_gate_stops_a_step_past_the_budget(invoking, project_repo, spending_launch, home,
                                               tmp_path):
    """A step whose board spend passes --max-cost is stopped — the child and any task it
    started — and the run fails as over_budget, with the spend and the cap in the summary."""
    out = tmp_path / "gate"
    assert main(["tag-gate", "--out", str(out), "--model", MODEL,
                 "--max-cost", "1", "--timeout", "1", *SANDBOX]) == 1

    procs = spending_launch
    assert len(procs) == 1                    # the first step is the one that spent past the cap
    assert procs[0].poll() is not None, "the gate left its over-budget step running"

    summary = _summary(out)
    assert summary["passed"] is False
    assert summary.get("failed_step") == "over_budget"
    assert float(summary["max_cost"]) == 1.0
    assert float(summary["spend"]) >= 1.0, "the board's spend, past the cap"
    assert Path(summary["board"]).is_file()


def test_steps_never_see_a_github_token(invoking, project_repo, fake_launch, home, monkeypatch,
                                        capsys, tmp_path):
    """Every step's child runs in the project's checkout, on the gate's own board and PATH
    (the stand-in first), with a fixed git identity and no GitHub token in sight; --model and
    --no-sandbox reach every step that takes them. With nothing ever landing, two land passes
    that change nothing end the run as stuck."""
    for key, value in (("GH_TOKEN", "secret-gh"), ("GITHUB_TOKEN", "secret-github"),
                       ("GH_HOST", "github.example"), ("GH_ENTERPRISE_TOKEN", "secret-enterprise")):
        monkeypatch.setenv(key, value)

    out = tmp_path / "gate"
    code = main(["tag-gate", "--out", str(out), "--model", MODEL, *SANDBOX])

    steps = fake_launch
    assert len(steps) >= 4, [step.argv for step in steps]    # sync, run, and the land passes
    assert [step.argv[0] for step in steps[:2]] == ["sync", "run"]
    for step in steps:
        assert step.cwd == out / "notes"
        assert step.env["FACTORY_HOME"] == str(out / "home")
        assert step.env["PATH"].split(os.pathsep)[0] == str(out / "bin")
        assert shutil.which("gh", path=step.env["PATH"]) == str(out / "bin" / "gh")
        for key in ("GH_TOKEN", "GITHUB_TOKEN", "GH_HOST", "GH_ENTERPRISE_TOKEN"):
            assert key not in step.env, (step.argv, key)
        assert all(step.env.get(key) for key in
                   ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"))
        if step.argv[0] in ("run", "land", "promote"):
            assert "--model" in step.argv and MODEL in step.argv, step.argv
            if not shutil.which("bwrap"):
                assert "--no-sandbox" in step.argv, step.argv

    assert code == 1
    summary = _summary(out)
    assert summary["passed"] is False and summary.get("failed_step") == "stuck"


def test_the_gate_passes_when_the_factory_lands_a_working_app(invoking, project_repo,
                                                              gate_in_process, scripted, home,
                                                              capsys, tmp_path):
    """The whole story: the factory's own commands land every task, the gate merges the
    promotion PR with a merge commit, every hidden check passes on main, and the summary
    reports the run as passed."""
    out = tmp_path / "gate"
    assert main(["tag-gate", "--out", str(out), "--model", MODEL, *SANDBOX]) == 0

    steps = gate_in_process
    names = [step.argv[0] for step in steps]
    assert names[0] == "sync" and names[1] == "run" and names[-1] == "promote", names
    assert set(names[2:-1]) == {"land"} and len(names[2:-1]) >= 1, names
    for step in steps:
        assert step.cwd == out / "notes"
        if step.argv[0] in ("run", "land", "promote"):
            assert "--model" in step.argv and MODEL in step.argv, step.argv
            if not shutil.which("bwrap"):
                assert "--no-sandbox" in step.argv, step.argv
    run_argv = steps[1].argv                                    # the run gets what's left of the budget
    assert "--max-cost" in run_argv, run_argv
    left = float(run_argv[run_argv.index("--max-cost") + 1])
    assert left == pytest.approx(10.0), run_argv               # nothing spent: the whole default cap

    assert [verdict for _, verdict in scripted.plays["_landed"]] == ["MERGE"] * len(
        scripted.plays["_landed"]) and len(scripted.plays["_landed"]) >= 3

    board = {row["id"]: dict(row) for row in open_db(out / "home").tasks()}
    assert set(board) == set(TASKS)
    for row in board.values():
        assert row["status"] == "merged" and row["pr_url"], row

    # the origin: dev carries the landings, main the merged promotion — a merge commit
    origin = out / "origin.git"
    parents = git(origin, "log", "-1", "--format=%P", "main").split()
    assert len(parents) == 2 and git(origin, "rev-parse", "dev") in parents, parents
    tree = set(git(origin, "ls-tree", "-r", "--name-only", "main").splitlines())
    for path in T01_FILES + T02_FILES + T03_FILES:
        assert path in tree, path

    # the stand-in's record: the lander merged the three task PRs (squash, the project's
    # method), and the only merge-commit call is the gate's on the promotion PR
    state = _gh_state(out)
    assert state is not None, "the stand-in's state is missing"
    prs = {pr["head"]: pr for pr in state["prs"].values()}
    assert sorted(pr for pr in prs if pr.startswith("factory/notes-")) == sorted(
        f"factory/{tid}" for tid in TASKS)
    for tid in TASKS:
        assert prs[f"factory/{tid}"]["state"] == "MERGED"
    promotion = prs["dev"]
    assert promotion["base"] == "main" and promotion["state"] == "MERGED"
    calls = _merge_calls(state)
    assert sorted(number for number, method in calls if method == "squash") == sorted(
        prs[f"factory/{tid}"]["number"] for tid in TASKS)
    assert [(number, method) for number, method in calls if method != "squash"] == [
        (promotion["number"], "merge")], calls

    summary = _summary(out)
    assert summary["passed"] is True and not summary.get("failed_step")
    assert float(summary["max_cost"]) == 10.0
    assert float(summary["spend"]) <= 10.0
    assert isinstance(summary["elapsed"], (int, float)) and summary["elapsed"] >= 0
    assert sorted(task["id"] for task in summary["tasks"]) == sorted(TASKS)
    for task in summary["tasks"]:
        assert task["status"] == "merged", task
        assert task["pr"] == prs[f"factory/{task['id']}"]["url"], task
        assert task["lander"] == "MERGE" and task["builds"] >= 1, task
        assert task["cost"] is None or task["cost"] >= 0, task
    rows = _rows(summary["commands"])
    assert [cmd for cmd, _, _ in rows] == list(_commands(HIDDEN_COMMANDS))
    for cmd, outcome, output in rows:
        assert outcome == "pass" and output.strip(), (cmd, outcome, output)
    assert summary["unsupported"] == []
    assert Path(summary["board"]).is_file() and Path(summary["logs"]).exists()

    markdown = (out / "summary.md").read_text()
    printed = capsys.readouterr()
    assert markdown in printed.out + printed.err


def test_the_gate_fails_when_a_hidden_check_fails(invoking, project_repo, gate_in_process,
                                                  scripted, home, capsys, tmp_path):
    """A builder whose own tests pass but whose code fails a check the agents never saw: land
    still merges it, the promotion still merges, and the run fails as checks, with the failing
    command and the end of its output in the summary."""
    if NODE:      # notes-t02's builder writes a renderNotes that doesn't escape
        broken, failing, marker = "notes-t02", HIDDEN_COMMANDS[1], "escapes HTML"
        files = dict(BUILDERS[broken])
        files["web/notes.js"] = _unescaping(files["web/notes.js"])
        files["tests/notes.test.mjs"] = WEAK_NOTES_TEST
    else:         # notes-t01's builder writes a store that lists its notes oldest first
        broken = "notes-t01"
        failing, marker = HIDDEN_COMMANDS[0], "test_empty_list_create_retrieve_and_newest_first_order"
        files = dict(BUILDERS[broken])
        assert "ORDER BY id DESC" in files["notes/store.py"]
        files["notes/store.py"] = files["notes/store.py"].replace("ORDER BY id DESC", "ORDER BY id")
        files["tests/test_api.py"] = WEAK_TEST_API
    scripted.builders[broken] = _plays(files)

    out = tmp_path / "gate"
    assert main(["tag-gate", "--out", str(out), "--model", MODEL, *SANDBOX]) == 1

    summary = _summary(out)
    assert summary["passed"] is False and summary.get("failed_step") == "checks"
    rows = _rows(summary["commands"])
    assert [cmd for cmd, outcome, _ in rows if outcome == "fail"] == [failing], rows
    failed_output = next(output for cmd, outcome, output in rows if outcome == "fail")
    assert marker in failed_output and failed_output.strip(), failed_output
    for cmd, outcome, output in rows:
        if cmd != failing:
            assert outcome == "pass" and output.strip(), (cmd, outcome, output)

    for task in summary["tasks"]:                     # land still merged everything
        assert task["status"] == "merged" and task["lander"] == "MERGE" and task["pr"], task
    assert [verdict for _, verdict in scripted.plays["_landed"]] == ["MERGE"] * len(
        scripted.plays["_landed"]) and len(scripted.plays["_landed"]) >= 3

    origin = out / "origin.git"                      # the promotion merged before the checks
    assert len(git(origin, "log", "-1", "--format=%P", "main").split()) == 2
    if NODE:
        served = git(origin, "show", "main:web/notes.js")
        assert "return String(text);" in served and ".replaceAll('&', '&amp;')" not in served
    else:
        served = git(origin, "show", "main:notes/store.py")
        assert "ORDER BY id DESC" not in served and "ORDER BY id" in served

    markdown = (out / "summary.md").read_text()
    assert failing in markdown and marker in markdown
    printed = capsys.readouterr()
    assert markdown in printed.out + printed.err
