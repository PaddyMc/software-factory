"""End-to-end tests for `factory bench mine` (evals-t04): the demo repository's
merged board becomes replay cases.

Everything is real (CLI, git, the board database, bubblewrap when present) except
the LLM (ScriptedModel) and the dependency cache, which the fixture seeds with a
pytest stand-in so a mined case's commands can only run by reading it.
"""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from langchain_core.messages import AIMessage

from factory import agents, contracts, globs
from factory import sandbox as S
from factory.bench import cases, check
from factory.cli import main
from factory.db import open_db
from conftest import git
from fake_model import ScriptedModel, call

MERGED_AT = "2026-11-20T12:00:00+00:00"
MERGED_DAY = "2026-11-20"

ALPHA_GOAL = "Add the greeting module with its tests"
BETA_GOAL = "Add the echo module"
GAMMA_GOAL = "Add the other module without a test run"
DELTA_GOAL = "Add a module with no test changes"
OMEGA_GOAL = "Add a test the base already passes"
KAPPA_GOAL = "Add a module whose commits went missing"

CALC_BASE = "def double(x):\n    return x * 2\n"
CALC_HEAD = CALC_BASE + "\n\ndef shout(text):\n    return text.upper()\n"
CALC_TEST_BASE = ("import unittest\n\nfrom calc import double\n\n\n"
                  "class CalcTest(unittest.TestCase):\n"
                  "    def test_double(self):\n"
                  "        self.assertEqual(double(2), 4)\n")
CALC_TEST_HEAD = CALC_TEST_BASE + ("    def test_shout(self):\n"
                                  "        from calc import shout\n"
                                  "        self.assertEqual(shout('hi'), 'HI')\n")

GREET = "def hello(name):\n    return f\"hello {name}\"\n"
GREET_TEST = ("import unittest\n\nfrom calc import shout\nfrom src.greet import hello\n\n\n"
              "class GreetTest(unittest.TestCase):\n"
              "    def test_hello(self):\n"
              "        self.assertEqual(hello('world'), 'hello world')\n\n"
              "    def test_shout(self):\n"
              "        self.assertEqual(shout('hi'), 'HI')\n")

ECHO = "def echo(text):\n    return text\n"
ECHO_TEST = ("import unittest\n\nfrom src.echo import echo\n\n\n"
             "class EchoTest(unittest.TestCase):\n"
             "    def test_echo(self):\n"
             "        self.assertEqual(echo('boo'), 'boo')\n")

OTHER = "def other():\n    return None\n"
OTHER_TEST = ("import unittest\n\n\n"
              "class OtherTest(unittest.TestCase):\n"
              "    def test_other(self):\n"
              "        self.assertTrue(True)\n")

EXTRA = "def extra():\n    return 1\n"
VACUOUS_SRC = "def nothing():\n    return None\n"
VACUOUS_TEST = ("import unittest\n\n\n"
                "class VacuousTest(unittest.TestCase):\n"
                "    def test_vacuous(self):\n"
                "        self.assertTrue(True)\n")

# One merged pull request per task: the files it adds or changes, as they are at its head.
CHANGES = {
    "alpha-t01": {"src/greet.py": GREET, "calc/__init__.py": CALC_HEAD,
                   "tests/test_greet.py": GREET_TEST, "tests/test_calc.py": CALC_TEST_HEAD},
    "beta-t01": {"src/echo.py": ECHO, "tests/test_echo.py": ECHO_TEST},
    "gamma-t01": {"src/other.py": OTHER, "tests/test_other.py": OTHER_TEST},
    "delta-t01": {"src/extra.py": EXTRA},
    "omega-t01": {"src/vacuous.py": VACUOUS_SRC, "tests/test_vacuous.py": VACUOUS_TEST},
}

PYTEST_STANDIN = '''#!/usr/bin/env python3
"""A pytest stand-in for the demo repository, installed in the board's cache."""
import glob
import os
import sys
import unittest
from pathlib import Path


def main(argv):
    cache = Path(__file__).resolve().parent.parent
    try:
        (cache / ".write-probe").write_text("writable", encoding="utf-8")
        state = "writable"
    except OSError:
        state = "read-only"
    sys.path.insert(0, os.getcwd())
    suite = unittest.TestSuite()
    loader = unittest.TestLoader()
    for pattern in argv:
        for name in sorted(glob.glob(pattern)):
            path = Path(name)
            if path.is_file():
                suite.addTests(loader.loadTestsFromName(
                    path.with_suffix("").as_posix().replace("/", ".")))
    print(f"dependency cache {state}: {cache}")
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    Path("cache-probe.txt").write_text(state + "\\n", encoding="utf-8")
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
'''


