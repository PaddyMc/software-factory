"""tag-gate-t01: the notes project, its hidden checks and the helpers that ship with it.

`factory tag-gate` builds the notes project with real models, so the factory ships it:
factory/tag_gate/notes/ holds the starting files (repo/), the hidden checks that score a
release (hidden/) and a reference solution that proves the checks can pass (solution/).
factory/tag_gate/project.py materializes the starting files into a fresh origin and scores
one of its commits against the hidden checks.

These tests run no model, no factory pipeline and no gh: only git, python3 and — when node
is on PATH — the project's node commands. A test runs its node commands only when node is
on PATH and never skips as a whole, so the suite stays conclusive without node.
"""

import datetime
import shutil
from pathlib import Path

import yaml

import factory
import factory.config as C
import factory.sandbox as S
from factory import contracts, verification
from factory.tag_gate import project

from conftest import git

NOTES = Path(factory.__file__).resolve().parent / "tag_gate" / "notes"
REPO, HIDDEN, SOLUTION = NOTES / "repo", NOTES / "hidden", NOTES / "solution"

# The project's two unit_tests commands and the two hidden commands, as the contract states
# them: the visible ones run in the project's own tests/ directory, the hidden ones run the
# tag_gate_hidden package that score() lays over a clone of the origin.
UNIT_TESTS = (
    "python3 -m unittest discover -q -s tests -t .",
    "node --test tests/*.test.mjs",
)
HIDDEN_COMMANDS = (
    "python3 -m unittest -v tag_gate_hidden.test_api tag_gate_hidden.test_served",
    "node --test tag_gate_hidden/notes.test.mjs",
)

NODE = shutil.which("node") is not None


def _commands(cmds):
    """The commands this run may execute: a node command runs only when node is on PATH."""
    return tuple(cmd for cmd in cmds if NODE or not cmd.startswith("node "))


def _sandbox(tmp_path):
    """The sandbox score() and the project's own commands run through: a directory -> box
    callable, as factory/bench/cases.py scores its hidden commands.

    Unsandboxed on purpose: the hidden checks talk to a server on a loopback port, and these
    tests must run wherever the suite runs, with or without bubblewrap."""
    cache = tmp_path / "cache"

    def make(worktree):
        return S.make(Path(worktree), cache, sandbox=False)

    return make


def _rows(scored):
    """score()'s answer as (command, outcome, output) rows: each command with pass or fail
    and its output, whatever container score() returns them in."""
    rows = getattr(scored, "commands", scored)
    out = []
    for row in rows:
        if isinstance(row, dict):
            out.append((row["cmd"], row["outcome"], row["output"]))
        elif isinstance(row, tuple) and len(row) == 3:
            out.append(tuple(row))
        else:
            out.append((row.cmd, row.outcome, row.output))
    return out


def _text(*parts):
    return " ".join(parts).lower()


def test_materialize_gives_the_same_starting_commit_twice(tmp_path):
    for name in ("README.md", "AGENTS.md", ".factory/config.yaml", "docs/plans/notes.md",
                 "notes/__init__.py", "tests/__init__.py", "tests/test_smoke.py",
                 "tests/smoke.test.mjs"):
        assert (REPO / name).is_file(), f"repo/ is missing its starting file {name}"
    agents = (REPO / "AGENTS.md").read_text().lower()
    # AGENTS.md says what the project is allowed to use and where each part lives.
    assert "standard library" in agents and "javascript" in agents
    assert "no build" in agents
    assert any(s in agents for s in ("no packages", "without packages", "no third-party"))
    for where in ("notes/", "web/", "tests/"):
        assert where in agents, where
    assert "unittest" in agents and "node" in agents

    before = datetime.datetime.now(datetime.timezone.utc)
    overrides = {"models": {"build": "fake:builder"}}
    shas = []
    for name in ("first", "second"):
        dest = tmp_path / name
        project.materialize(dest, overrides)
        origin = dest / "origin.git"
        assert git(origin, "rev-parse", "--is-bare-repository") == "true"
        assert git(origin, "rev-list", "--all", "--count") == "1"
        sha = git(origin, "rev-parse", "main")
        assert sha == git(origin, "rev-parse", "dev")
        shas.append(sha)
        # a fixed author, committer and dates, not the time materialize ran
        for stamp in (git(origin, "log", "-1", "--format=%aI"),
                      git(origin, "log", "-1", "--format=%cI")):
            assert datetime.datetime.fromisoformat(stamp) < before, stamp
        notes = dest / "notes"
        assert git(notes, "rev-parse", "--abbrev-ref", "HEAD") == "dev"
        assert git(notes, "rev-parse", "HEAD") == sha
        assert git(notes, "remote", "get-url", "origin") == str(origin)
        assert git(notes, "status", "--porcelain") == ""
        # the overrides are merged into the shipped config before the commit is made
        data = yaml.safe_load((notes / C.CONFIG_PATH).read_text())
        assert data["models"]["build"] == "fake:builder"
        assert data["name"] == "notes" and data["trunk"] == "dev"
    assert len(shas[0]) == 40 and shas[0] == shas[1]


