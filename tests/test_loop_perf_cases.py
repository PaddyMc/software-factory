"""Offline qualification of the three pinned agent-loop bench cases (agent-loop-perf-t01).

This module is the contract for the implementation of ``agent-loop-perf-t01``. It pins the
interface the exporter must expose and the behaviour the three Reference cases must show.

``benchmarks/agent-loop/cases/`` — a complete native case suite, loadable with
``factory.bench.cases.load_cases`` and consumable by ``factory bench --cases DIR``,
holding exactly three cases — ``loop-prbody``, ``loop-pytest``, ``loop-spec`` — each with:

* ``case.yaml``      the ordinary native case format; the contract id is ``<case id>-t01``
                     (that is the documented native case contract ID for the historical task);
* ``manifest.yaml``  a stable manifest whose keys are ``base`` and ``reference`` (full
                     40-hex SHAs of the pinned first parent and the pinned merge),
                     ``extraction`` (a non-empty list of repository path rules) and
                     ``heldout`` — the identity of the held-out check: SHA-256 over the
                     case's ``hidden/`` files in sorted relative-path order, hashing each
                     relative path, a NUL, the file's bytes and another NUL;
* ``hidden/``        the held-out grader files;
* ``wrong/``         one plausible wrong answer for the case, as an overlay on the base;
* ``repo/`` and ``solution/``  the exported starting tree and the reference overlay.

``benchmarks/agent-loop/export.py`` — an importable export helper, defining:

``export(source_repo, suite_dir, dest)``
    Export every case directory under ``suite_dir`` (a child directory holding a
    ``case.yaml``) into ``dest/<case id>/``: copy ``case.yaml``, ``manifest.yaml``,
    ``hidden/`` and ``wrong/`` unchanged (preserving symlinks), generate ``repo/``
    from the git tree at ``manifest['base']`` keeping only paths an ``extraction`` rule
    matches (a rule is a
    repository path; ``p`` matches rule ``r`` when ``p == r`` or ``p`` starts with
    ``r.rstrip('/') + '/'``), and generate ``solution/`` from the files the
    base..reference diff changes, restricted the same way. The export is deterministic —
    two exports of one suite from one source are byte-identical — and never writes into
    the suite it reads.
``ExportError``
    Raised when a recorded git object is missing; the message names the missing SHA.

Locked offline dependencies and the agent sandbox: ``factory.bench.run.preflight`` must
refuse a case whose configured dependency source does not exist, naming the missing path.
"""

from __future__ import annotations

import hashlib
import importlib.util
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from conftest import git
from factory import config as C, sandbox, verification
from factory.bench import cases
import factory.bench.run as bench_run
from factory.cli import main

ROOT = Path(__file__).resolve().parents[1]
BENCH_CASES = Path(__file__).resolve().parent / "bench_cases"
AGENT_LOOP = ROOT / "benchmarks" / "agent-loop"
CASES_DIR = AGENT_LOOP / "cases"
EXPORTER_PATH = AGENT_LOOP / "export.py"
EXPECTED_CASES = ("loop-prbody", "loop-pytest", "loop-spec")

# The three pinned Reference tasks from docs/plans/agent-loop-perf.md#reference-tasks:
# case id -> historical anchor(s), the pinned first parent and the pinned merge.
PINNED = {
    "loop-prbody": {"anchors": ["pr-descriptions-t01", "33e7a89"],
                    "base": "15df83c", "reference": "33e7a89"},
    "loop-pytest": {"anchors": ["d010ab8"],
                    "base": "d2e5876", "reference": "d010ab8"},
    "loop-spec": {"anchors": ["factory-spec-t05", "23ec03a"],
                  "base": "57e5ad2", "reference": "23ec03a"},
}

SHA_RE_STR = r"[0-9a-f]{40}"
_MODULE = None
_IMPORT_ERRORS = ("ModuleNotFoundError", "ImportError", "No module named")


# --------------------------------------------------------------------------- helpers