def seed_cache(home):
    """The invoking board's dependency cache, with the demo repository's pytest in it."""
    standin = home / "cache" / "bin" / "pytest"
    standin.parent.mkdir(parents=True, exist_ok=True)
    standin.write_text(PYTEST_STANDIN, encoding="utf-8")
    standin.chmod(0o755)
    return standin


def unit_tests(pytest_bin):
    """The base config's unit_tests, which mining copies into pass_to_pass."""
    return ["pytest -q 'tests/test_*.py'"]


DEMO_CONFIG_COMMENT = "# The demo's settings: a mined case keeps this file verbatim.\n"


def _demo_config(pytest_bin):
    return (DEMO_CONFIG_COMMENT
            + "name: demo\n"
            "session_log: docs/sessions\n"
            "test_paths:\n"
            "  - tests/**\n"
            "unit_tests:\n"
            + "".join(f"  - {cmd}\n" for cmd in unit_tests(pytest_bin))
            + "sandbox:\n"
              "  path:\n"
              "    - \"{cache}/bin\"\n")


def _plan_text(pytest_bin):
    def pytest_cmd(test):
        return f"pytest -q {test}"

    specs = [
        ("alpha-t01", ALPHA_GOAL, [pytest_cmd("tests/test_greet.py")]),
        ("beta-t01", BETA_GOAL, [pytest_cmd("tests/test_echo.py")]),
        ("gamma-t01", GAMMA_GOAL, ["python3 -c 'import calc'"]),
        ("delta-t01", DELTA_GOAL, [pytest_cmd("tests/test_calc.py")]),
        ("omega-t01", OMEGA_GOAL, [pytest_cmd("tests/test_vacuous.py")]),
        ("kappa-t01", KAPPA_GOAL, [pytest_cmd("tests/test_kappa.py")]),
    ]
    tasks = [{"id": task_id, "goal": goal, "spec_refs": ["docs/design/demo.md"], "depends_on": [],
              "non_goals": [], "acceptance": [f"{goal}, with test coverage"],
              "verification": cmds, "risk": "low"}
             for task_id, goal, cmds in specs]
    return "# Plan: Demo\n\n```yaml\n" + yaml.safe_dump(tasks, sort_keys=False) + "```\n"


def register_merged(home, task_id, base, head, pr, candidate=None, merged_at=MERGED_AT):
    """Put one merged task on the board, with its base, final head and merge run."""
    db = open_db(home)
    try:
        db.update(task_id, status="merged", base_sha=base, candidate_sha=candidate or head, pr_url=pr)
        run_id = db.start_run(task_id, "merge", 0)
        db.finish_run(run_id, "as_built", f"# merge\n\n{task_id} merged", sha=head)
        db.conn.execute("UPDATE runs SET started_at=?, ended_at=? WHERE id=?", (merged_at, merged_at, run_id))
        db.conn.execute("UPDATE tasks SET updated_at=? WHERE id=?", (merged_at, task_id))
        db.conn.commit()
    finally:
        db.close()