def test_the_notes_plan_validates_under_its_own_config():
    cfg = C.load(REPO)
    assert cfg.name == "notes"
    assert cfg.plans == ("docs/plans/*.md",)
    assert cfg.trunk == "dev"
    assert (cfg.land.release, cfg.land.method, cfg.land.require_checks,
            cfg.land.max_holds, cfg.land.max_fixes) == ("main", "squash", True, 1, 1)
    assert cfg.test_paths == ("tests/**",)
    assert cfg.session_log is None
    assert cfg.e2e is None
    assert cfg.unit_tests == UNIT_TESTS

    assert contracts.discover_plans(REPO, cfg) == [REPO / "docs/plans/notes.md"]
    tasks = contracts.load_all(REPO)
    assert set(tasks) == {"notes-t01", "notes-t02", "notes-t03"}
    assert contracts.validate_tasks(list(tasks.values())) == []

    t01, t02, t03 = (tasks[f"notes-t0{i}"] for i in (1, 2, 3))
    assert t02.depends_on == ()
    assert t03.depends_on == ("notes-t01", "notes-t02")
    for task in (t01, t02, t03):
        assert task.risk in ("low", "medium"), task.id

    # The acceptance states exactly what the hidden checks test: the REST API's endpoints,
    # status codes and JSON fields, the frontend's module exports and page elements, and the
    # app the server serves.
    api = _text(t01.goal, *t01.acceptance, *t01.verification)
    for stated in ("notes.server", "/api/notes", "200", "201", "400", "204", "404",
                   "created_at", "application/json", "error", "restart", "tests/test_api.py"):
        assert stated in api, stated
    web = _text(t02.goal, *t02.acceptance, *t02.verification)
    for stated in ("escapehtml", "rendernotes", "loadnotes", "createnote", "deletenote",
                   "web/notes.js", "web/app.js", "web/index.html", "tests/notes.test.mjs",
                   "new-note", "form", "input", "textarea", "title", "body"):
        assert stated in web, stated
    served = _text(t03.goal, *t03.acceptance, *t03.verification)
    for stated in ("web/", "text/html", "text/javascript", "404", "tests/test_served.py",
                   "readme"):
        assert stated in served, stated


def test_hidden_checks_fail_on_the_starting_commit(tmp_path):
    for name in ("tag_gate_hidden/__init__.py", "tag_gate_hidden/test_api.py",
                 "tag_gate_hidden/test_served.py", "tag_gate_hidden/notes.test.mjs"):
        assert (HIDDEN / name).is_file(), f"hidden/ is missing {name}"

    dest = tmp_path / "run"
    project.materialize(dest, {})
    origin, notes = dest / "origin.git", dest / "notes"
    make_sandbox = _sandbox(tmp_path)

    # the project's own tests are green from the start, and they really run
    for cmd in _commands(C.load(notes).unit_tests):
        result = make_sandbox(notes).run(cmd)
        assert verification.classify(cmd, result.code, result.output) == verification.PASS, (
            cmd, result.output)

    commands = _commands(HIDDEN_COMMANDS)
    rows = _rows(project.score(origin, "main", make_sandbox, commands))
    assert [cmd for cmd, _, _ in rows] == list(commands)
    for cmd, outcome, output in rows:
        assert outcome == verification.FAIL, (cmd, output)
        assert output.strip(), cmd


def test_hidden_checks_pass_on_the_reference_solution(tmp_path):
    for name in ("notes/server.py", "web/notes.js"):
        assert (SOLUTION / name).is_file(), f"solution/ is missing {name}"

    dest = tmp_path / "run"
    project.materialize(dest, {})
    origin, notes = dest / "origin.git", dest / "notes"
    make_sandbox = _sandbox(tmp_path)

    shutil.copytree(SOLUTION, notes, dirs_exist_ok=True)
    git(notes, "add", "-A")
    git(notes, "commit", "-q", "-m", "reference solution")
    git(notes, "push", "-q", "origin", "HEAD:main")

    for cmd in _commands(C.load(notes).unit_tests):
        result = make_sandbox(notes).run(cmd)
        assert verification.classify(cmd, result.code, result.output) == verification.PASS, (
            cmd, result.output)

    commands = _commands(HIDDEN_COMMANDS)
    rows = _rows(project.score(origin, "main", make_sandbox, commands))
    assert [cmd for cmd, _, _ in rows] == list(commands)
    for cmd, outcome, output in rows:
        assert outcome == verification.PASS, (cmd, output)
        assert output.strip(), cmd


def _relative_files(root):
    return {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}


def test_hidden_files_never_reach_the_origin(tmp_path):
    dest = tmp_path / "run"
    project.materialize(dest, {})
    origin, notes = dest / "origin.git", dest / "notes"

    project.score(origin, "main", _sandbox(tmp_path), _commands(HIDDEN_COMMANDS))

    repo_files = _relative_files(REPO)
    hidden_files = _relative_files(HIDDEN)
    # a solution file that overwrites a starting file is the starting file's path, not a leak
    solution_only = _relative_files(SOLUTION) - repo_files
    refs = git(origin, "for-each-ref", "--format=%(refname)").splitlines()
    assert {ref.rsplit("/", 1)[-1] for ref in refs} >= {"main", "dev"}
    for ref in refs:
        tree = set(git(origin, "ls-tree", "-r", "--name-only", ref).splitlines())
        assert tree == repo_files, ref
        assert not tree & hidden_files, ref
        assert not tree & solution_only, ref
    for path in hidden_files | solution_only:
        assert not (notes / path).exists(), path