def _load_exporter():
    """The export helper, loaded by path from beside the cases it exports."""
    global _MODULE
    if _MODULE is None:
        if not EXPORTER_PATH.is_file():
            pytest.fail(f"agent-loop-perf-t01: no export helper at {EXPORTER_PATH}")
        spec = importlib.util.spec_from_file_location("agent_loop_export", EXPORTER_PATH)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        if not callable(getattr(module, "export", None)):
            pytest.fail(f"{EXPORTER_PATH}: must define a callable export()")
        if not (isinstance(getattr(module, "ExportError", None), type)
                and issubclass(module.ExportError, Exception)):
            pytest.fail(f"{EXPORTER_PATH}: must define the exception class ExportError")
        _MODULE = module
    return _MODULE


def _pinned_cases() -> list[cases.Case]:
    if not CASES_DIR.is_dir():
        pytest.fail(f"agent-loop-perf-t01: missing case suite directory {CASES_DIR}")
    try:
        suite = cases.load_cases(CASES_DIR)
    except cases.CaseError as e:
        pytest.fail(f"agent-loop-perf-t01: the shipped agent-loop suite does not load: {e}")
    assert [case.id for case in suite] == list(EXPECTED_CASES)
    return suite


def _manifest(case_dir: Path) -> dict:
    try:
        data = yaml.safe_load((Path(case_dir) / "manifest.yaml").read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as e:
        pytest.fail(f"{case_dir.name}: cannot read manifest.yaml: {e}")
    assert isinstance(data, dict), f"{case_dir.name}: manifest.yaml must be a mapping"
    return data


def _heldout_digest(case_dir: Path) -> str:
    """The held-out check identity: sha256 over the case's hidden/ files (see docstring)."""
    digest = hashlib.sha256()
    hidden = Path(case_dir) / "hidden"
    for path in sorted(hidden.rglob("*")):
        if not path.is_file():
            continue
        digest.update(path.relative_to(hidden).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def _sandbox_factory(case, base_dir: Path):
    def make(worktree):
        if shutil.which("bwrap"):
            return sandbox.make(Path(worktree), Path(base_dir) / "cache", cfg=case.cfg.sandbox)
        return sandbox.Unsandboxed(Path(worktree))
    return make


def _passes(commands, make_sandbox, repo: Path, label: str) -> None:
    for cmd in commands:
        result = make_sandbox(repo).run(cmd)
        outcome = verification.classify(cmd, result.code, result.output)
        assert outcome == verification.PASS, f"{label}: {cmd} was {outcome}\n{result.output}"


def _assert_rejected_behaviorally(score: cases.HiddenScore, what: str) -> None:
    """A qualifying rejection is a behavioral failure, never a broken run."""
    assert not score.passed, f"the {what} must not pass the case's held-out check"
    outcomes = [result.outcome for result in score.commands]
    assert verification.INCONCLUSIVE not in outcomes, \
        f"the {what} may not fail through a collection error, a broken import or zero tests"
    failures = [result for result in score.commands if result.outcome == verification.FAIL]
    assert failures, f"the {what} must be rejected by a behavioral failure of the check"
    for result in failures:
        assert result.output.strip(), f"the {what}: a failing hidden command must explain itself"
        assert not any(marker in result.output for marker in _IMPORT_ERRORS), \
            f"the {what}: a broken import from a missing dependency cannot qualify the case"
        assert verification.tests_run(result.output) != 0, \
            f"the {what}: zero tests ran; the check must fail on assertions, not on nothing"


def _tree(directory: Path) -> dict:
    """A byte-level snapshot: path -> ('file', bytes, executable) or ('link', target)."""
    directory = Path(directory)
    snapshot = {}
    for path in sorted(directory.rglob("*")):
        relative = path.relative_to(directory).as_posix()
        if "__pycache__" in relative or relative.endswith(".pyc"):
            continue
        if path.is_symlink():
            snapshot[relative] = ("link", os.readlink(path))
        elif path.is_file():
            snapshot[relative] = ("file", path.read_bytes(), bool(path.stat().st_mode & 0o111))
    return snapshot


def _inside(path: Path, directory: Path) -> bool:
    try:
        path.resolve().relative_to(directory.resolve())
        return True
    except ValueError:
        return False


def _pinned_objects_present() -> bool:
    for entry in PINNED.values():
        for sha in (entry["base"], entry["reference"]):
            if subprocess.run(["git", "cat-file", "-e", f"{sha}^{{commit}}"],
                               cwd=ROOT, capture_output=True).returncode != 0:
                return False
    return True


def _overlay(repo: Path, source: Path, message: str) -> str:
    shutil.copytree(source, repo, dirs_exist_ok=True)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


# ------------------------------------------------------------- the small local fixture

BASE_MAIN = "def double(x):\n    return x * 3\n"
REF_MAIN = "def double(x):\n    return x * 2\n"
EXTRA = "MARKER\n"
WRONG_MAIN = "def double(x):\n    return x * 2 + 1\n"
TINY_TEST = ("import unittest\n\nfrom calc import double\n\n\nclass CalcTests(unittest.TestCase):\n"
             "    def test_double(self):\n        self.assertEqual(double(2), 4)\n")
EXTRACTION_RULES = ["calc/", "tests/", "tools/", "pyproject.toml"]


def _git_bytes(cwd: Path, *args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True,
                           check=True).stdout


def _rule_matches(path: str, rules) -> bool:
    return any(path == rule or path.startswith(rule.rstrip("/") + "/") for rule in rules)


def _extract(repo: Path, sha: str, rules, changed=None) -> dict:
    """The path -> bytes map the exporter must produce for `rules` at `sha`."""
    out = {}
    for line in _git_bytes(repo, "ls-tree", "-r", sha).decode("utf-8").splitlines():
        if "\t" not in line:
            continue
        kind = line.split("\t")[0].split()[1]
        path = line.split("\t", 1)[1]
        if kind != "blob" or not _rule_matches(path, rules):
            continue
        if changed is not None and path not in changed:
            continue
        out[path] = _git_bytes(repo, "show", f"{sha}:{path}")
    return out


def _build_fixture(root: Path) -> dict:
    """A tiny git history and the case skeleton the exporter consumes (see docstring)."""
    root = Path(root)
    repo = root / "history"
    (repo / "calc").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "tools").mkdir()
    (repo / "docs" / "sessions").mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    (repo / "pyproject.toml").write_text('[project]\nname = "tiny"\n', encoding="utf-8")
    (repo / "calc" / "__init__.py").write_text(BASE_MAIN, encoding="utf-8")
    (repo / "tests" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "tests" / "test_calc.py").write_text(TINY_TEST, encoding="utf-8")
    (repo / "docs" / "sessions" / "log.md").write_text("session log\n", encoding="utf-8")
    (repo / "README.md").write_text("base readme\n", encoding="utf-8")
    (repo / "tools" / "link").symlink_to("../calc")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    base = git(repo, "rev-parse", "HEAD")

    (repo / "calc" / "__init__.py").write_text(REF_MAIN, encoding="utf-8")
    (repo / "calc" / "extra.py").write_text(EXTRA, encoding="utf-8")
    (repo / "docs" / "sessions" / "log.md").write_text("session log\nmore\n", encoding="utf-8")
    (repo / "README.md").write_text("reference readme\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "reference")
    reference = git(repo, "rev-parse", "HEAD")

    case_dir = root / "suite" / "tiny"
    (case_dir / "hidden" / "bench_hidden").mkdir(parents=True)
    (case_dir / "wrong" / "calc").mkdir(parents=True)
    contract = {
        "id": "tiny-t01", "goal": "Fix calc.double so it returns twice the input",
        "spec_refs": ["docs/plans/tiny.md"], "depends_on": [], "non_goals": ["Renaming the tests"],
        "acceptance": ["calc.double(x) returns 2 * x for every integer x"],
        "verification": ["python3 -m unittest -v tests.test_calc"], "risk": "low",
    }
    case = {
        "title": "Fix double() in the tiny package", "kind": "bugfix", "requires": ["python3"],
        "config": {"test_paths": ["tests/**"], "unit_tests": ["python3 -m unittest -q"],
                   "dependency_sources": [],
                   "sandbox": {"ro_binds": [], "rw_binds": [], "path": [], "hide": []}},
        "contract": contract, "hidden": ["python3 -m unittest -v bench_hidden.test_calc"],
    }
    (case_dir / "case.yaml").write_text(yaml.safe_dump(case, sort_keys=False), encoding="utf-8")
    (case_dir / "hidden" / "bench_hidden" / "__init__.py").write_text("", encoding="utf-8")
    (case_dir / "hidden" / "bench_hidden" / "test_calc.py").write_text(TINY_TEST, encoding="utf-8")
    (case_dir / "wrong" / "calc" / "__init__.py").write_text(WRONG_MAIN, encoding="utf-8")
    manifest = {"base": base, "reference": reference, "extraction": list(EXTRACTION_RULES),
                "heldout": _heldout_digest(case_dir)}
    (case_dir / "manifest.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False),
                                            encoding="utf-8")
    return {"repo": repo, "suite": root / "suite", "case_dir": case_dir,
            "base": base, "reference": reference}


def fixture_check(scratch) -> dict:
    """Build the synthetic fixture and check its shape, independent of the exporter.

    The factory replays this before locking the tests: it must pass on the base
    implementation, proving the fixture itself is sound (git history, extraction maths
    and the manifest digest) rather than the exporter.
    """
    fixture = _build_fixture(Path(scratch))
    repo, base, reference = fixture["repo"], fixture["base"], fixture["reference"]
    assert git(repo, "rev-parse", reference + "^1") == base, "reference's first parent must be base"
    assert _extract(repo, base, EXTRACTION_RULES) == {
        "pyproject.toml": b'[project]\nname = "tiny"\n',
        "calc/__init__.py": BASE_MAIN.encode(),
        "tests/__init__.py": b"",
        "tests/test_calc.py": TINY_TEST.encode(),
        "tools/link": b"../calc",
    }, "the extraction rules select exactly the relevant source tree, tests and links"
    changed = set(git(repo, "diff", "--name-only", f"{base}..{reference}").splitlines())
    assert _extract(repo, reference, EXTRACTION_RULES, changed=changed) == {
        "calc/__init__.py": REF_MAIN.encode(), "calc/extra.py": EXTRA.encode(),
    }, "the reference diff restricted to the rules is the solution overlay"
    assert not any("README" in path or "docs/" in path
                   for path in _extract(repo, reference, EXTRACTION_RULES)), \
        "session logs and other excluded paths stay out of the exported tree"
    manifest = _manifest(fixture["case_dir"])
    assert set(("base", "reference", "extraction", "heldout")) <= set(manifest)
    assert manifest["heldout"] == _heldout_digest(fixture["case_dir"]), \
        "the manifest records the identity of the held-out check"
    assert re.fullmatch(SHA_RE_STR, base) and re.fullmatch(SHA_RE_STR, reference)
    print(f"fixture ok: base={base[:12]} reference={reference[:12]}")
    return fixture


# ---------------------------------------------------------------------- the pinned cases

def test_pinned_cases_export_reproducibly(tmp_path, capsys):
    """The three pinned cases ship as a complete native suite whose export reproduces
    itself: the same digests from two materializations at different destinations, and a
    byte-identical suite from two exports of the recorded git objects."""
    module = _load_exporter()
    assert main(["bench", "cases", "--cases", str(CASES_DIR)]) == 0
    assert "loop-spec" in capsys.readouterr().out

    suite = _pinned_cases()
    for case in suite:
        assert case.contract.id == f"{case.id}-t01"
        pinned = PINNED[case.id]
        manifest = _manifest(case.dir)
        for key in ("base", "reference"):
            assert re.fullmatch(SHA_RE_STR, manifest[key]), \
                f"{case.id}: manifest.{key} must be a full commit SHA"
            assert manifest[key].startswith(pinned[key]), \
                f"{case.id}: manifest.{key} is not the pinned {pinned[key]}"
        assert isinstance(manifest["extraction"], list) and manifest["extraction"] and \
            all(isinstance(rule, str) and rule for rule in manifest["extraction"]), \
            f"{case.id}: the manifest must record non-empty extraction rules"
        assert manifest["heldout"] == _heldout_digest(case.dir), \
            f"{case.id}: the manifest's heldout value is not the identity of its hidden/ files"

    # a documented mapping from historical task ID to native case contract ID
    docs = [path for path in AGENT_LOOP.rglob("*")
            if path.is_file() and path.suffix in (".md", ".yaml", ".yml", ".txt", ".json")]
    assert docs, f"no tracking files under {AGENT_LOOP}"
    texts = {path: path.read_text(encoding="utf-8", errors="replace") for path in docs}
    for case in suite:
        contract = case.contract.id
        pair = [text for text in texts.values()
                if contract in text and any(a in text for a in PINNED[case.id]["anchors"])]
        assert pair, (f"{case.id}: no file under {AGENT_LOOP} pairs the historical task with "
                      f"its native contract ID {contract}")

    # materializes twice with the same digest, independent of destination
    first, second = tmp_path / "first", tmp_path / "second"
    for case in suite:
        assert cases.materialize(case, first / case.id) == cases.materialize(case, second / case.id), \
            f"{case.id}: two materializations must agree on the base digest"

    if not _pinned_objects_present():
        # a shallow clone cannot export: the exporter must name the missing prerequisite
        with pytest.raises(module.ExportError) as error:
            module.export(ROOT, CASES_DIR, tmp_path / "export")
        shas = [entry[key] for entry in PINNED.values() for key in ("base", "reference")]
        assert any(sha in str(error.value) for sha in shas), \
            "a missing pinned git object must be named before any model can be called"
        return

    before = {case.id: _tree(case.dir) for case in suite}
    exports = []
    for dest in (tmp_path / "export-one", tmp_path / "export-two"):
        module.export(ROOT, CASES_DIR, dest)
        exports.append(cases.load_cases(dest))
    assert {case.id for case in exports[0]} == {case.id for case in exports[1]} == \
        set(EXPECTED_CASES), "an export must produce the three shipped cases and nothing else"
    for case in suite:
        for exported in exports:
            exported_case = next(c for c in exported if c.id == case.id)
            assert _tree(exported_case.dir) == _tree(case.dir), \
                f"{case.id}: the export must reproduce the shipped case byte-for-byte"
            assert cases.materialize(exported_case, tmp_path / "materialized" / case.id) == \
                cases.materialize(case, tmp_path / "shipped" / case.id), \
                f"{case.id}: exported and shipped cases must materialize to the same digest"
    for case in suite:
        assert _tree(case.dir) == before[case.id], "the export must not write into the suite it reads"


def test_base_reference_and_wrong_answer(tmp_path):
    """Every pinned case: the held-out check fails behaviorally on the base tree, passes
    on the reference (which also passes the case's visible checks), and rejects the
    shipped plausible wrong answer."""
    for case in _pinned_cases():
        make_sandbox = _sandbox_factory(case, tmp_path)
        assert case.contract.verification, f"{case.id}: visible contract checks are missing"

        repo = tmp_path / f"{case.id}-base"
        base = cases.materialize(case, repo)
        _assert_rejected_behaviorally(
            cases.score_hidden(case, repo, base, make_sandbox), f"base tree of {case.id}")

        repo = tmp_path / f"{case.id}-reference"
        cases.materialize(case, repo)
        reference = _overlay(repo, case.solution_dir, "reference solution")
        score = cases.score_hidden(case, repo, reference, make_sandbox)
        assert score.passed, f"{case.id}: the reference must pass every hidden command"
        assert all(result.output.strip() for result in score.commands), \
            f"{case.id}: a passing hidden command must produce output"
        _passes(case.contract.verification, make_sandbox, repo, f"{case.id} visible checks")
        _passes(case.cfg.unit_tests, make_sandbox, repo, f"{case.id} project tests")
        _passes(case.pass_to_pass, make_sandbox, repo, f"{case.id} pass-to-pass")

        wrong_dir = case.dir / "wrong"
        assert wrong_dir.is_dir() and any(path.is_file() for path in wrong_dir.rglob("*")), \
            f"{case.id}: the case must ship exactly one plausible wrong answer under wrong/"
        repo = tmp_path / f"{case.id}-wrong"
        cases.materialize(case, repo)
        wrong = _overlay(repo, wrong_dir, "plausible wrong answer")
        assert git(repo, "diff", "--name-only", "HEAD~1..HEAD"), \
            f"{case.id}: the wrong answer must actually change the tree"
        _assert_rejected_behaviorally(
            cases.score_hidden(case, repo, wrong, make_sandbox), f"wrong answer of {case.id}")


def test_answers_and_future_commits_stay_out_of_the_cell(tmp_path):
    """The starting tree carries only the extracted base: no held-out files, no reference
    or wrong-answer material, a single-commit history with no reachable pinned commit, a
    sandbox that binds nothing from the host, and no readable answer from inside it."""
    suite = _pinned_cases()
    for case in suite:
        manifest = _manifest(case.dir)
        repo = tmp_path / case.id
        cases.materialize(case, repo)

        tracked = set(git(repo, "ls-files").splitlines())
        repo_files = {path.relative_to(case.repo_dir).as_posix()
                      for path in case.repo_dir.rglob("*") if path.is_file()}
        assert tracked == repo_files | {".factory/config.yaml", f"docs/plans/{case.id}.md"}, \
            f"{case.id}: the starting tree must be exactly the extracted tree plus case metadata"

        for name in ("hidden", "solution", "wrong"):
            for path in (case.dir / name).rglob("*"):
                if not path.is_file():
                    continue
                relative = path.relative_to(case.dir / name).as_posix()
                if name == "hidden" or not (case.repo_dir / relative).exists():
                    assert relative not in tracked, \
                        f"{case.id}: {name}/{relative} leaked into the starting tree"

        assert git(repo, "rev-list", "--count", "HEAD") == "1", \
            f"{case.id}: the starting tree must have a single-commit history"
        assert git(repo, "remote") == "", f"{case.id}: the case repository must have no remote"
        for key in ("base", "reference"):
            sha = manifest[key]
            missing = subprocess.run(["git", "cat-file", "-e", sha], cwd=repo,
                                     capture_output=True)
            assert missing.returncode != 0, \
                f"{case.id}: the pinned {key} commit {sha[:12]} must not be an object of the starting tree"

        assert case.cfg.sandbox.ro_binds == () and case.cfg.sandbox.rw_binds == (), \
            f"{case.id}: the case sandbox must bind nothing from the host"
        for source in case.cfg.dependency_dirs():
            assert source.is_dir(), \
                f"{case.id}: locked dependency source {source} is missing"
            for name in ("hidden", "solution", "wrong"):
                assert not _inside(case.dir / name, source), \
                    f"{case.id}: {name}/ is readable under its dependency source {source}"

    if not shutil.which("bwrap"):
        pytest.skip("probing the sandbox needs bubblewrap; the structural checks above ran")
    targets = [ROOT / "pyproject.toml",
               ROOT / "docs" / "plans" / "agent-loop-perf.md"]
    for case in suite:
        targets += [path for name in ("hidden", "solution", "wrong")
                    for path in (case.dir / name).rglob("*") if path.is_file()]
    command = ("for f in " + " ".join(shlex.quote(str(target)) for target in targets) +
               '; do cat -- "$f" >/dev/null 2>&1 && printf \'%s\\n\' "$f"; done')
    for case in suite:  # recorded git objects of the evaluator checkout must stay out of reach
        command += ("; git -C " + shlex.quote(str(ROOT)) + " cat-file -e " +
                    _manifest(case.dir)["reference"] + " 2>/dev/null && printf 'git-object\\n'")
    command += "; true"
    for case in suite:
        repo = tmp_path / f"{case.id}-probe"
        cases.materialize(case, repo)
        box = _sandbox_factory(case, tmp_path)(repo)
        result = box.run(command)
        assert result.code == 0, result.output
        readable = [line for line in result.output.strip().splitlines() if line]
        assert not readable, \
            f"{case.id}: the agent sandbox read the evaluator's files: {', '.join(readable)}"
        bench_run._check_hidden_files(case)   # the bench's own visibility probe must not raise


# ------------------------------------------ the exporter, exercised on a local fixture

def test_exporter_replays_a_small_local_git_fixture(tmp_path):
    """Offline export mechanics on a tiny git history: the exporter regenerates the case
    from recorded git objects, deterministically, as a loadable native case."""
    module = _load_exporter()
    fixture = _build_fixture(tmp_path / "fixture")
    suite_before = _tree(fixture["suite"])

    first, second = tmp_path / "first", tmp_path / "second"
    module.export(fixture["repo"], fixture["suite"], first)
    module.export(fixture["repo"], fixture["suite"], second)

    expected_repo = _extract(fixture["repo"], fixture["base"], EXTRACTION_RULES)
    expected_solution = _extract(fixture["repo"], fixture["reference"], EXTRACTION_RULES,
                                  changed=set(git(fixture["repo"], "diff", "--name-only",
                                                 f"{fixture['base']}..{fixture['reference']}").splitlines()))
    for dest in (first, second):
        case_dir = dest / "tiny"
        tree = {}
        for path in (case_dir / "repo").rglob("*"):
            relative = path.relative_to(case_dir / "repo").as_posix()
            if path.is_symlink():
                tree[relative] = os.readlink(path).encode()
            elif path.is_file():
                tree[relative] = path.read_bytes()
        assert tree == expected_repo, "repo/ must be the extraction of the base tree"
        assert not (case_dir / "repo" / "README.md").exists() and \
            not (case_dir / "repo" / "docs").exists(), "excluded paths stay out of the export"
        assert (case_dir / "repo" / "tools" / "link").is_symlink(), "symlinks survive the export"
        solution = {}
        for path in (case_dir / "solution").rglob("*"):
            relative = path.relative_to(case_dir / "solution").as_posix()
            if path.is_file():
                solution[relative] = path.read_bytes()
        assert solution == expected_solution, "solution/ is the extraction of the reference diff"

    assert _tree(first / "tiny") == _tree(second / "tiny"), \
        "two exports of one suite from one source must be byte-identical"
    assert _tree(fixture["suite"]) == suite_before, "the export must not write into the suite"
    assert main(["bench", "cases", "--cases", str(first)]) == 0
    exported = cases.load_cases(first)
    assert [case.id for case in exported] == ["tiny"]
    assert cases.materialize(exported[0], tmp_path / "m1") == \
        cases.materialize(cases.load_cases(second)[0], tmp_path / "m2"), \
        "the same digest independent of destination"


def test_a_synthetic_case_rejects_its_wrong_answer_offline(tmp_path):
    """Export, solvability and rejection, all offline on the local fixture: the exported
    case fails its held-out check on the base, passes with the reference, and rejects
    the shipped wrong answer."""
    module = _load_exporter()
    fixture = _build_fixture(tmp_path / "fixture")
    dest = tmp_path / "export"
    module.export(fixture["repo"], fixture["suite"], dest)

    case = cases.load_case(dest / "tiny")
    make_sandbox = _sandbox_factory(case, tmp_path)

    repo = tmp_path / "base"
    base = cases.materialize(case, repo)
    _assert_rejected_behaviorally(cases.score_hidden(case, repo, base, make_sandbox),
                                  "base tree of tiny")

    repo = tmp_path / "reference"
    cases.materialize(case, repo)
    reference = _overlay(repo, case.solution_dir, "reference solution")
    assert cases.score_hidden(case, repo, reference, make_sandbox).passed
    _passes(case.contract.verification, make_sandbox, repo, "tiny visible checks")

    repo = tmp_path / "wrong"
    cases.materialize(case, repo)
    wrong = _overlay(repo, case.dir / "wrong", "plausible wrong answer")
    assert git(repo, "diff", "--name-only", "HEAD~1..HEAD"), "the wrong answer changed nothing"
    _assert_rejected_behaviorally(cases.score_hidden(case, repo, wrong, make_sandbox),
                                  "wrong answer of tiny")


def test_missing_prerequisites_are_named_before_any_model_call(tmp_path):
    """A missing recorded git object and a missing locked dependency are each named
    before any model can be called."""
    module = _load_exporter()

    fixture = _build_fixture(tmp_path / "fixture")
    suite = shutil.copytree(fixture["suite"], tmp_path / "suite")
    bogus = "f" * 40
    manifest = _manifest(suite / "tiny")
    manifest["base"] = bogus
    (suite / "tiny" / "manifest.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False),
                                                  encoding="utf-8")
    with pytest.raises(module.ExportError) as error:
        module.export(fixture["repo"], suite, tmp_path / "dest")
    assert bogus in str(error.value), "the missing git object must be named"

    missing = tmp_path / "no-such-dependency-cache"
    case_dir = tmp_path / "adder-case" / "adder"
    shutil.copytree(BENCH_CASES / "adder", case_dir)
    data = yaml.safe_load((case_dir / "case.yaml").read_text())
    data["config"]["dependency_sources"] = [str(missing)]
    (case_dir / "case.yaml").write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    case = cases.load_case(case_dir)
    with pytest.raises(bench_run.BenchError) as error:
        bench_run.preflight(ROOT, C.load(ROOT), [case], [], sandbox_on=False)
    assert str(missing) in str(error.value), "the missing locked dependency must be named"