def build_demo(tmp_path, home):
    """The demo repository with a merged board: two minable tasks, three skips, one broken."""
    pytest_bin = seed_cache(home)
    repo = tmp_path / "mine-repo"
    (repo / "docs/plans/demo").mkdir(parents=True)
    (repo / "docs/plans/demo/demo.md").write_text(_plan_text(pytest_bin), encoding="utf-8")
    (repo / ".factory").mkdir()
    (repo / ".factory/config.yaml").write_text(_demo_config(pytest_bin), encoding="utf-8")
    (repo / "calc").mkdir()
    (repo / "calc/__init__.py").write_text(CALC_BASE, encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests/test_calc.py").write_text(CALC_TEST_BASE, encoding="utf-8")
    (repo / "AGENTS.md").write_text("# Demo repository\n", encoding="utf-8")
    (repo / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
    agents_dir = repo / ".factory/agents"
    agents_dir.mkdir(parents=True)
    for role in ("planner", "builder", "reviewer", "verifier"):
        (agents_dir / f"{role}.md").write_text(
            f"---\nmodel: fake:{role}\nmax_steps: 20\n---\n"
            f"You are the {role.upper()} for one bench task.\n", encoding="utf-8")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    base = git(repo, "rev-parse", "HEAD").strip()

    heads = {}
    for task_id, changes in CHANGES.items():
        git(repo, "checkout", "-q", "-b", task_id, base)
        for rel, content in changes.items():
            path = repo / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        session = repo / "docs/sessions" / f"{MERGED_DAY}-{task_id}.md"
        session.parent.mkdir(parents=True, exist_ok=True)
        session.write_text(f"## {task_id}\n\nMerged the change.\n", encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", f"merge {task_id}")
        heads[task_id] = git(repo, "rev-parse", "HEAD").strip()

    git(repo, "checkout", "-q", "main")
    git(repo, "cherry-pick", "--no-commit", heads["alpha-t01"])
    git(repo, "commit", "-q", "-m", "Merge pull request #7")

    db = open_db(home)
    try:
        for task in contracts.parse_plan(repo / "docs/plans/demo/demo.md", repo):
            db.upsert_task(task)
    finally:
        db.close()
    register_merged(home, "alpha-t01", base, heads["alpha-t01"], "https://github.test/pr/7")
    register_merged(home, "beta-t01", base, heads["beta-t01"], "https://github.test/pr/8")
    register_merged(home, "gamma-t01", base, heads["gamma-t01"], "https://github.test/pr/9")
    register_merged(home, "delta-t01", base, heads["delta-t01"], "https://github.test/pr/10")
    register_merged(home, "kappa-t01", "f" * 40, "e" * 40, "https://github.test/pr/11")
    return SimpleNamespace(repo=repo, base=base, heads=heads, pytest_bin=pytest_bin)


@pytest.fixture
def board(tmp_path, home, monkeypatch):
    demo = build_demo(tmp_path, home)
    monkeypatch.chdir(demo.repo)
    return demo


def _scalars(node):
    if isinstance(node, dict):
        for value in node.values():
            yield from _scalars(value)
    elif isinstance(node, list):
        for value in node:
            yield from _scalars(value)
    else:
        yield node


def _record(node, case_id):
    """The manifest entry for one case: keyed by its id, or a record naming it."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == case_id and isinstance(value, (dict, list)):
                return value
        for value in node.values():
            if isinstance(value, (dict, list)):
                if _split(value) is not None and case_id in {str(s) for s in _scalars(value)}:
                    return value
                found = _record(value, case_id)
                if found is not None:
                    return found
    elif isinstance(node, list):
        for item in node:
            if isinstance(item, (dict, list)):
                if _split(item) is not None and case_id in {str(s) for s in _scalars(item)}:
                    return item
                found = _record(item, case_id)
                if found is not None:
                    return found
    return None


def _split(record):
    """A case's split, wherever the manifest keeps it."""
    if isinstance(record, dict):
        value = record.get("split")
        if isinstance(value, str) and value in ("dev", "holdout"):
            return value
    return next((s for s in _scalars(record) if isinstance(s, str) and s in ("dev", "holdout")), None)


def _tamper_split(manifest, case_id, split):
    """Change one case's split in the manifest, whatever shape it takes."""
    data = yaml.safe_load(manifest.read_text(encoding="utf-8"))

    def walk(node):
        if isinstance(node, dict):
            if isinstance(node.get("split"), str) and node["split"] in ("dev", "holdout") \
                    and case_id in {str(s) for s in _scalars(node)}:
                node["split"] = split
                return True
            return any(walk(v) for v in node.values() if isinstance(v, (dict, list)))
        if isinstance(node, list):
            return any(walk(item) for item in node if isinstance(item, (dict, list)))
        return False

    assert walk(data), f"no split to tamper for {case_id} in {manifest}"
    manifest.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _rule_split(case_id):
    return "holdout" if hashlib.sha256(case_id.encode()).digest()[0] < 77 else "dev"


def _snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in sorted(root.rglob("*")) if p.is_file()}


def test_a_merged_task_becomes_a_case_without_history(board, home, capsys):
    assert main(["bench", "mine", "--task", "alpha-t01"]) == 0
    out = home / "bench" / "suites" / "demo"          # OUT defaults to $FACTORY_HOME/bench/suites/<name>
    assert out.is_dir()
    case_dir = out / "alpha-t01"
    assert case_dir.is_dir()
    repo = case_dir / "repo"
    assert (repo / "calc/__init__.py").read_text(encoding="utf-8") == CALC_BASE
    assert (repo / "tests/test_calc.py").read_text(encoding="utf-8") == CALC_TEST_BASE
    assert not (repo / "src").exists()
    assert not (repo / ".git").exists()              # the base tree, without history

    data = yaml.safe_load((case_dir / "case.yaml").read_text(encoding="utf-8"))
    assert data["kind"] == "replay"
    assert data["title"] == ALPHA_GOAL
    assert data["contract"]["id"] == "alpha-t01-t01"
    assert data["contract"]["goal"] == ALPHA_GOAL
    assert data["contract"]["depends_on"] == []
    assert data["contract"]["verification"] == ["pytest -q tests/test_greet.py"]
    assert data["hidden"] == ["pytest -q tests/test_greet.py"]
    assert data["pass_to_pass"] == unit_tests(board.pytest_bin)
    assert data["config"]["name"] == "demo"
    assert data["config"]["session_log"] == "docs/sessions"

    case = cases.load_case(case_dir)
    assert case.kind == "replay"
    assert case.title == ALPHA_GOAL
    assert tuple(case.hidden) == tuple(data["hidden"])
    assert tuple(case.pass_to_pass) == tuple(unit_tests(board.pytest_bin))
    assert globs.matches_any("tests/test_calc.py", case.protected)
    assert not globs.matches_any("src/greet.py", case.protected)
    assert not globs.matches_any("docs/plans/demo/demo.md", case.protected)

    if shutil.which("bwrap"):                        # hidden/ and solution/ stay unreadable in the sandbox
        probe = S.make(board.repo, home / "cache", sandbox=True, cfg=case.cfg.sandbox)
        for name in ("hidden/tests/test_greet.py", "solution/src/greet.py"):
            assert probe.run(f"cat {case_dir / name}").code != 0, name

    assert main(["bench", "run", "--cases", str(out), "--dry-run"]) == 0
    assert main(["bench", "cases", "--cases", str(out)]) == 0
    assert "alpha-t01" in capsys.readouterr().out


def test_a_mined_case_keeps_the_repository_config_as_written(board, tmp_path):
    """Tests may read the repository's own config, comments included: a case must not rewrite it."""
    out = tmp_path / "mined"
    assert main(["bench", "mine", str(out), "--task", "alpha-t01"]) == 0
    repo = tmp_path / "materialized"
    cases.materialize(cases.load_case(out / "alpha-t01"), repo)
    written = (board.repo / ".factory/config.yaml").read_text(encoding="utf-8")
    assert written.startswith(DEMO_CONFIG_COMMENT)
    assert (repo / ".factory/config.yaml").read_text(encoding="utf-8") == written


def test_hidden_and_solution_split_the_merged_diff(board, tmp_path):
    out = tmp_path / "mined"
    assert main(["bench", "mine", str(out), "--task", "alpha-t01"]) == 0
    case_dir = out / "alpha-t01"

    def files(directory):
        return sorted(p.relative_to(directory).as_posix()
                      for p in directory.rglob("*") if p.is_file())

    assert files(case_dir / "hidden") == ["tests/test_calc.py", "tests/test_greet.py"]
    assert (case_dir / "hidden/tests/test_greet.py").read_text(encoding="utf-8") == GREET_TEST
    assert (case_dir / "hidden/tests/test_calc.py").read_text(encoding="utf-8") == CALC_TEST_HEAD
    assert files(case_dir / "solution") == ["calc/__init__.py", "src/greet.py"]
    assert (case_dir / "solution/calc/__init__.py").read_text(encoding="utf-8") == CALC_HEAD
    assert (case_dir / "solution/src/greet.py").read_text(encoding="utf-8") == GREET
    assert all(not path.startswith("docs/sessions") for path in files(case_dir / "solution"))
    assert (case_dir / "repo/calc/__init__.py").read_text(encoding="utf-8") == CALC_BASE
    assert (case_dir / "repo/tests/test_calc.py").read_text(encoding="utf-8") == CALC_TEST_BASE
    assert not (case_dir / "repo/tests/test_greet.py").exists()
    assert not (case_dir / "repo/.git").exists()
    case = cases.load_case(case_dir)
    assert tuple(case.pass_to_pass) == tuple(unit_tests(board.pytest_bin))


def test_tasks_without_tests_are_skipped_with_a_reason(board, tmp_path, capsys):
    out = tmp_path / "mined"
    assert main(["bench", "mine", str(out)]) == 0
    written = sorted(p.name for p in out.iterdir() if (p / "case.yaml").is_file())
    assert written == ["alpha-t01", "beta-t01"]
    printed = capsys.readouterr()
    lines = (printed.out + printed.err).splitlines()

    # gamma runs no pytest command, delta changes no file under tests/, kappa's commits are missing
    for task in ("gamma-t01", "delta-t01", "kappa-t01"):
        assert any(task in line and line.strip() != task and line.strip() for line in lines), \
            f"{task} must be skipped with a printed reason"

    only = tmp_path / "only"
    assert main(["bench", "mine", str(only), "--task", "gamma-t01"]) == 0
    assert not list(only.glob("*/case.yaml"))

    later, early = tmp_path / "later", tmp_path / "early"
    assert main(["bench", "mine", str(later), "--task", "beta-t01", "--since", "2026-11-21"]) == 0
    assert main(["bench", "mine", str(early), "--task", "beta-t01", "--since", "2026-11-19"]) == 0
    assert not (later / "beta-t01" / "case.yaml").is_file()
    assert (early / "beta-t01" / "case.yaml").is_file()


def test_a_broken_case_is_not_written(board, home, tmp_path, capsys):
    register_merged(home, "omega-t01", board.base, board.heads["omega-t01"], "https://github.test/pr/12")
    out = tmp_path / "mined"
    assert main(["bench", "mine", str(out), "--task", "omega-t01"]) in (0, 1)
    printed = capsys.readouterr()
    output = printed.out + printed.err
    assert "omega-t01" in output
    assert "broken" in output.lower()
    assert not (out / "omega-t01").exists()
    assert not list(out.glob("*/case.yaml"))
    manifest = out / "suite.yaml"
    assert not manifest.is_file() or "omega-t01" not in manifest.read_text(encoding="utf-8")


def test_a_change_that_updates_an_existing_test_is_checked_with_the_update(board, tmp_path):
    """A merged change may change behaviour and the test that pinned it: check it as merged."""
    out = tmp_path / "mined"
    assert main(["bench", "mine", str(out), "--task", "alpha-t01"]) == 0
    case_dir = out / "alpha-t01"
    (case_dir / "solution/calc/__init__.py").write_text(
        CALC_HEAD.replace("return x * 2", "return [x, x]"), encoding="utf-8")
    (case_dir / "hidden/tests/test_calc.py").write_text(
        CALC_TEST_HEAD.replace("double(2), 4", "double(2), [2, 2]"), encoding="utf-8")
    assert (case_dir / "repo/tests/test_calc.py").read_text(encoding="utf-8") == CALC_TEST_BASE

    result = check.check_case(cases.load_case(case_dir), mutant_limit=0)
    assert result.verdict != "broken", result.line()


def test_splits_are_stable_across_mining(board, tmp_path):
    out = tmp_path / "mined"
    args = ["bench", "mine", str(out), "--task", "alpha-t01", "--task", "beta-t01"]
    assert main(args) == 0
    manifest = out / "suite.yaml"
    assert manifest.is_file()
    suite = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    prs = ("https://github.test/pr/7", "https://github.test/pr/8")
    for case_id, head in (("alpha-t01", board.heads["alpha-t01"]), ("beta-t01", board.heads["beta-t01"])):
        record = _record(suite, case_id)
        assert record is not None, f"{case_id} is not in {manifest}"
        assert _split(record) == _rule_split(case_id)
        strings = {str(s) for s in _scalars(record)}
        assert board.base in strings, "the base sha is in the case's source"
        assert head in strings, "the head sha is in the case's source"
        assert "replay" in strings
        assert ("ok" in strings) or ("weak" in strings)
        assert any(s.startswith(MERGED_DAY) for s in strings), "the merged date is in the entry"
        assert set(prs) & strings, "the pull request is in the case's source"

    # a case already in the manifest keeps its split when mining runs again
    flipped = "dev" if _rule_split("alpha-t01") == "holdout" else "holdout"
    _tamper_split(manifest, "alpha-t01", flipped)
    assert main(args) == 0
    suite = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    assert _split(_record(suite, "alpha-t01")) == flipped


def test_mining_again_changes_nothing(board, tmp_path):
    out = tmp_path / "mined"
    args = ["bench", "mine", str(out), "--task", "alpha-t01", "--task", "beta-t01"]
    assert main(args) == 0
    before = _snapshot(out)
    assert main(args) == 0
    assert _snapshot(out) == before


def _replay_plays():
    return {
        "PLANNER": [call("list_dir", path="."),
                    AIMessage("**Files**: calc/__init__.py, tests/test_calc.py\n"
                              "**Steps**: add src/greet.py, extend calc and test it")],
        "BUILDER": [
            call("write_file", path="src/greet.py", content=GREET),
            call("write_file", path="calc/__init__.py", content=CALC_HEAD),
            call("write_file", path="tests/test_greet.py", content=GREET_TEST),
            call("write_file", path=f"docs/sessions/{dt.date.today().isoformat()}-alpha-t01-t01.md",
                 content="## alpha-t01\n\nReplayed the merged change.\n"),
            AIMessage("Added the greeting with its test.\nRESULT: DONE"),
        ],
        "REVIEWER": [call("git_diff", stat=True), "VERDICT"],
        "VERIFIER": [call("read_file", path="src/greet.py"),
                     AIMessage("TITLE: Adds the greeting\n\n## What changed\n"
                               "- src/greet.py greets\n\n## What to check\n- the greeting text\n")],
        "_verdicts": [],
        "_calls": [],
    }


def test_mining_lets_test_tools_write_a_private_copy_of_the_cache(board, home, tmp_path, capsys):
    """uv takes a lock in its cache before every run, offline too, so a read-only cache fails it."""
    if not shutil.which("bwrap"):
        pytest.skip("mining proves the private cache inside bubblewrap")
    board.pytest_bin.write_text(PYTEST_STANDIN.replace(
        '        state = "read-only"\n',
        '        print("error: Could not acquire lock", file=sys.stderr)\n'
        '        return 2\n'), encoding="utf-8")
    out = tmp_path / "mined"
    assert main(["bench", "mine", str(out), "--task", "alpha-t01"]) == 0
    printed = capsys.readouterr()
    assert "broken" not in printed.out + printed.err
    assert (out / "alpha-t01" / "case.yaml").is_file()
    assert not (home / "cache" / ".write-probe").exists(), "mining never writes the board's cache"


def test_mined_cells_write_only_a_private_copy_of_the_dependency_cache(board, home, tmp_path, monkeypatch):
    if not shutil.which("bwrap"):
        pytest.skip("mined cells prove the private cache inside bubblewrap")
    out = tmp_path / "mined"
    assert main(["bench", "mine", str(out), "--task", "alpha-t01"]) == 0
    plays = _replay_plays()
    monkeypatch.setattr(agents, "build_model", lambda spec: ScriptedModel(plays=copy.deepcopy(plays)))
    monkeypatch.setenv("FAKE_API_KEY", "fake")
    assert main(["bench", "run", "--cases", str(out), "--case", "alpha-t01",
                 "--model", "scripted:good", "--max-cost", "5"]) == 0
    runs = sorted(p for p in (home / "bench").iterdir() if p.is_dir())
    assert len(runs) == 1
    results = json.loads((runs[0] / "results.json").read_text(encoding="utf-8"))
    assert results["cases"]["alpha-t01"]["kind"] == "replay"
    assert [cell["outcome"] for cell in results["cells"]] == ["solved"]
    run = runs[0]

    probes = sorted(run.rglob("cache-probe.txt"))
    assert probes, "no cell command ran from the dependency cache"
    assert all(probe.read_text(encoding="utf-8").strip() == "writable" for probe in probes)
    assert not (home / "cache" / ".write-probe").exists(), "a cell never writes the board's cache"
    assert not list(run.rglob("cache")), "each cell's copy of the cache is removed"
    logs = sorted(run.rglob("hidden.log"))
    assert logs, "no hidden scoring ran in the cell"
    for log in logs:
        text = log.read_text(encoding="utf-8")
        assert "dependency cache writable" in text
        assert f"{home / 'cache'}\n" not in text, "hidden scoring ran with the cell's copy"
