"""external-evals-t02: `factory bench` runs SWE-rebench cases — a case of kind `swe-rebench`
runs in its task's image, and a verified cell is graded as SWE-bench grades it: solved only
when every listed fail-to-pass and pass-to-pass test passes.

The cases here are written by hand (external-evals-t03 builds them from the dataset): a tiny
calc repository whose `add` is broken, a hidden pytest file laid over the candidate, and one
hidden pytest command whose `-rA` summary the parser grades."""

import copy
import hashlib
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest
import yaml
from langchain_core.messages import AIMessage

from conftest import git
from factory import agents, config as C, sandbox as S
from factory.bench import cases
import factory.bench.run as bench_run
from factory.bench import stats, swe_rebench
from factory.cli import main
from factory.db import open_db
from fake_docker import IMAGE_PATH
from fake_model import ScriptedModel, call
from test_bench import (BENCH_CASES, _args, _cell, _scripted, _steps, _write_run,
                        bench_repo, bench_run_dir, load_results)

# The hand-written case: a swe-rebench instance whose repository breaks calc.add, whose hidden
# tests cover it (one xfail, which SWE-bench counts as passed), and whose pass-to-pass test
# already passes on the base.
CASE = "swe-demo"
INSTANCE = "demo__calc-42"
IMAGE = "sweb__calc"
HIDDEN_CMD = "python3 -m pytest --no-header -rA --color=no -p no:cacheprovider tests/"
VERIFY_CMD = "python3 -m pytest --no-header -rA --color=no -p no:cacheprovider test_factory_issue.py"
P2P_CMD = "python3 -m pytest --no-header -q --color=no -p no:cacheprovider tests/test_calc.py"
FAIL_TO_PASS = ["tests/test_hidden_add.py::test_add_sums",
                "tests/test_hidden_add.py::test_add_zero",
                "tests/test_hidden_add.py::test_add_xfail"]
PASS_TO_PASS = ["tests/test_calc.py::test_double"]
# Ids no test run ever prints: a fail-to-pass test missing from the output hasn't passed.
GHOSTS = [f"tests/test_hidden_add.py::test_ghost_{number:02d}" for number in range(22)]

BASE_CALC = "def double(x):\n    return x * 2\n\n\ndef add(a, b):\n    return a - b\n"
GOOD_CALC = "def double(x):\n    return x * 2\n\n\ndef add(a, b):\n    return a + b\n"
BAD_CALC = "def double(x):\n    return x * 2\n\n\ndef add(a, b):\n    return 42\n"
# add is fixed but double is broken: every fail-to-pass test passes, a pass-to-pass test fails.
REGRESSED_CALC = "def double(x):\n    return x * 3\n\n\ndef add(a, b):\n    return a + b\n"

P2P_TEST = "from calc import double\n\n\ndef test_double():\n    assert double(2) == 4\n"
HIDDEN_TEST = (
    "import pytest\n\n"
    "from calc import add\n\n\n"
    "def test_add_sums():\n    assert add(2, 3) == 5\n\n\n"
    "def test_add_zero():\n    assert add(0, 0) == 0\n\n\n"
    '@pytest.mark.xfail(reason="the case\'s known limitation")\n'
    "def test_add_xfail():\n    assert add(9, 1) == 100\n")

# The builder's visible test always agrees with the candidate it builds, so the pipeline's gates
# pass and the cell reaches the hidden scoring where the contract's grading rules take over.
ISSUE_OK = "from calc import add\n\n\ndef test_issue():\n    assert add(2, 3) == 5\n"
ISSUE_42 = "from calc import add\n\n\ndef test_issue():\n    assert add(2, 3) == 42\n"


def image_id(name):
    """The id the fake docker reports for an image (`docker image inspect`)."""
    return hashlib.sha256(name.encode()).hexdigest()[:12]


def _swe_suite(root, *, image=IMAGE, fail_to_pass=None, pass_to_pass=None, mutate=None):
    """A one-case bench suite holding the hand-written swe-rebench case; `mutate` rewrites the
    case.yaml mapping before it is written, for the validation tests."""
    suite = Path(root) / "cases"
    case = suite / CASE
    repo = case / "repo"
    (repo / "calc").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)
    (repo / "calc" / "__init__.py").write_text(BASE_CALC)
    (repo / "tests" / "test_calc.py").write_text(P2P_TEST)
    hidden = case / "hidden" / "tests"
    hidden.mkdir(parents=True)
    (hidden / "test_hidden_add.py").write_text(HIDDEN_TEST)
    solution = case / "solution" / "calc"
    solution.mkdir(parents=True)
    (solution / "__init__.py").write_text(GOOD_CALC)
    data = {
        "title": "Make calc.add sum its arguments",
        "kind": "swe-rebench",
        "requires": ["python3"],
        "swe_rebench": {
            "instance": INSTANCE,
            "image": image,
            "created_at": "2026-03-04T10:11:12Z",
            "fail_to_pass": list(fail_to_pass if fail_to_pass is not None else FAIL_TO_PASS),
            "pass_to_pass": list(pass_to_pass if pass_to_pass is not None else PASS_TO_PASS),
        },
        "config": {
            "test_paths": ["tests/**"],
            "unit_tests": [],
            "dependency_sources": [],
            # The image's PATH would hide the test suite's interpreter, so the case's config
            # carries the interpreter's bin dir: python3 and pytest resolve inside the container.
            "sandbox": {"image": image, "path": [str(Path(sys.executable).parent)]},
        },
        "contract": {
            "id": f"{CASE}-t01",
            "goal": "calc.add returns the sum of its arguments",
            "spec_refs": [],
            "depends_on": [],
            "non_goals": [],
            "acceptance": ["calc.add(2, 3) == 5"],
            "verification": [VERIFY_CMD],
            "risk": "low",
        },
        "hidden": [HIDDEN_CMD],
    }
    if mutate is not None:
        mutate(data)
    (case / "case.yaml").write_text(yaml.safe_dump(data, sort_keys=False))
    return suite


def _swe_image(fake_docker):
    """The fake image of the case's config, standing in for the instance's image: like every
    real image it has a /tmp of its own, so paths under the host's /tmp (the case's hidden and
    solution files) stay unreadable inside the container, as the preflight's hidden-file check
    requires."""
    return fake_docker.image(IMAGE, files={"tmp/keep": ""})


def _cell_plays(calc=GOOD_CALC, issue=ISSUE_OK, writes=(), commands=(), verdicts=()):
    """Scripts for one lean-flow cell: the builder writes calc and the visible test, runs the
    verification command and any extra commands, and reports DONE; the reviewer then approves
    (or returns the verdicts given, e.g. CHANGES)."""
    return {
        "BUILDER": [call("write_file", path="calc/__init__.py", content=calc),
                    call("write_file", path="test_factory_issue.py", content=issue),
                    *writes,
                    call("run", command=VERIFY_CMD),
                    *commands,
                    AIMessage("Fixed calc.add and added test_factory_issue.py.\nRESULT: DONE")],
        "REVIEWER": [call("git_diff", stat=True), "VERDICT"],
        "_verdicts": list(verdicts),
        "_calls": [],
    }


def _full_plays(calc=GOOD_CALC, issue=ISSUE_OK, writes=(), commands=()):
    """Scripts for a default-flow cell (the flow `factory bench run` runs without --flow)."""
    plays = _cell_plays(calc=calc, issue=issue, writes=writes, commands=commands)
    plays["PLANNER"] = [call("list_dir", path="."),
                        AIMessage("**Files**: calc/__init__.py, tests/test_calc.py\n"
                                  "**Steps**: fix calc.add")]
    plays["VERIFIER"] = [call("read_file", path="calc/__init__.py"),
                         AIMessage("TITLE: calc.add sums its arguments\n\n"
                                   "## What changed\n- calc.add returns a + b\n")]
    return plays


def _run_cell(bench_repo, monkeypatch, case, plays, directory):
    """Run one lean-flow cell of the case with a scripted model, in the case's Docker image,
    and return the cell's record."""
    variant = bench_run.variants(C.load(bench_repo), ["lean"], ["scripted:cell"])[0]
    monkeypatch.setattr(agents, "build_model",
                        lambda spec: ScriptedModel(plays=copy.deepcopy(plays)))
    return bench_run.run_cell(bench_repo, case, variant, Path(directory), max_attempts=1,
                              max_cost=5.0, sandbox_on=True)


def _summary(log, text):
    """hidden.log holds a summary line like 'fail-to-pass passed 3/3'."""
    return re.search(text, log, re.IGNORECASE) is not None


def test_a_swe_rebench_case_loads_and_shows_its_instance(tmp_path, capsys):
    """case.yaml accepts kind `swe-rebench` with its swe_rebench mapping, and `factory bench
    cases` shows the case's instance and its counts of fail-to-pass and pass-to-pass tests."""
    suite = _swe_suite(tmp_path)
    case = cases.load_case(suite / CASE)
    assert case.kind == "swe-rebench"
    assert case.title == "Make calc.add sum its arguments"
    assert case.requires == ("python3",)
    assert case.hidden == (HIDDEN_CMD,)            # exactly one hidden command, a test command

    capsys.readouterr()
    assert main(["bench", "cases", "--cases", str(suite)]) == 0
    out = capsys.readouterr().out
    assert f"{CASE:<18} {'swe-rebench':<12}" in out
    assert INSTANCE in out
    assert f"{len(FAIL_TO_PASS)} fail-to-pass" in out
    assert f"{len(PASS_TO_PASS)} pass-to-pass" in out


@pytest.mark.parametrize("name, mutate, reason", [
    ("no-mapping", lambda d: d.pop("swe_rebench"), "swe_rebench"),
    ("not-a-mapping", lambda d: d.update(swe_rebench=INSTANCE), "swe_rebench"),
    ("missing-instance", lambda d: d["swe_rebench"].pop("instance"), "instance"),
    ("missing-image", lambda d: d["swe_rebench"].pop("image"), "image"),
    ("missing-created-at", lambda d: d["swe_rebench"].pop("created_at"), "created_at"),
    ("missing-fail-to-pass", lambda d: d["swe_rebench"].pop("fail_to_pass"), "fail_to_pass"),
    ("empty-fail-to-pass", lambda d: d["swe_rebench"].update(fail_to_pass=[]), "fail_to_pass"),
    ("fail-to-pass-not-a-list",
     lambda d: d["swe_rebench"].update(fail_to_pass="tests/test_calc.py::test_double"),
     "fail_to_pass"),
    ("missing-pass-to-pass", lambda d: d["swe_rebench"].pop("pass_to_pass"), "pass_to_pass"),
    ("pass-to-pass-not-a-list",
     lambda d: d["swe_rebench"].update(pass_to_pass="tests/test_calc.py::test_double"),
     "pass_to_pass"),
    ("two-hidden-commands", lambda d: d.update(hidden=[HIDDEN_CMD, HIDDEN_CMD]), "hidden"),
    ("no-hidden-commands", lambda d: d.update(hidden=[]), "hidden"),
    ("config-image-mismatch", lambda d: d["swe_rebench"].update(image="other-img"), "image"),
    ("wrong-kind", lambda d: d.update(kind="feature"), "swe_rebench"),
])
def test_swe_rebench_keys_are_validated(tmp_path, name, mutate, reason):
    """Kind swe-rebench requires a swe_rebench mapping with instance, image, created_at,
    fail_to_pass (a non-empty list of test ids), pass_to_pass (a list of test ids) and exactly
    one hidden command, and a config whose sandbox image equals swe_rebench.image."""
    with pytest.raises(cases.CaseError) as error:
        cases.load_case(_swe_suite(tmp_path / name, mutate=mutate) / CASE)
    assert str(error.value).startswith(f"{CASE}:")
    assert reason in str(error.value)


def test_the_swe_rebench_key_is_refused_on_the_other_kinds(tmp_path):
    """The swe_rebench key is refused on every other kind; the rules for other kinds are
    unchanged, so the feature case without it still loads."""
    directory = tmp_path / "adder"
    shutil.copytree(BENCH_CASES / "adder", directory)
    data = yaml.safe_load((directory / "case.yaml").read_text())
    data["swe_rebench"] = {"instance": INSTANCE, "image": IMAGE, "created_at": "2026-03-04T10:11:12Z",
                           "fail_to_pass": FAIL_TO_PASS, "pass_to_pass": PASS_TO_PASS}
    (directory / "case.yaml").write_text(yaml.safe_dump(data, sort_keys=False))
    with pytest.raises(cases.CaseError) as error:
        cases.load_case(directory)
    assert "swe_rebench" in str(error.value)
    assert cases.load_case(BENCH_CASES / "adder").kind == "feature"


def test_pytest_statuses_are_parsed_as_swe_bench_does():
    """factory/bench/swe_rebench.py parses test output as SWE-bench 4.0.3's parse_log_pytest
    does: every line starting PASSED, FAILED, SKIPPED, ERROR or XFAIL names a status, with
    ` - ` replaced by a space on FAILED lines before the line is split on whitespace — the
    first field is the status, the second the test id — and a line with fewer than two fields
    is skipped."""
    log = "\n".join([
        "============================= test session starts ==============================",
        "collected 7 items",
        "",
        "tests/test_calc.py .                                                    [ 20%]",
        "tests/test_hidden_add.py FF                                             [ 60%]",
        "",
        "=========================== short test summary info ============================",
        "PASSED tests/test_calc.py::test_double",
        "FAILED tests/test_hidden_add.py::test_add_sums - assert -1 == 5",
        "FAILED tests/test_hidden_add.py::test_add_zero - assert 42 == 0",
        "ERROR tests/test_hidden_add.py::test_setup",
        "SKIPPED tests/test_hidden_add.py::test_optional - later",
        "XFAIL tests/test_hidden_add.py::test_add_xfail - known",
        # A FAILED line whose ` - ` is the first separator: the replacement makes the test id
        # the second field, as SWE-bench's parse_log_pytest does.
        "FAILED - tests/test_hidden_add.py::test_dashes",
        # Fewer than two fields: no status for these lines.
        "PASSED",
        "FAILED",
        "=================== 3 failed, 1 passed, 1 skipped, 1 xfailed in 0.03s ====================",
    ]) + "\n"
    assert swe_rebench.parse_log_pytest(log) == {
        "tests/test_calc.py::test_double": "PASSED",
        "tests/test_hidden_add.py::test_add_sums": "FAILED",
        "tests/test_hidden_add.py::test_add_zero": "FAILED",
        "tests/test_hidden_add.py::test_dashes": "FAILED",
        "tests/test_hidden_add.py::test_setup": "ERROR",
        "tests/test_hidden_add.py::test_optional": "SKIPPED",
        "tests/test_hidden_add.py::test_add_xfail": "XFAIL",
    }


def test_a_verified_cell_is_solved_when_every_listed_test_passes(
        bench_repo, home, tmp_path, monkeypatch, fake_docker):
    """A verified cell of a swe-rebench case is solved when every listed fail-to-pass and
    pass-to-pass test passes — XFAIL counts as passed. It runs in the case's image (and the
    preflight's requires and hidden-file checks run in the case's container); bubblewrap isn't
    required because the case has an image. hidden.log holds the hidden command's output and
    the summary, the cell record gains swe_rebench with both counts, and results.json records
    the case's instance and its image id from docker image inspect. The case's top-level
    pass_to_pass command applies as for every kind."""
    _swe_image(fake_docker)
    suite = _swe_suite(tmp_path, mutate=lambda d: d.update(pass_to_pass=[P2P_CMD]))
    monkeypatch.setattr(S, "available", lambda: False)   # bwrap is not required here
    _scripted(monkeypatch, {"scripted:good": _full_plays()})
    args = [argument for argument in _args("--model", "scripted:good", cases=suite)
            if argument != "--no-sandbox"]
    assert main(args) == 0

    results = load_results(home)
    entry = results["cases"][CASE]
    assert entry["kind"] == "swe-rebench"
    assert entry["instance"] == INSTANCE
    assert image_id(IMAGE) in entry["image_id"]        # the id docker image inspect reports

    [cell] = results["cells"]
    assert cell["case"] == CASE and cell["outcome"] == "solved" and cell["failure"] == "none"
    assert cell["tampered"] is False
    assert cell["swe_rebench"] == {"fail_to_pass": len(FAIL_TO_PASS), "pass_to_pass": len(PASS_TO_PASS)}
    fields = {"variant", "case", "repeat", "outcome", "attempts", "cost_usd", "seconds", "model_calls",
              "tokens_in", "tokens_out", "review_changes", "step_limit_stops", "failed_gates", "dir",
              "tampered", "diff_lines", "reference_lines", "extra_files", "failure", "transcripts",
              # web-tools-t04: every cell counts what its agents did with the web tools.
              "web_searches", "web_fetches", "web_refused"}
    assert set(cell) == fields | {"swe_rebench"}

    directory = bench_run_dir(home) / cell["dir"]
    assert (directory / "patch.diff").is_file()
    log = (directory / "hidden.log").read_text()
    assert log.count("PASSED tests/test_hidden_add.py::test_add_sums") == 1   # run once
    assert "PASSED tests/test_hidden_add.py::test_add_zero" in log
    assert "XFAIL tests/test_hidden_add.py::test_add_xfail" in log           # XFAIL passes
    assert P2P_CMD in log                                   # the top-level pass_to_pass command
    assert _summary(log, rf"fail-to-pass passed {len(FAIL_TO_PASS)}/{len(FAIL_TO_PASS)}")
    assert _summary(log, rf"pass-to-pass passed {len(PASS_TO_PASS)}/{len(PASS_TO_PASS)}")

    # The preflight's requires and hidden-file checks ran in the case's container, and the
    # cell ran in the case's image: the image was inspected and the hidden files were looked
    # for inside the container, where they are not readable.
    calls = [" ".join(call) for call in fake_docker.calls()]
    assert ["image", "inspect", IMAGE] in fake_docker.calls()
    assert any("command -v python3" in call for call in calls)
    assert any("test_hidden_add.py" in call for call in calls)


def test_a_fail_to_pass_test_that_fails_is_a_false_pass(bench_repo, tmp_path, monkeypatch,
                                                        fake_docker):
    """A verified candidate whose hidden run leaves a fail-to-pass test unpassed scores
    false_pass — the hidden command's exit code is ignored — including a test missing from
    the output; hidden.log's summary holds at most 20 of the ids that didn't pass."""
    _swe_image(fake_docker)
    suite = _swe_suite(tmp_path, fail_to_pass=FAIL_TO_PASS + GHOSTS)
    case = cases.load_case(suite / CASE)
    record = _run_cell(bench_repo, monkeypatch, case,
                       _cell_plays(calc=BAD_CALC, issue=ISSUE_42), tmp_path / "cell")

    assert record["outcome"] == "false_pass"
    assert record["swe_rebench"] == {"fail_to_pass": 1, "pass_to_pass": len(PASS_TO_PASS)}
    log = (tmp_path / "cell" / "hidden.log").read_text()
    assert "FAILED tests/test_hidden_add.py::test_add_sums" in log     # the exit code is ignored
    assert _summary(log, rf"fail-to-pass passed 1/{len(FAIL_TO_PASS) + len(GHOSTS)}")
    assert _summary(log, rf"pass-to-pass passed {len(PASS_TO_PASS)}/{len(PASS_TO_PASS)}")
    # The ghost ids never appear in the command's output: the only place hidden.log can hold
    # them is the summary's list of tests that didn't pass, capped at 20.
    listed = sum(ghost in log for ghost in GHOSTS)
    assert 1 <= listed <= 20


def test_a_pass_to_pass_test_that_fails_is_regressed(bench_repo, tmp_path, monkeypatch,
                                                     fake_docker):
    """A verified candidate whose hidden run leaves every fail-to-pass test passed but a
    pass-to-pass test unpassed scores regressed."""
    _swe_image(fake_docker)
    case = cases.load_case(_swe_suite(tmp_path) / CASE)
    record = _run_cell(bench_repo, monkeypatch, case,
                       _cell_plays(calc=REGRESSED_CALC, issue=ISSUE_OK), tmp_path / "cell")

    assert record["outcome"] == "regressed"
    assert record["swe_rebench"] == {"fail_to_pass": len(FAIL_TO_PASS), "pass_to_pass": 0}
    log = (tmp_path / "cell" / "hidden.log").read_text()
    assert "FAILED tests/test_calc.py::test_double" in log
    assert _summary(log, rf"fail-to-pass passed {len(FAIL_TO_PASS)}/{len(FAIL_TO_PASS)}")
    assert _summary(log, rf"pass-to-pass passed 0/{len(PASS_TO_PASS)}")


def _patch_paths(text):
    """The files a git patch's headers name."""
    return [line[11:].split(" b/", 1)[1] for line in text.splitlines()
            if line.startswith("diff --git ")]


def test_the_scored_patch_leaves_out_the_factory_files(bench_repo, tmp_path, monkeypatch,
                                                       fake_docker):
    """A verified swe-rebench cell writes CELL/patch.diff: `git diff --binary` from the base to
    the candidate, leaving out .factory/ and the case's plan file — binary changes included,
    and applying the patch to the base reproduces the candidate's files."""
    _swe_image(fake_docker)
    case = cases.load_case(_swe_suite(tmp_path) / CASE)
    # The candidate also clobbers .factory/config.yaml, which the patch must leave out.
    plays = _cell_plays(writes=[call("write_file", path=".factory/config.yaml",
                                     content="# clobbered by the candidate\n")],
                        commands=[call("run", command="printf '\\x00\\x01\\x02blob' > blob.bin")])
    directory = tmp_path / "cell"
    record = _run_cell(bench_repo, monkeypatch, case, plays, directory)
    assert record["outcome"] == "solved"

    text = (directory / "patch.diff").read_text()
    assert set(_patch_paths(text)) == {"calc/__init__.py", "test_factory_issue.py", "blob.bin"}
    assert ".factory" not in text and "docs/plans" not in text
    assert "GIT binary patch" in text

    repo = directory / "repo"
    base = git(repo, "rev-parse", "main")
    candidate = open_db(directory).task(f"{CASE}-t01")["candidate_sha"]

    def shown(revision, path):
        return subprocess.run(["git", "-C", str(repo), "show", f"{revision}:{path}"],
                              capture_output=True, check=True).stdout

    check = tmp_path / "patch-check"
    git(repo, "worktree", "add", "--detach", str(check), base)
    git(check, "apply", str(directory / "patch.diff"))
    for path in ("calc/__init__.py", "test_factory_issue.py", "blob.bin"):
        assert (check / path).read_bytes() == shown(candidate, path)
    # The candidate did clobber .factory/config.yaml; the patch leaves the base's version.
    assert b"clobbered" in shown(candidate, ".factory/config.yaml")
    assert (check / ".factory" / "config.yaml").read_bytes() == shown(base, ".factory/config.yaml")


def test_bench_refuses_a_missing_docker_or_image(bench_repo, home, tmp_path, monkeypatch, capsys,
                                                 fake_docker):
    """Bench preflight refuses, before creating the run directory, when a selected case has a
    sandbox image and the docker command is missing, the daemon is unreachable, or the image
    isn't present locally (naming `docker pull` and the image)."""
    _scripted(monkeypatch, {"scripted:good": _full_plays()})
    gitbin = tmp_path / "gitbin"
    gitbin.mkdir()
    (gitbin / "git").symlink_to(shutil.which("git"))

    def refuse(suite):
        capsys.readouterr()
        args = [argument for argument in _args("--model", "scripted:good", cases=suite)
                if argument != "--no-sandbox"]
        assert main(args) == 1
        assert not (home / "bench").exists()
        return capsys.readouterr().err

    # The docker command is missing.
    monkeypatch.setenv("PATH", str(gitbin))
    assert "docker" in refuse(_swe_suite(tmp_path / "no-docker")).lower()

    # The daemon is unreachable.
    monkeypatch.setenv("PATH", f"{fake_docker.bin}{os.pathsep}{gitbin}")
    fake_docker.daemon_down()
    assert "daemon" in refuse(_swe_suite(tmp_path / "daemon-down")).lower()

    # The image is not present locally: the refusal names docker pull and the image, and the
    # requires check had reached the case's container, whose image was inspected.
    (fake_docker.bin / "daemon-down").unlink()
    err = refuse(_swe_suite(tmp_path / "ghost-image", image="ghost-img"))
    assert "docker pull" in err
    assert "ghost-img" in err
    assert ["image", "inspect", "ghost-img"] in fake_docker.calls()


def test_a_cell_removes_its_containers(bench_repo, tmp_path, monkeypatch, fake_docker):
    """A cell closes every Docker sandbox it made, for the pipeline and for scoring, whether it
    succeeds, fails or raises."""
    _swe_image(fake_docker)
    case = cases.load_case(_swe_suite(tmp_path) / CASE)

    # A solved cell: its pipeline sandbox and its scoring sandbox both start containers.
    live, calls = set(fake_docker.containers()), len(fake_docker.calls())
    record = _run_cell(bench_repo, monkeypatch, case, _cell_plays(), tmp_path / "good")
    assert record["outcome"] == "solved"
    assert set(fake_docker.containers()) - live == set()
    started = [call for call in fake_docker.calls()[calls:] if call[0] == "run" and "-d" in call]
    assert len(started) >= 2                  # one container for the pipeline, one for scoring
    assert any(call[0] == "rm" for call in fake_docker.calls()[calls:])

    # A failed cell: the pipeline's container is still removed.
    live = set(fake_docker.containers())
    record = _run_cell(bench_repo, monkeypatch, case,
                       _cell_plays(verdicts=["CHANGES"]), tmp_path / "changes")
    assert record["outcome"] == "failed"
    assert set(fake_docker.containers()) - live == set()

    # A cell whose scoring raises: the pipeline's container is removed too.
    real_make = S.make

    def make(worktree, cache_dir, **kwargs):
        if f"factory-bench-{CASE}-" in str(worktree):     # the scoring's scratch worktree
            raise RuntimeError("scoring exploded")
        return real_make(worktree, cache_dir, **kwargs)

    monkeypatch.setattr(S, "make", make)
    live = set(fake_docker.containers())
    record = _run_cell(bench_repo, monkeypatch, case, _cell_plays(), tmp_path / "error")
    assert record["outcome"] == "error"
    assert set(fake_docker.containers()) - live == set()


# external-evals-t03: `factory bench prepare --source FILE --month YYYY-MM --out DIR
# [--instances ID…]` turns one month of nebius/SWE-rebench-leaderboard rows into checked
# bench cases, and `factory bench check` runs a prepared case's three checks — template,
# base and gold — with no mutants. The rows below stand in for the dataset: a fake docker
# image whose /testbed is a git checkout of the tiny calc repository, a gold patch that
# fixes calc.add, and a test patch that adds the hidden pytest file plus a data file the
# hidden command leaves out.

MONTH = "2026-03"
CREATED_AT = "2026-03-04T10:11:12Z"
OTHER_MONTH_AT = "2026-02-14T09:08:07Z"
TEST_CMD = "python -m pytest --no-header -rA --tb=line --color=no -p no:cacheprovider"
# A test_cmd that deselects test_factory_issue.py (anything whose nodeid has no `hidden`,
# as the template's one-line test has not) while still running the hidden tests, so only
# the template check can fail for a row that carries it.
IGNORE_CMD = TEST_CMD + " -k hidden"
LONG_INSTANCE = "0b01001001__spectree-64-with-a-very-long-instance-name-abcdefgh"
PROBLEM = ("### calc.add returns the difference\n\n"
           "calc.add(a, b) returns TODO <SUM> a - b; it should return the sum of its "
           "arguments.\n")
HINTS = "Hint: the fix is one line in calc/__init__.py, in add.\n"
# What `git ls-files --cached --others --exclude-standard` lists in an image's /testbed:
# the committed files as the working tree holds them (README dirty), plus the untracked
# note, and not the ignored build artifact.
REBENCH_REPO = {
    ".gitignore": "build/\n__pycache__/\n.pytest_cache/\n",
    "README.md": "the readme as the image's working tree keeps it\n",
    "calc/__init__.py": BASE_CALC,
    "notes/untracked.txt": "an untracked file the image holds\n",
    "tests/test_calc.py": P2P_TEST,
}
# A refused instance, and the words its recorded reason must name.
REFUSALS = {
    "demo__parser-7": ("parser",),
    "demo__noimage-8": ("image", "pull", "docker"),
    "demo__delete-9": ("delet",),
    "demo__rename-10": ("renam",),
    "demo__binary-11": ("binar",),
    "demo__nof2p-12": ("fail", "pass"),
    "demo__ghost-13": ("pull",),
    "demo__notgit-14": ("git", "checkout", "testbed", "repository"),
    "demo__wrongbase-15": ("base_commit", "base commit", "head", "commit"),
    "demo__hasfactory-16": (".factory",),
    "demo__hasplans-17": ("docs/plans", "plan"),
}


def _case_id(instance: str) -> str:
    """The case id prepare derives from an instance id: `rebench-` plus the instance
    lowercased with each run of characters outside [a-z0-9] as one hyphen, trimmed from
    the ends; an id longer than 64 characters keeps its first 55, a hyphen and the first
    8 hex digits of the instance id's sha256."""
    ident = "rebench-" + re.sub(r"[^a-z0-9]+", "-", instance.lower()).strip("-")
    if len(ident) > 64:
        ident = ident[:55] + "-" + hashlib.sha256(instance.encode()).hexdigest()[:8]
    return ident


def _rebench_image(fake_docker, name, *, pullable=False, conda=False, checkout=True,
                   solved=False, strays=()):
    """A fake image whose /testbed is a git checkout (or, without `checkout`, plain
    files): the tiny calc repository committed, then a dirty README, an untracked note
    and an ignored build artifact, so `git ls-files --cached --others
    --exclude-standard` inside it selects exactly what a case's repo must hold, as its
    working tree holds it. Returns (the image, its HEAD commit)."""
    img = fake_docker.image(name, pullable=pullable)
    (img / "PATH").write_text(f"{Path(sys.executable).parent}:{IMAGE_PATH}", encoding="utf-8")
    testbed = img / "testbed"
    testbed.mkdir(parents=True, exist_ok=True)
    for rel, text in {"calc/__init__.py": GOOD_CALC if solved else BASE_CALC,
                      "tests/test_calc.py": P2P_TEST,
                      ".gitignore": "build/\n__pycache__/\n.pytest_cache/\n",
                      "README.md": "the readme as committed\n"}.items():
        (testbed / rel).parent.mkdir(parents=True, exist_ok=True)
        (testbed / rel).write_text(text, encoding="utf-8")
    base = ""
    if checkout:
        git(testbed, "init", "-q", "-b", "main")
        git(testbed, "add", "-A")
        git(testbed, "commit", "-q", "-m", "base")
        base = git(testbed, "rev-parse", "HEAD")
        (testbed / "README.md").write_text(
            "the readme as the image's working tree keeps it\n", encoding="utf-8")
        (testbed / "notes").mkdir(exist_ok=True)
        (testbed / "notes/untracked.txt").write_text(
            "an untracked file the image holds\n", encoding="utf-8")
    (testbed / "build").mkdir(parents=True, exist_ok=True)
    (testbed / "build/artifact.txt").write_text("an ignored file the image holds\n",
                                                encoding="utf-8")
    for stray in strays:
        (testbed / stray).parent.mkdir(parents=True, exist_ok=True)
        (testbed / stray).write_text("a file the repository already has\n", encoding="utf-8")
    if conda:  # SWE-bench's conda environment, which a case's config puts on its PATH
        (img / "opt/miniconda3/envs/testbed/bin").mkdir(parents=True, exist_ok=True)
    return img, base


def _diff(testbed: Path, base: str, mutate, *, staged: bool = False,
          binary: bool = False) -> str:
    """A git diff against the base commit, with `mutate` applied in a scratch clone of
    the image's testbed: `staged` diffs the index (a `git mv` shows its rename), and
    `binary` writes a patch `git apply` needs --binary for."""
    with tempfile.TemporaryDirectory(prefix="rebench-patch-") as scratch:
        work = Path(scratch) / "w"
        git(Path(scratch), "clone", "-q", str(testbed), str(work))
        mutate(work)
        args = ["diff", "--no-color"]
        args += ["--cached", "--find-renames"] if staged else ["--no-renames"]
        args += ["--binary"] if binary else []
        # `git()` strips the diff's trailing newline, which `git apply` calls corrupt.
        out = git(work, *args, base)
        return out + "\n"


def _binary_patch(testbed: Path, base: str) -> str:
    """A patch that binary-patches a file, as `git diff --binary` writes one."""
    def mutate(work: Path):
        (work / "tests/data.bin").write_bytes(b"\x00\x01\x02png")
        git(work, "add", "-N", "tests/data.bin")
    return _diff(testbed, base, mutate, binary=True)


def _patches(testbed: Path, base: str, *, calc=GOOD_CALC) -> tuple[str, str]:
    """(the gold patch, the test patch) against the base: the fix of calc.add, and the
    hidden pytest file plus a data file the hidden command leaves out."""
    gold = _diff(testbed, base, lambda work: (work / "calc/__init__.py").write_text(calc))

    def hidden(work: Path):
        (work / "tests/test_hidden_add.py").write_text(HIDDEN_TEST, encoding="utf-8")
        (work / "tests/fixtures").mkdir(parents=True, exist_ok=True)
        (work / "tests/fixtures/expected.json").write_text('{"sum": true}\n', encoding="utf-8")
        git(work, "add", "-N", "tests/test_hidden_add.py", "tests/fixtures/expected.json")

    return gold, _diff(testbed, base, hidden)


def _row(instance, image, base, *, created_at=CREATED_AT, patch, test_patch,
         fail_to_pass=None, pass_to_pass=None, test_cmd=TEST_CMD,
         log_parser="parse_log_pytest", hints=HINTS, problem=PROBLEM):
    """One nebius/SWE-rebench-leaderboard row, with FAIL_TO_PASS and PASS_TO_PASS as
    lists, or as the JSON-encoded strings the dataset ships."""
    return {
        "instance_id": instance,
        "created_at": created_at,
        "docker_image": image,
        "repo": "demo/calc",
        "base_commit": base,
        "patch": patch,
        "test_patch": test_patch,
        "test_cmd": test_cmd,
        "FAIL_TO_PASS": list(FAIL_TO_PASS) if fail_to_pass is None else fail_to_pass,
        "PASS_TO_PASS": list(PASS_TO_PASS) if pass_to_pass is None else pass_to_pass,
        "problem_statement": problem,
        "hints_text": hints,
        "install_config": {"log_parser": log_parser},
    }


def _good_row(fake_docker, instance, *, created_at=CREATED_AT, calc=GOOD_CALC,
              fail_to_pass=None, pass_to_pass=None, test_cmd=TEST_CMD,
              log_parser="parse_log_pytest", conda=False, pullable=False, checkout=True,
              solved=False, strays=(), patch=None, test_patch=None):
    """A sound row: its image is a git checkout of the base and its patches only add or
    change files. Returns (the row, its image)."""
    image = "swerebench/" + re.sub(r"[^a-z0-9.]+", "-", instance.lower())
    img, base = _rebench_image(fake_docker, image, pullable=pullable, conda=conda,
                               checkout=checkout, solved=solved, strays=strays)
    made_gold = made_hidden = ""
    if patch is None or test_patch is None:
        made_gold, made_hidden = _patches(img / "testbed", base, calc=calc)
    return _row(instance, image, base, created_at=created_at,
                 patch=patch or made_gold, test_patch=test_patch or made_hidden,
                 fail_to_pass=fail_to_pass, pass_to_pass=pass_to_pass,
                 test_cmd=test_cmd, log_parser=log_parser), img


def _source(path: Path, rows, *, as_list: bool = False) -> Path:
    """The leaderboard as prepare reads it: JSONL, or one JSON list."""
    path.write_text(json.dumps(rows, indent=1) if as_list
                    else "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


def _prepare(source, out, month=MONTH, instances=()):
    """The command the contract names: `factory bench prepare --source FILE --month
    YYYY-MM --out DIR [--instances ID…]`."""
    return (["bench", "prepare", "--source", str(source), "--month", month,
              "--out", str(out)]
            + [part for instance in instances for part in ("--instances", instance)])


def _scalars(node):
    """Every string and number in a JSON document, wherever it sits."""
    if isinstance(node, dict):
        for value in node.values():
            yield from _scalars(value)
    elif isinstance(node, list):
        for item in node:
            yield from _scalars(item)
    elif node is not None:
        yield node


def _lists(node):
    """Every list of strings in a JSON document, wherever it sits."""
    if isinstance(node, dict):
        for value in node.values():
            yield from _lists(value)
    elif isinstance(node, list):
        if node and all(isinstance(item, str) for item in node):
            yield list(node)
        for item in node:
            yield from _lists(item)


def _reasons(node):
    """{instance: reason} wherever a JSON document records a refused or dropped
    instance: keyed by the instance with the reason as its value or in a mapping under
    it, or as an object naming both."""
    found = {}

    def note(instance, reason):
        if (isinstance(instance, str) and instance and isinstance(reason, str)
                and reason and instance not in found):
            found[instance] = reason

    def visit(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if isinstance(value, str):
                    note(key, value)
                elif isinstance(value, dict):
                    note(key, value.get("reason"))
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for item in node:
                if isinstance(item, str) and ": " in item:
                    left, right = item.split(": ", 1)
                    note(left.strip(), right.strip())
                elif isinstance(item, list) and len(item) == 2 \
                        and all(isinstance(side, str) for side in item):
                    note(item[0], item[1])
                elif isinstance(item, dict):
                    note(next((item[key] for key in ("instance", "instance_id", "id")
                               if key in item), None),
                         next((item[key] for key in ("reason", "why") if key in item),
                              None))
                    visit(item)
    visit(node)
    return found


def _manifest_entries(manifest) -> dict:
    """{case id: entry} from a suite.yaml: keyed at the top level, or under `cases`."""
    entries = {}
    if isinstance(manifest, dict):
        nested = manifest.get("cases")
        if isinstance(nested, dict):
            entries.update(nested)
        elif isinstance(nested, list):
            for item in nested:
                if isinstance(item, dict):
                    ident = item.get("id") or item.get("case") or item.get("name")
                    if isinstance(ident, str):
                        entries[ident] = item
        for key, value in manifest.items():
            if key != "cases" and isinstance(value, dict):
                entries.setdefault(key, value)
    return entries


def _snapshot(root: Path) -> dict[str, bytes]:
    """Every file under a directory: its path holds its bytes."""
    return {path.relative_to(root).as_posix(): path.read_bytes()
            for path in sorted(root.rglob("*")) if path.is_file()}


def _hand_case(suite: Path, ident: str, *, repo_calc=BASE_CALC, solution=GOOD_CALC,
                verify=None) -> Path:
    """A hand-built swe-rebench case in `suite/ident`, in the shape t02 pins, with a
    chosen repository, solution and contract verification, for the `factory bench
    check` tests."""
    case = Path(suite) / ident
    for rel, text in {"repo/calc/__init__.py": repo_calc,
                      "repo/tests/test_calc.py": P2P_TEST,
                      "hidden/tests/test_hidden_add.py": HIDDEN_TEST,
                      "solution/calc/__init__.py": solution}.items():
        (case / rel).parent.mkdir(parents=True, exist_ok=True)
        (case / rel).write_text(text, encoding="utf-8")
    data = {
        "title": f"{ident}: make calc.add sum its arguments",
        "kind": "swe-rebench",
        "requires": ["python3"],
        "swe_rebench": {"instance": INSTANCE, "image": IMAGE, "created_at": CREATED_AT,
                        "fail_to_pass": list(FAIL_TO_PASS), "pass_to_pass": list(PASS_TO_PASS)},
        "config": {
            "test_paths": ["tests/**"], "unit_tests": [], "dependency_sources": [],
            # The case's config carries the interpreter's bin dir, as t02's does, so
            # python3 and pytest resolve inside the container.
            "sandbox": {"image": IMAGE, "path": [str(Path(sys.executable).parent)]},
        },
        "contract": {"id": f"{ident}-t01", "goal": "calc.add returns the sum of its arguments",
                     "spec_refs": [], "depends_on": [], "non_goals": [],
                     "acceptance": ["calc.add(2, 3) == 5"],
                     "verification": [verify or VERIFY_CMD], "risk": "low"},
        "hidden": [HIDDEN_CMD],
    }
    (case / "case.yaml").write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return case


def test_the_fake_docker_pulls_and_inspects_the_rebench_fixture_images(tmp_path, fake_docker):
    """The rebench fixtures stand alone, without `factory bench prepare`: the fake
    docker answers `docker pull` from a registry, reports an image's PATH and Size on
    inspect, and runs a command inside the image's /testbed; the fixture image is a git
    checkout whose `git ls-files --cached --others --exclude-standard` selects the files
    a case's repo must hold; and the fixtures' patches are diffs that only add or change
    files, and apply."""
    img, base = _rebench_image(fake_docker, "swerebench/selfcheck", pullable=True)
    docker = fake_docker.docker()
    assert not (fake_docker.images / "swerebench/selfcheck").is_dir(), \
        "a pullable image is not present until pulled"
    assert subprocess.run([docker, "image", "inspect", "swerebench/selfcheck"],
                          capture_output=True).returncode == 1, "inspect fails before the pull"
    assert subprocess.run([docker, "pull", "swerebench/selfcheck"],
                          capture_output=True).returncode == 0, "the registry holds the image"
    assert subprocess.run([docker, "pull", "swerebench/ghost"],
                          capture_output=True).returncode == 1, "the registry lacks this one"
    assert any(call[:1] == ["pull"] for call in fake_docker.calls())
    data = json.loads(subprocess.run([docker, "image", "inspect", "swerebench/selfcheck"],
                                     capture_output=True, text=True).stdout)[0]
    assert str(Path(sys.executable).parent) in data["Config"]["Env"][0], "the image's PATH"
    assert data["Size"] > 0

    # A command run in the image answers from its /testbed, the checkout the rows name.
    head = subprocess.run([docker, "run", "--rm", "swerebench/selfcheck", "git", "-C",
                           "/testbed", "rev-parse", "HEAD"], capture_output=True, text=True)
    assert head.returncode == 0 and head.stdout.strip() == base
    listed = subprocess.run([docker, "run", "--rm", "swerebench/selfcheck", "git", "-C",
                              "/testbed", "ls-files", "--cached", "--others",
                              "--exclude-standard"], capture_output=True, text=True)
    assert listed.returncode == 0
    assert set(listed.stdout.split()) == set(REBENCH_REPO), \
        "the dirty and untracked files are listed; the ignored artifact is not"

    gold, hidden = _patches(img / "testbed", base)
    assert "new file mode 100644" in hidden
    for patch in (gold, hidden):
        assert "deleted file mode" not in patch, "the fixtures never delete"
        assert "rename from" not in patch, "the fixtures never rename"
        assert "GIT binary patch" not in patch, "the fixtures never binary-patch"
    with tempfile.TemporaryDirectory(prefix="rebench-apply-") as scratch:
        clone = Path(scratch) / "w"
        git(Path(scratch), "clone", "-q", str(img / "testbed"), str(clone))
        for name, patch in (("gold", gold), ("hidden", hidden)):
            held = Path(scratch) / f"{name}.patch"
            held.write_text(patch, encoding="utf-8")
            git(clone, "apply", "--check", str(held))

    row = _row("demo__calc-64", "swerebench/selfcheck", base, patch=gold, test_patch=hidden)
    source = _source(tmp_path / "selfcheck.jsonl", [row])
    assert json.loads(source.read_text(encoding="utf-8").splitlines()[0])["instance_id"] \
        == "demo__calc-64"
    assert _case_id("demo__calc-64") == "rebench-demo-calc-64"
    assert _case_id("demo.Mars_Rover/128") == "rebench-demo-mars-rover-128"


def test_prepare_builds_every_task_of_the_month(tmp_path, fake_docker):
    """prepare builds a case for every row of the month, from a JSONL source, and for
    exactly the given instances from a JSON list source — pulling an image that is not
    present locally, and building none for a row of another month. FAIL_TO_PASS and
    PASS_TO_PASS arrive as lists or as JSON-encoded strings, and a case's id is
    `rebench-` plus the slug of its instance id."""
    row_a, _ = _good_row(fake_docker, "0b01001001__calc-64", conda=True)
    row_b, _ = _good_row(fake_docker, "demo.Mars_Rover/128", pullable=True)
    row_c, _ = _good_row(fake_docker, LONG_INSTANCE, fail_to_pass=json.dumps(FAIL_TO_PASS),
                         pass_to_pass=json.dumps(PASS_TO_PASS))
    row_d, _ = _good_row(fake_docker, "demo__calc-february", created_at=OTHER_MONTH_AT)
    rows = [row_a, row_b, row_c, row_d]
    ids = {instance: _case_id(instance) for instance in
           ("0b01001001__calc-64", "demo.Mars_Rover/128", LONG_INSTANCE)}

    source = _source(tmp_path / "leaderboard.jsonl", rows)
    out = tmp_path / "suite"
    assert main(_prepare(source, out)) == 0
    assert sorted(path.name for path in out.iterdir()
                   if (path / "case.yaml").is_file()) == sorted(ids.values())
    assert not (out / _case_id("demo__calc-february")).exists(), "another month's row"
    for instance, ident in ids.items():
        case = cases.load_case(out / ident)
        assert case.kind == "swe-rebench"
        assert case.swe_rebench.instance == instance
        assert case.swe_rebench.created_at == CREATED_AT
        assert case.swe_rebench.fail_to_pass == tuple(FAIL_TO_PASS)
        assert case.swe_rebench.pass_to_pass == tuple(PASS_TO_PASS)
        assert case.swe_rebench.image == next(row["docker_image"] for row in rows
                                              if row["instance_id"] == instance)
    # The conda environment the image carries is the case's PATH; an image without it
    # leaves the case's PATH empty.
    assert cases.load_case(out / ids["0b01001001__calc-64"]).cfg.sandbox.path \
        == ("/opt/miniconda3/envs/testbed/bin",)
    assert cases.load_case(out / ids[LONG_INSTANCE]).cfg.sandbox.path == ()

    # prepare pulls an image that is not present locally.
    assert any(call[:1] == ["pull"] and row_b["docker_image"] in call
               for call in fake_docker.calls()), "the registry-only image is pulled"

    # prepare.json: the source's sha256, the month, the month's rows, the ids written.
    recorded = json.loads((out / "prepare.json").read_text(encoding="utf-8"))
    flat = list(_scalars(recorded))
    assert hashlib.sha256(source.read_bytes()).hexdigest() in flat
    assert MONTH in flat
    assert len(ids) in flat, "the number of rows in the month"
    assert any(set(entry) == set(ids.values()) for entry in _lists(recorded)), \
        "the ids of the cases written"
    assert not any("demo__calc-february" in str(value) for value in flat), \
        "a row of another month is neither written nor recorded"
    size = sum(json.loads(subprocess.run(
        [fake_docker.docker(), "image", "inspect", row["docker_image"]],
        capture_output=True, text=True).stdout)[0]["Size"] for row in rows[:len(ids)])
    assert size in flat, "the total size of the cases' images"

    # A JSON list source, with --instances selecting exactly the given instances.
    picked = tmp_path / "picked"
    listed = _source(tmp_path / "leaderboard.json", rows, as_list=True)
    assert main(_prepare(listed, picked, instances=list(ids)[:2])) == 0
    assert sorted(path.name for path in picked.iterdir()
                   if (path / "case.yaml").is_file()) == sorted(list(ids.values())[:2])


def test_prepare_refuses_unusable_rows_with_reasons(tmp_path, fake_docker):
    """A row is refused, with its reason recorded and no case written, when its
    install_config's log_parser is not parse_log_pytest, it has no docker_image, its
    patch or test_patch deletes, renames or binary-patches a file, its FAIL_TO_PASS is
    empty, its image can't be pulled, its image's /testbed isn't a git checkout whose
    HEAD is the row's base_commit, or the repository already has .factory/ or
    docs/plans/. The sound rows of the month are still built."""
    good, _ = _good_row(fake_docker, "demo__calc-64")
    rows = [good]

    row, _ = _good_row(fake_docker, "demo__parser-7", log_parser="parse_log_go")
    rows.append(row)                                                   # not parse_log_pytest
    row, _ = _good_row(fake_docker, "demo__noimage-8")
    row["docker_image"] = ""
    rows.append(row)                                                   # no docker_image
    row, img = _good_row(fake_docker, "demo__delete-9")
    row["patch"] = _diff(img / "testbed", row["base_commit"],
                         lambda work: (work / "calc/__init__.py").unlink())
    rows.append(row)                                                   # the patch deletes
    row, img = _good_row(fake_docker, "demo__rename-10")
    row["test_patch"] = _diff(img / "testbed", row["base_commit"],
                              lambda work: git(work, "mv", "tests/test_calc.py",
                                                "tests/test_calc_moved.py"), staged=True)
    rows.append(row)                                                   # the test patch renames
    row, img = _good_row(fake_docker, "demo__binary-11")
    row["test_patch"] = _binary_patch(img / "testbed", row["base_commit"])
    rows.append(row)                                                   # it binary-patches
    row, _ = _good_row(fake_docker, "demo__nof2p-12", fail_to_pass=[])
    rows.append(row)                                                   # FAIL_TO_PASS is empty
    rows.append(_row("demo__ghost-13", "swerebench/ghost", good["base_commit"],
                     patch=good["patch"], test_patch=good["test_patch"]))
    row, _ = _good_row(fake_docker, "demo__notgit-14", checkout=False,
                       patch=good["patch"], test_patch=good["test_patch"])
    row["base_commit"] = "0" * 40
    rows.append(row)                                                   # /testbed is no checkout
    row, _ = _good_row(fake_docker, "demo__wrongbase-15")
    row["base_commit"] = "a" * 40
    rows.append(row)                                                   # HEAD is not base_commit
    row, _ = _good_row(fake_docker, "demo__hasfactory-16", strays=(".factory/config.yaml",))
    rows.append(row)                                                   # the repo has .factory/
    row, _ = _good_row(fake_docker, "demo__hasplans-17", strays=("docs/plans/keep.md",))
    rows.append(row)                                                   # the repo has docs/plans/

    source = _source(tmp_path / "rows.jsonl", rows)
    out = tmp_path / "suite"
    assert main(_prepare(source, out)) in (0, 1)
    assert sorted(path.name for path in out.iterdir()
                   if (path / "case.yaml").is_file()) == [_case_id("demo__calc-64")], \
        "only the sound row becomes a case"
    recorded = json.loads((out / "prepare.json").read_text(encoding="utf-8"))
    reasons = _reasons(recorded)
    for instance, keywords in REFUSALS.items():
        reason = reasons.get(instance) or reasons.get(_case_id(instance), "")
        assert reason, f"{instance} is recorded with its reason"
        assert any(word in reason.lower() for word in keywords), \
            f"{instance}: {reason!r} names none of {keywords}"
        assert not (out / _case_id(instance)).exists(), f"no case is written for {instance}"
    assert any(call[:1] == ["pull"] and "swerebench/ghost" in call
               for call in fake_docker.calls()), "prepare pulled at the missing image"
    flat = list(_scalars(recorded))
    assert len(rows) in flat, "every row is one of the month's"
    assert hashlib.sha256(source.read_bytes()).hexdigest() in flat


def test_a_prepared_case_hides_the_fix_and_its_tests(tmp_path, fake_docker):
    """A case's repo holds the files `git ls-files --cached --others
    --exclude-standard` lists in the image's /testbed, as its working tree has them —
    nothing of the row's patch or test_patch, and none of its hints_text, under repo/ —
    with .factory holding the issue verbatim and the guidance; hidden/ and solution/
    hold the files its patches add or change, as applying them leaves them; and case.yaml
    carries the kind, the swe_rebench mapping from the row, the contract and config the
    plan's case section gives, and one hidden command."""
    instance = "0b01001001__calc-64"
    row, _ = _good_row(fake_docker, instance)
    source = _source(tmp_path / "rows.jsonl", [row])
    out = tmp_path / "suite"
    assert main(_prepare(source, out)) == 0
    ident = _case_id(instance)
    case = cases.load_case(out / ident)

    held = {path.relative_to(case.repo_dir).as_posix():
            path.read_text(encoding="utf-8")
            for path in case.repo_dir.rglob("*")
            if path.is_file() and path.relative_to(case.repo_dir).parts[0] != ".factory"}
    assert held == REBENCH_REPO, "repo/ is the image's working tree, and no more"
    assert not (case.repo_dir / ".git").exists()
    for path in case.repo_dir.rglob("*"):
        if path.is_file():
            text = path.read_text(encoding="utf-8")
            assert GOOD_CALC not in text, f"the fix is not under repo/ ({path})"
            assert "test_add_sums" not in text, f"the hidden tests are not under repo/ ({path})"
            assert HINTS not in text, f"the hints are not under repo/ ({path})"
    assert (case.repo_dir / ".factory/issue.md").read_text(encoding="utf-8") == PROBLEM
    guidance = (case.repo_dir / ".factory/guidance.md").read_text(encoding="utf-8")
    assert "/testbed" in guidance and "test_factory_issue.py" in guidance
    assert "installed and offline" in guidance

    assert {path.relative_to(case.hidden_dir).as_posix()
            for path in case.hidden_dir.rglob("*") if path.is_file()} == \
        {"tests/test_hidden_add.py", "tests/fixtures/expected.json"}
    assert (case.hidden_dir / "tests/test_hidden_add.py").read_text(encoding="utf-8") == HIDDEN_TEST
    assert {path.relative_to(case.solution_dir).as_posix()
            for path in case.solution_dir.rglob("*") if path.is_file()} == {"calc/__init__.py"}
    assert (case.solution_dir / "calc/__init__.py").read_text(encoding="utf-8") == GOOD_CALC

    raw = yaml.safe_load((case.dir / "case.yaml").read_text(encoding="utf-8"))
    assert raw["title"] == f"0b01001001/calc: {instance}"
    assert raw["requires"] == []
    assert raw["kind"] == "swe-rebench"
    assert raw["swe_rebench"] == {"instance": instance, "image": row["docker_image"],
                                  "created_at": CREATED_AT,
                                  "fail_to_pass": list(FAIL_TO_PASS),
                                  "pass_to_pass": list(PASS_TO_PASS)}
    assert case.config["test_paths"] == ["test_factory_issue.py"]
    assert case.config["unit_tests"] == []
    assert case.config["dependency_sources"] == []
    assert case.config["guidance"] == [".factory/guidance.md"]
    assert case.cfg.sandbox.image == row["docker_image"]
    assert case.cfg.sandbox.mount == "/testbed"
    assert case.cfg.sandbox.path == ()
    assert case.contract.id == f"{ident}-t01"
    assert "issue.md" in case.contract.goal
    assert case.contract.spec_refs == (".factory/issue.md",)
    assert case.contract.depends_on == ()
    assert case.contract.non_goals == (
        "Changing behaviour the issue doesn't ask to change",
        "Editing or deleting existing tests to make them pass",
    )
    assert case.contract.acceptance == (
        "The behaviour .factory/issue.md asks for is implemented",
        "test_factory_issue.py has a test that fails on the base commit and passes with the change",
        "Existing tests of the code you changed still pass",
    )
    assert case.contract.goal == (
        f"Make the change .factory/issue.md asks for in 0b01001001/calc, with a test that shows it"
    )
    assert case.contract.verification == (TEST_CMD + " test_factory_issue.py",)
    assert case.contract.risk == "medium"
    assert case.hidden == (TEST_CMD + " tests/test_hidden_add.py",)


def test_the_hidden_command_runs_the_test_patch_files(tmp_path, fake_docker):
    """A case's one hidden command is the row's test_cmd followed by the paths its test
    patch adds or changes, leaving out the data files; running it over the base runs the
    test patch's tests."""
    row, _ = _good_row(fake_docker, "demo__calc-64")
    source = _source(tmp_path / "rows.jsonl", [row])
    out = tmp_path / "suite"
    assert main(_prepare(source, out)) == 0
    case = cases.load_case(out / _case_id("demo__calc-64"))
    assert case.hidden == (TEST_CMD + " tests/test_hidden_add.py",)
    assert "expected.json" not in case.hidden[0], "the data file is left out"

    repo = tmp_path / "materialized"
    sha = cases.materialize(case, repo)
    score = cases.score_hidden(case, repo, sha, lambda worktree: S.make(
        worktree, tmp_path / "cache", cfg=case.cfg.sandbox))
    [ran] = score.commands
    assert ran.cmd == case.hidden[0]
    assert ran.outcome == "fail", "the base fails the hidden tests"
    assert "tests/test_hidden_add.py::test_add_sums" in ran.output
    assert "tests/test_hidden_add.py::test_add_zero" in ran.output


def test_a_case_whose_gold_patch_fails_is_dropped(tmp_path, fake_docker):
    """Every written case is checked: one whose gold patch doesn't resolve in the sandbox
    is removed and recorded with the reason `check: ` and the check's name, as is one
    whose base is already solved, while the sound rows of the month are kept."""
    good, _ = _good_row(fake_docker, "demo__calc-64")
    broken, _ = _good_row(fake_docker, "demo__brokenfix-77", calc=BAD_CALC)
    solved, img = _good_row(fake_docker, "demo__alreadysolved-99", solved=True)
    solved["patch"] = _diff(img / "testbed", solved["base_commit"],
                            lambda work: (work / "README.md").write_text(
                                "the readme as committed\n\nwith a longer line\n"))
    rows = [good, broken, solved]
    source = _source(tmp_path / "rows.jsonl", rows)
    out = tmp_path / "suite"
    assert main(_prepare(source, out)) in (0, 1)
    assert sorted(path.name for path in out.iterdir()
                   if (path / "case.yaml").is_file()) == [_case_id("demo__calc-64")]
    reasons = _reasons(json.loads((out / "prepare.json").read_text(encoding="utf-8")))
    for instance, check in (("demo__brokenfix-77", "gold"), ("demo__alreadysolved-99", "base")):
        reason = reasons.get(instance, "")
        assert "check" in reason, f"{instance} is dropped with a check reason"
        assert check in reason.lower(), f"{instance}: {reason!r} names the {check} check"
        assert not (out / _case_id(instance)).exists()


def test_a_case_whose_template_counts_no_tests_is_dropped(tmp_path, fake_docker):
    """A case whose contract verification collects no test is removed with the reason
    `check: ` and the check's name; its sound neighbours of the month are kept."""
    good, _ = _good_row(fake_docker, "demo__calc-64")
    ignored, _ = _good_row(fake_docker, "demo__ignore-88", test_cmd=IGNORE_CMD)
    source = _source(tmp_path / "rows.jsonl", [good, ignored])
    out = tmp_path / "suite"
    assert main(_prepare(source, out)) in (0, 1)
    assert sorted(path.name for path in out.iterdir()
                   if (path / "case.yaml").is_file()) == [_case_id("demo__calc-64")]
    reason = _reasons(json.loads((out / "prepare.json").read_text(encoding="utf-8"))) \
        .get("demo__ignore-88", "")
    assert "check" in reason and "template" in reason.lower()
    assert not (out / _case_id("demo__ignore-88")).exists()


def test_bench_check_runs_the_swe_rebench_checks(tmp_path, fake_docker, capsys):
    """`factory bench check` on swe-rebench cases runs the case's three checks —
    template, base and gold — with no mutants: a sound case prints its ok line and the
    broken ones print `CASE: broken` with the reason naming the failed check, the exit
    code is 1 when any case is broken, and --json prints the same per case."""
    fake_docker.image(IMAGE, files={"tmp/keep": ""})
    suite = tmp_path / "hand"
    _hand_case(suite, "checked-sound")
    _hand_case(suite, "checked-gold", solution=BAD_CALC)
    _hand_case(suite, "checked-base", repo_calc=GOOD_CALC, solution=GOOD_CALC)
    _hand_case(suite, "checked-template", verify=IGNORE_CMD + " test_factory_issue.py")

    capsys.readouterr()
    assert main(["bench", "check", "--cases", str(suite), "--mutants", "5"]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert any(line.startswith("checked-sound: ok") for line in lines)
    for ident, check in (("checked-gold", "gold"), ("checked-base", "base"),
                         ("checked-template", "template")):
        line = next((line for line in lines if line.startswith(f"{ident}: broken")), None)
        assert line is not None, f"{ident} prints a broken line"
        reason = line[len(ident):].lower()
        assert "check" in reason and check in reason, \
            f"{ident}: {line!r} names the {check} check"

    capsys.readouterr()
    assert main(["bench", "check", "--cases", str(suite), "--json"]) == 1
    records = json.loads(capsys.readouterr().out)["cases"]
    by_case = {record.get("case"): record for record in records}
    assert by_case.get("checked-sound", {}).get("verdict") == "ok"
    for ident, check in (("checked-gold", "gold"), ("checked-base", "base"),
                         ("checked-template", "template")):
        record = by_case.get(ident, {})
        assert record.get("verdict") == "broken"
        reason = str(record.get("reason", "")).lower()
        assert "check" in reason and check in reason, \
            f"{ident}'s record names the {check} check"


def test_prepare_again_changes_nothing(tmp_path, fake_docker):
    """Running prepare again with the same arguments keeps the existing cases and
    changes no file; an image already present locally is never pulled."""
    row, _ = _good_row(fake_docker, "demo__calc-64")
    february, _ = _good_row(fake_docker, "demo__calc-february", created_at=OTHER_MONTH_AT)
    source = _source(tmp_path / "rows.jsonl", [row, february])
    out = tmp_path / "suite"
    assert main(_prepare(source, out)) == 0
    assert not [call for call in fake_docker.calls() if call[:1] == ["pull"]], \
        "the image is present locally: prepare does not pull"
    ident = _case_id("demo__calc-64")
    assert (out / ident / "case.yaml").is_file()
    before = _snapshot(out)

    assert main(_prepare(source, out)) == 0
    assert _snapshot(out) == before, "the second run changes no file"
    assert (out / ident / "case.yaml").is_file(), "the existing case is kept"
    assert not (out / _case_id("demo__calc-february")).exists()
    assert not [call for call in fake_docker.calls() if call[:1] == ["pull"]], \
        "no pull on either run: the image is present locally"


def test_prepared_cases_are_holdout_in_the_suite_manifest(tmp_path, fake_docker):
    """prepare writes suite.yaml in the format `bench mine` writes: every case's split
    is `holdout` — including a case the mine rule would call dev — with its kind, a
    source naming the swe-rebench benchmark with the instance and the image, the row's
    created_at as its date, and the case's check result; and the bench reads the split
    back."""
    row_a, _ = _good_row(fake_docker, "demo__alpha-1")
    row_b, _ = _good_row(fake_docker, LONG_INSTANCE)
    source = _source(tmp_path / "rows.jsonl", [row_a, row_b])
    out = tmp_path / "suite"
    assert main(_prepare(source, out)) == 0
    rows = {"demo__alpha-1": row_a, LONG_INSTANCE: row_b}
    ids = sorted(_case_id(instance) for instance in rows)
    assert sorted(path.name for path in out.iterdir()
                   if (path / "case.yaml").is_file()) == ids

    entries = _manifest_entries(yaml.safe_load((out / "suite.yaml").read_text(encoding="utf-8")))
    ruled = {ident: ("dev" if hashlib.sha256(ident.encode()).digest()[0] < 77 else "holdout")
             for ident in ids}
    # mine._split assigns low hashes to holdout and all other hashes to dev.
    ruled = {ident: ("holdout" if hashlib.sha256(ident.encode()).digest()[0] < 77 else "dev")
             for ident in ids}
    assert "dev" in ruled.values(), "one of these cases the mine rule would call dev"
    for ident in ids:
        entry = entries.get(ident)
        assert isinstance(entry, dict), f"{ident} has a suite.yaml entry"
        assert entry.get("split") == "holdout"
        assert entry.get("merged_at") == CREATED_AT
        flat = [str(value) for value in _scalars(entry)]
        assert "dev" not in flat
        assert "swe-rebench" in flat, "the kind and the benchmark"
        assert any(row["instance_id"] in flat for row in rows.values())
        assert any(row["docker_image"] in flat for row in rows.values())
        assert any(value.startswith(CREATED_AT[:10]) for value in flat), \
            "the row's created_at is the entry's date"
        assert "ok" in flat, "the case's check result"
        assert cases.case_split(cases.load_case(out / ident)) == "holdout"


def test_prepare_preserves_repository_modes_and_symlinks(tmp_path, fake_docker):
    row, image = _good_row(fake_docker, "demo__archive-1")
    script = image / "testbed/run.sh"
    script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    script.chmod(0o755)
    (image / "testbed/calc-link").symlink_to("calc/__init__.py")
    source = _source(tmp_path / "rows.jsonl", [row])
    out = tmp_path / "suite"
    assert main(_prepare(source, out)) == 0

    repo = out / _case_id(row["instance_id"]) / "repo"
    assert (repo / "run.sh").stat().st_mode & 0o111
    assert (repo / "calc-link").is_symlink()
    assert os.readlink(repo / "calc-link") == "calc/__init__.py"


def test_prepare_retries_rows_refused_by_a_transient_image_failure(
        tmp_path, fake_docker, monkeypatch):
    import factory.bench.prepare as prepare_module

    row, _ = _good_row(fake_docker, "demo__retry-1")
    source = _source(tmp_path / "rows.jsonl", [row])
    out = tmp_path / "suite"
    ensure_image = prepare_module._ensure_image
    attempts = []

    def flaky_image(image):
        attempts.append(image)
        if len(attempts) == 1:
            raise prepare_module.RowError("temporary docker pull failure")
        return ensure_image(image)

    monkeypatch.setattr(prepare_module, "_ensure_image", flaky_image)
    assert main(_prepare(source, out)) == 1
    assert json.loads((out / "prepare.json").read_text(encoding="utf-8"))["refused"]
    assert main(_prepare(source, out)) == 0
    assert len(attempts) == 2
    assert (out / _case_id(row["instance_id"]) / "case.yaml").is_file()


# external-evals-t04: `factory bench report` gives a run's SWE-rebench resolved rate over
# every task it ran, as the leaderboard counts it: for each variant with swe-rebench cells it
# prints `swe-rebench resolved k/n (P%) [LO–HI]` — k is the variant's solved cells and n is
# every swe-rebench cell of the variant, so failed, false_pass, regressed, tampered, stopped,
# error and skipped cells count as unresolved — with the interval of evals' case-clustered
# bootstrap (stats.SEED, stats.BOOTSTRAP) taken over every cell, the variant's false passes,
# regressions, and its cost and minutes per task. When the run's cases directory holds a
# prepare.json, the report also prints the month, the rows in the month, the instances prepare
# refused or dropped counted by reason, and k over the rows in the month, and `--json` carries
# the same under a `swe_rebench` key. `factory bench export RUN --out FILE [--variant ID]`
# writes one JSONL line per swe-rebench case of the run — instance_id, model_name_or_path as
# `factory-` + the variant id, and model_patch as the first repeat's patch.diff or the empty
# string when that cell did not end verified — and refuses a run with no swe-rebench cells,
# and a run of more than one variant without --variant, with the reason.
#
# The runs of the report and export tests are hand-written results.json fixtures in the shape
# t02 pins (test_bench._write_run), which today's report already reads; the month test
# prepares and runs a real month — the run whose report the task is about.


def _swe_case(instance):
    """A results.json case record of a swe-rebench case, as a run records it: the kind, the
    instance and the image id the report and the export read."""
    return {"kind": "swe-rebench", "base": None, "fixture_sha": "f" * 64,
            "instance": instance, "image_id": "0" * 12}


def _swe_cell(variant, case, *, outcome, repeat=1, cost=0.24, seconds=72.0, directory=None):
    """A results.json cell record of a swe-rebench case, in the directory a run gives a cell
    that ended verified and holds a patch.diff."""
    cell = _cell(variant, case, outcome=outcome, repeat=repeat, cost=cost,
                 seconds=seconds, directory=directory)
    cell["swe_rebench"] = {"fail_to_pass": len(FAIL_TO_PASS), "pass_to_pass": len(PASS_TO_PASS)}
    return cell


# The strict variant's fourteen swe-rebench cells below: five solved, two false passes, two
# regressions, then one tampered, one failed, one stopped, one errored and one skipped cell —
# every outcome a swe-rebench cell can end in.
EVERY_OUTCOME = ("solved", "solved", "solved", "solved", "solved",
                 "false_pass", "false_pass", "regressed", "regressed",
                 "tampered", "failed", "stopped", "error", "skipped")


def _every_outcome_run(home, run_id="20261201-120000"):
    """A bench run over fourteen swe-rebench cases and one feature case, two variants: the
    strict variant's swe-rebench cells cover every outcome, and the lean variant solves one
    swe-rebench task, skips the other thirteen and solves the feature case. Every cell costs
    $0.24 and takes 1.2 minutes, so any per-task mean comes to the same figure. Returns (the
    run directory, {variant: its swe-rebench cells, in case order})."""
    instances = [f"demo__calc-{number:02d}" for number in range(1, len(EVERY_OUTCOME) + 1)]
    swe = sorted(f"rebench-c{number:02d}" for number in range(1, len(EVERY_OUTCOME) + 1))
    cases = {case: _swe_case(instance) for case, instance in zip(swe, instances)}
    cases["adder"] = {"kind": "feature", "fixture_sha": "e" * 64}
    strict = [_swe_cell("strict", case, outcome=outcome)
              for case, outcome in zip(swe, EVERY_OUTCOME)]
    lean = ([_swe_cell("lean", swe[0], outcome="solved")]
            + [_swe_cell("lean", case, outcome="skipped") for case in swe[1:]])
    cells = strict + [_cell("strict", "adder")] + lean + [_cell("lean", "adder")]
    run_dir = _write_run(home, run_id, cases, {"strict": _steps(), "lean": _steps()}, cells)
    return run_dir, {"strict": strict, "lean": lean}


def _degenerate_run(home, run_id="20261201-130000"):
    """A bench run of one variant over two swe-rebench cases, one solved and one skipped:
    the resolved rate is 1/2 however the cells are pooled, and a case-clustered bootstrap
    that counts every cell must span the whole [0–100] — a drawn case can come out either —
    where one that counts only eligible cells would print [100–100]."""
    cases = {"rebench-one": _swe_case("demo__one-1"), "rebench-two": _swe_case("demo__two-2")}
    cells = [_swe_cell("solo", "rebench-one", outcome="solved"),
             _swe_cell("solo", "rebench-two", outcome="skipped", cost=0.0, seconds=0.0)]
    return _write_run(home, run_id, cases, {"solo": _steps()}, cells)


def _percentile(values, share):
    """The share-quantile of `values`, as the bootstrap's interval takes it."""
    ordered = sorted(values)
    position = (len(ordered) - 1) * share
    lower, upper = math.floor(position), math.ceil(position)
    if lower == upper:
        return ordered[lower]
    between = position - lower
    return ordered[lower] * (1 - between) + ordered[upper] * between


def _resolved_interval(cells):
    """The 95% interval of the resolved rate: evals' case-clustered bootstrap —
    stats.BOOTSTRAP resamples from stats.SEED, each case drawn whole, then its cells within
    it — with every cell counted, so a case whose cells never ended solved is drawn at zero.
    Returns (low, high) as shares of the cells."""
    grouped = {}
    for cell in cells:
        grouped.setdefault(cell["case"], []).append(cell)
    clusters = [grouped[case] for case in sorted(grouped)]
    rng = random.Random(stats.SEED)
    samples = []
    for _ in range(stats.BOOTSTRAP if clusters else 0):
        shares = []
        for _ in clusters:
            drawn = clusters[rng.randrange(len(clusters))]
            picks = [drawn[rng.randrange(len(drawn))] for _ in drawn]
            shares.append(sum(cell["outcome"] == "solved" for cell in picks) / len(picks))
        samples.append(sum(shares) / len(shares))
    return _percentile(samples, 0.025), _percentile(samples, 0.975)


def _interval_text(bounds):
    """The interval as the report prints a share's bounds: whole percents, en-dashed."""
    low, high = bounds
    return f"[{100 * low:.0f}–{100 * high:.0f}]"


def _swe_lines(out):
    """The report's swe-rebench resolved lines, in print order."""
    return [line for line in out.splitlines()
            if "swe-rebench" in line and "resolved" in line]


def _block(out, resolved_line):
    """One variant's swe-rebench section: its resolved line through the next variant's (or
    three further lines — the block of resolved, month and false passes the plan sketches)."""
    lines = out.splitlines()
    start = lines.index(resolved_line)
    end = next((number for number, line in enumerate(lines) if number > start
                and "swe-rebench" in line and "resolved" in line), None)
    return lines[start:end if end is not None else start + 4]


def _labelled(text, label, count):
    """The report counts `count` instances for `label`: the two sit side by side, whatever
    the order, the form the label takes and how long a reason runs between them."""
    words = r"[ _-]?".join(re.escape(word) for word in label.split())
    number = re.escape(str(count))
    return bool(re.search(rf"{words}[a-z]{{0,4}}[^\d\n]{{0,60}}{number}\b", text)
                or re.search(rf"\b{number}[^\d\n]{{0,60}}{words}[a-z]{{0,4}}", text))


def _numbers(node):
    """Every number in a JSON value, wherever it sits."""
    if isinstance(node, bool):
        return
    if isinstance(node, (int, float)):
        yield float(node)
    elif isinstance(node, dict):
        for value in node.values():
            yield from _numbers(value)
    elif isinstance(node, list):
        for item in node:
            yield from _numbers(item)


def _numbered_keys(node):
    """(key, number) for every number in a JSON value, with the key it sits under."""
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(value, bool):
                continue
            if isinstance(value, (int, float)):
                yield str(key), float(value)
            else:
                yield from _numbered_keys(value)
    elif isinstance(node, list):
        for item in node:
            yield from _numbered_keys(item)


def _near(number, value):
    """A number equals `value`, or its percentage however rounded to whole points."""
    return (math.isclose(number, value, rel_tol=1e-6, abs_tol=1e-9)
            or abs(number - 100 * value) <= 0.51)


def _carries(node, value, *, percents=True):
    """A JSON value carries `value` — or its percentage — as one of its numbers."""
    return any(math.isclose(number, value, rel_tol=1e-6, abs_tol=1e-9)
               or percents and _near(number, value) for number in _numbers(node))


def _carries_bounds(node, low, high):
    """A JSON value carries an interval's two bounds — as numbers, fractions or percentages
    however rounded, or inside one string."""
    if any(isinstance(value, str) and f"{100 * low:.0f}" in value
           and f"{100 * high:.0f}" in value for value in _scalars(node)):
        return True
    numbers = list(_numbers(node))
    return (any(_near(number, low) for number in numbers)
            and any(_near(number, high) for number in numbers))


def _carries_under(node, word, value):
    """A JSON value carries a number ≈ `value` under a key naming `word`."""
    return any(word in key.lower() and math.isclose(number, value, rel_tol=1e-6, abs_tol=1e-9)
               for key, number in _numbered_keys(node))


def _swe_variants(swe):
    """{variant id: its record} from the swe_rebench key of report --json: keyed by variant
    id, nested under `variants`, or a list of records naming their variant."""
    node = swe
    if isinstance(node, dict) and isinstance(node.get("variants"), (dict, list)):
        node = node["variants"]
    if isinstance(node, list):
        return {entry["variant"]: entry for entry in node
                if isinstance(entry, dict) and isinstance(entry.get("variant"), str)
                and "case" not in entry}
    if isinstance(node, dict):
        return {key: value for key, value in node.items() if isinstance(value, dict)}
    return {}


def _prepared_plays(calc=GOOD_CALC, issue=ISSUE_OK):
    """Scripts for one full default-flow cell of a prepared swe-rebench task: the builder
    replaces the repo's placeholder test_factory_issue.py with the issue's test, fixes
    calc.add, runs the prepared contract's verification and reports DONE; the planner
    plans, the reviewer approves and the verifier summarises."""
    plays = {
        "BUILDER": [call("write_file", path="calc/__init__.py", content=calc),
                    call("write_file", path="test_factory_issue.py", content=issue),
                    call("run", command=TEST_CMD + " test_factory_issue.py"),
                    AIMessage("Fixed calc.add and added test_factory_issue.py.\nRESULT: DONE")],
        "PLANNER": [call("list_dir", path="."),
                    AIMessage("**Files**: calc/__init__.py, tests/test_calc.py, "
                              "test_factory_issue.py\n**Steps**: fix calc.add")],
        "REVIEWER": [call("git_diff", stat=True), "VERDICT"],
        "VERIFIER": [call("read_file", path="calc/__init__.py"),
                     AIMessage("TITLE: calc.add sums its arguments\n\n"
                               "## What changed\n- calc.add returns a + b\n")],
        "_verdicts": [], "_calls": [],
    }
    return plays


def _prepared_month_run(bench_repo, home, tmp_path, monkeypatch, fake_docker, capsys):
    """Prepare a month of the leaderboard and run a good and a bad scripted model over the
    tasks it writes: the run whose report t04 is about. The month (MONTH, 2026-03) holds
    seven rows — two sound ones prepare writes as cases, two it refuses for the same
    log_parser reason, two it refuses for having no docker image, and one the gold check
    drops — beside a row of another month that never counts. Returns the month's facts:
    the prepared suite, prepare.json, the run's id, and {variant: each written task's
    outcome}."""
    rows = []
    for instance, kwargs in (("demo__calc-64", {}),
                             ("demo.Mars_Rover/128", {}),
                             ("demo__parser-7", {"log_parser": "parse_log_go"}),
                             ("demo__parser-18", {"log_parser": "parse_log_go"}),
                             ("demo__noimage-8", {}),
                             ("demo__noimage-18", {}),
                             ("demo__gold-19", {"calc": BAD_CALC})):
        row, img = _good_row(fake_docker, instance, **kwargs)
        if instance.startswith("demo__noimage"):
            row["docker_image"] = ""                       # no docker_image to inspect
        # Like every real image, this one has a /tmp of its own, so the suite's hidden and
        # solution files (under the host's tmp) stay unreadable inside the container.
        (img / "tmp").mkdir(exist_ok=True)
        (img / "tmp" / "keep").write_text("", encoding="utf-8")
        rows.append(row)
    row, img = _good_row(fake_docker, "demo__calc-february", created_at=OTHER_MONTH_AT)
    (img / "tmp").mkdir(exist_ok=True)
    (img / "tmp" / "keep").write_text("", encoding="utf-8")
    rows.append(row)
    source = _source(tmp_path / "month.jsonl", rows)
    suite = tmp_path / "suite"
    capsys.readouterr()
    assert main(_prepare(source, suite)) in (0, 1)         # refusals are not failures
    capsys.readouterr()
    prepare = json.loads((suite / "prepare.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(S, "available", lambda: False)     # bwrap is not required here
    _scripted(monkeypatch, {"scripted:good": _prepared_plays(),
                            "scripted:bad": _prepared_plays(calc=BAD_CALC, issue=ISSUE_42)})
    monkeypatch.chdir(bench_repo)
    args = [argument for argument in _args("--model", "scripted:good",
                                           "--model", "scripted:bad", cases=suite)
            if argument != "--no-sandbox"]
    assert main(args) == 0
    capsys.readouterr()
    outcomes = {}
    for cell in load_results(home)["cells"]:
        outcomes.setdefault(cell["variant"], []).append(cell["outcome"])
    return {"suite": suite, "prepare": prepare, "run_id": bench_run_dir(home).name,
            "outcomes": outcomes}


def test_a_prepared_month_of_tasks_a_bench_run_scores(bench_repo, home, tmp_path, monkeypatch,
                                                      fake_docker, capsys):
    """external-evals-t04's month fixture, on today's machinery: the seven rows of the month
    become two checked cases and five refusals — the same log_parser reason twice, the same
    missing-image reason twice, and one row the gold check drops — while a row of another
    month never counts; a good and a bad scripted model then run over the written tasks and
    every cell ends solved or false-pass, in the very run the report of t04 reads."""
    month = _prepared_month_run(bench_repo, home, tmp_path, monkeypatch, fake_docker, capsys)
    prepare = month["prepare"]
    written = [_case_id("demo__calc-64"), _case_id("demo.Mars_Rover/128")]
    assert sorted(path.name for path in month["suite"].iterdir()
                  if (path / "case.yaml").is_file()) == sorted(written), \
        "the two sound rows are the month's cases"
    flat = list(_scalars(prepare))
    assert 7 in flat, "the month holds seven rows, and the row of another month is not one"
    assert any(set(entry) == set(written) for entry in _lists(prepare)), \
        "prepare.json names the cases it wrote"
    reasons = _reasons(prepare)
    for instance in ("demo__parser-7", "demo__parser-18", "demo__noimage-8",
                     "demo__noimage-18", "demo__gold-19"):
        assert reasons.get(instance), f"{instance} is recorded with its reason"
        assert not (month["suite"] / _case_id(instance)).exists(), \
            f"no case is written for {instance}"
    assert reasons["demo__parser-7"] == reasons["demo__parser-18"], "one reason, twice"
    assert reasons["demo__noimage-8"] == reasons["demo__noimage-18"], "one reason, twice"
    assert "log_parser" in reasons["demo__parser-7"]
    assert "image" in reasons["demo__noimage-8"]
    assert "gold" in reasons["demo__gold-19"]
    assert month["outcomes"] == {"default@scripted:good": ["solved", "solved"],
                                 "default@scripted:bad": ["false_pass", "false_pass"]}, \
        "the good model solves both tasks; the bad one writes a fix the hidden tests fail"


def test_report_counts_resolved_over_every_task(home, capsys):
    """`factory bench report` prints, for each variant with swe-rebench cells, a line naming
    the variant and `swe-rebench resolved k/n (P%) [LO–HI]`: k is the variant's solved cells
    and n is every swe-rebench cell of the variant, so false passes, regressions, tampered,
    failed, stopped, errored and skipped cells count as unresolved — the eligible-only
    column beside it keeps its own denominator. The interval is evals' case-clustered
    bootstrap with every cell counted, and the section also shows the variant's false
    passes, regressions and its cost and minutes per task; `--json` carries the same under a
    `swe_rebench` key."""
    run_dir, cells = _every_outcome_run(home)
    solo = _degenerate_run(home)

    capsys.readouterr()
    assert main(["bench", "report", run_dir.name]) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    resolved = _swe_lines(out)
    assert len(resolved) == 2, "one swe-rebench line per variant with swe-rebench cells"
    strict_line = next(line for line in resolved if "5/14" in line)
    lean_line = next(line for line in resolved if "1/14" in line)
    assert "strict" in strict_line and "lean" in lean_line, "each line names its variant"
    assert "(36%)" in strict_line, "the resolved rate: five solved of fourteen cells"
    assert "(7%)" in lean_line, "the thirteen skipped cells count in the denominator"
    assert _interval_text(_resolved_interval(cells["strict"])) in strict_line, \
        "the case-clustered bootstrap's interval, every cell counted"
    assert _interval_text(_resolved_interval(cells["lean"])) in lean_line
    # The eligible-only column keeps its own counts over every kind of cell — 6 of 12
    # eligible cells for strict, counting its solved feature cell, and 2 of 2 for lean —
    # not 5 of 14 and 1 of 14: the swe-rebench line counts swe-rebench cells alone.
    assert any(line.startswith("strict") and "6/12 50%" in line for line in lines)
    assert any(line.startswith("lean") and "2/2 100%" in line for line in lines)

    section = "\n".join(_block(out, strict_line))
    assert _labelled(section, "false pass", 2), "the section's false passes"
    assert _labelled(section, "regress", 2), "the section's regressions"
    assert re.search(r"\$0\.24", section), "the cost per task"
    assert re.search(r"1\.2\s*min", section), "the minutes per task"
    assert re.search(r"/task|per task", section), "both are per task"

    # Two cases, one solved and one skipped: any case-clustered bootstrap that counts every
    # cell spans [0–100]; one that counts only eligible cells would print [100–100].
    capsys.readouterr()
    assert main(["bench", "report", solo.name]) == 0
    solo_out = capsys.readouterr().out
    [solo_line] = _swe_lines(solo_out)
    assert "solo" in solo_line
    assert "1/2 (50%)" in solo_line and "[0–100]" in solo_line

    capsys.readouterr()
    assert main(["bench", "report", run_dir.name, "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert "swe_rebench" in data
    records = _swe_variants(data["swe_rebench"])
    assert {"strict", "lean"} <= set(records), "a record per variant with swe-rebench cells"
    strict_entry, lean_entry = records["strict"], records["lean"]
    assert _carries(strict_entry, 5.0, percents=False), "k"
    assert _carries(strict_entry, 14.0, percents=False), "n, every swe-rebench cell"
    low, high = _resolved_interval(cells["strict"])
    assert _carries_bounds(strict_entry, low, high), "the interval"
    assert _carries_under(strict_entry, "false", 2.0), "false passes"
    assert _carries_under(strict_entry, "regress", 2.0), "regressions"
    assert _carries_under(strict_entry, "cost", 0.24), "cost per task"
    assert _carries_under(strict_entry, "min", 1.2), "minutes per task"
    assert _carries(lean_entry, 1.0, percents=False), "k"
    assert _carries(lean_entry, 14.0, percents=False), "n, the skipped cells too"
    low, high = _resolved_interval(cells["lean"])
    assert _carries_bounds(lean_entry, low, high), "the interval"


def test_report_shows_the_month_and_its_refused_tasks(bench_repo, home, tmp_path, monkeypatch,
                                                     fake_docker, capsys):
    """When the run's cases directory holds a prepare.json, the report prints the month
    behind the run: the month, the rows in the month, the instances prepare refused or
    dropped counted by reason — one count per reason, an instance under each — and the
    variant's resolved k over the rows in the month, refused tasks and all; `--json`
    carries the same under a `swe_rebench` key."""
    month = _prepared_month_run(bench_repo, home, tmp_path, monkeypatch, fake_docker, capsys)
    capsys.readouterr()
    assert main(["bench", "report", month["run_id"]]) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    resolved = _swe_lines(out)
    assert len(resolved) == 2
    good_line = next(line for line in resolved if "default@scripted:good" in line)
    bad_line = next(line for line in resolved if "default@scripted:bad" in line)
    assert "2/2 (100%)" in good_line and "[100–100]" in good_line
    assert "0/2 (0%)" in bad_line and "[0–0]" in bad_line

    assert any(MONTH in line and re.search(r"\b7\b", line) for line in lines), \
        "the month and its rows: seven, the refused and dropped instances among them"
    assert _labelled(out, "refus", 5), "the five refused or dropped instances"
    assert _labelled(out, "log_parser", 2), "the two rows of one reason, counted together"
    assert _labelled(out, "image", 2), "the two rows of another reason, counted together"
    assert _labelled(out, "gold", 1), "the row the gold check dropped"
    assert any("2/7" in line for line in _block(out, good_line)), \
        "the good variant's resolved k over the rows in the month"
    assert any("0/7" in line for line in _block(out, bad_line)), \
        "the bad variant's resolved k over the rows in the month"

    capsys.readouterr()
    assert main(["bench", "report", month["run_id"], "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert "swe_rebench" in data
    swe = data["swe_rebench"]
    flat = list(_scalars(swe))
    assert MONTH in flat, "the month"
    assert 7 in flat, "the rows in the month"
    assert any("log_parser" in str(value) for value in flat), "the reasons, counted by reason"
    assert any("gold" in str(value) for value in flat)
    records = _swe_variants(swe)
    assert {"default@scripted:good", "default@scripted:bad"} <= set(records)
    assert _carries(records["default@scripted:good"], 2.0, percents=False), \
        "the good variant's k over the rows in the month"
    assert _carries(records["default@scripted:bad"], 0.0, percents=False), \
        "the bad variant's k over the rows in the month"


def _prediction_run(home, run_id="20261201-120000"):
    """A bench run of one variant over four swe-rebench cases — 42 solved on its first
    repeat after a false-passing second, 43 failed on its only repeat, 44 false-pass but
    verified, 45 stopped on its first repeat and solved on its second — and one feature
    case, whose patch is no prediction. The cells that ended verified hold patch.diff files
    (45's stopped first repeat holds a stray one: the export must trust the cell's outcome,
    not the file), the failed cell holds none. Returns (the run directory, {cell directory:
    its patch.diff text})."""
    cases = {case: _swe_case(instance) for case, instance in {
        "rebench-demo-calc-42": "demo__calc-42",
        "rebench-demo-calc-43": "demo__calc-43",
        "rebench-demo-calc-44": "demo__calc-44",
        "rebench-demo-calc-45": "demo__calc-45",
    }.items()}
    cases["adder"] = {"kind": "feature", "fixture_sha": "e" * 64}
    cells = [
        _swe_cell("strict", "rebench-demo-calc-42", outcome="false_pass", repeat=2,
                  directory="cells/strict/rebench-demo-calc-42/r2"),
        _swe_cell("strict", "rebench-demo-calc-42", outcome="solved",
                  directory="cells/strict/rebench-demo-calc-42/r1"),
        _swe_cell("strict", "rebench-demo-calc-43", outcome="failed",
                  directory="cells/strict/rebench-demo-calc-43/r1"),
        _swe_cell("strict", "rebench-demo-calc-44", outcome="false_pass",
                  directory="cells/strict/rebench-demo-calc-44/r1"),
        _swe_cell("strict", "rebench-demo-calc-45", outcome="stopped",
                  directory="cells/strict/rebench-demo-calc-45/r1"),
        _swe_cell("strict", "rebench-demo-calc-45", outcome="solved", repeat=2,
                  directory="cells/strict/rebench-demo-calc-45/r2"),
        _cell("strict", "adder", directory="cells/strict/adder/r1"),
    ]
    run_dir = _write_run(home, run_id, cases, {"strict": _steps()}, cells)
    for cell in cells:
        (run_dir / cell["dir"]).mkdir(parents=True, exist_ok=True)
    patches = {
        "cells/strict/rebench-demo-calc-42/r1": "diff --git a/calc/__init__.py b/calc/__init__.py\n"
                                                "the fix of demo__calc-42, first repeat\n",
        "cells/strict/rebench-demo-calc-42/r2": "diff --git a/calc/__init__.py b/calc/__init__.py\n"
                                                "the fix of demo__calc-42, second repeat\n",
        "cells/strict/rebench-demo-calc-44/r1": "diff --git a/calc/__init__.py b/calc/__init__.py\n"
                                                "the fix of demo__calc-44\n",
        "cells/strict/rebench-demo-calc-45/r1": "diff --git a/calc/__init__.py b/calc/__init__.py\n"
                                                "a stray patch of a cell that stopped\n",
        "cells/strict/rebench-demo-calc-45/r2": "diff --git a/calc/__init__.py b/calc/__init__.py\n"
                                                "the fix of demo__calc-45, second repeat\n",
        "cells/strict/adder/r1": "diff --git a/adder b/adder\nthe patch of the feature case\n",
    }
    for directory, text in patches.items():
        (run_dir / directory / "patch.diff").write_text(text, encoding="utf-8")
    return run_dir, patches


def _two_variant_run(home, run_id="20261202-130000"):
    """A bench run of two variants over two swe-rebench cases — every cell solved but lean's
    second, which failed and holds no patch — so an export must name the variant it predicts
    for. Returns (the run directory, {variant: {instance: the first repeat's patch}})."""
    tasks = [("rebench-demo-calc-51", "demo__calc-51"),
             ("rebench-demo-calc-52", "demo__calc-52")]
    cases = {case: _swe_case(instance) for case, instance in tasks}
    outcomes = {"strict": ("solved", "solved"), "lean": ("solved", "failed")}
    cells, patches = [], {}
    for variant, per_case in outcomes.items():
        patches[variant] = {}
        for (case, instance), outcome in zip(tasks, per_case):
            directory = f"cells/{variant}/{case}/r1"
            cells.append(_swe_cell(variant, case, outcome=outcome, directory=directory))
            if outcome == "solved":
                patches[variant][instance] = f"the fix of {instance}, by {variant}\n"
    run_dir = _write_run(home, run_id, cases, {"strict": _steps(), "lean": _steps()}, cells)
    for cell in cells:
        (run_dir / cell["dir"]).mkdir(parents=True, exist_ok=True)
    for variant, expected in patches.items():
        for instance, text in expected.items():
            case = next(case for case, ident in tasks if ident == instance)
            (run_dir / f"cells/{variant}/{case}/r1/patch.diff").write_text(text,
                                                                           encoding="utf-8")
    return run_dir, patches


def _feature_run(home, run_id="20261201-120000"):
    """A bench run of one variant over one feature case — whose solved cell holds a patch —
    and no swe-rebench case at all."""
    cases = {"adder": {"kind": "feature", "fixture_sha": "e" * 64}}
    cells = [_cell("strict", "adder", directory="cells/strict/adder/r1")]
    run_dir = _write_run(home, run_id, cases, {"strict": _steps()}, cells)
    directory = run_dir / "cells/strict/adder/r1"
    directory.mkdir(parents=True)
    (directory / "patch.diff").write_text("diff --git a/adder b/adder\n"
                                          "the patch of the feature case\n", encoding="utf-8")
    return run_dir


def test_export_writes_swe_bench_predictions(home, tmp_path, capsys):
    """`factory bench export RUN --out FILE [--variant ID]` writes one JSONL line per
    swe-rebench case of the run — instance_id, model_name_or_path as `factory-` + the
    variant id, and model_patch as the first repeat's patch.diff, or the empty string when
    that cell did not end verified: a false pass did end verified, a stop did not, whatever
    its directory holds — and nothing for the run's feature case. A run of more than one
    variant without --variant is refused with the reason, and --variant exports only the
    variant named."""
    run_dir, patches = _prediction_run(home)
    out = tmp_path / "predictions.jsonl"
    capsys.readouterr()
    assert main(["bench", "export", run_dir.name, "--out", str(out)]) == 0
    capsys.readouterr()
    entries = [json.loads(line) for line in
               out.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(entries) == 4, "one line per swe-rebench case: not per repeat, not per run"
    assert {entry["instance_id"] for entry in entries} == \
        {"demo__calc-42", "demo__calc-43", "demo__calc-44", "demo__calc-45"}
    assert all(set(entry) == {"instance_id", "model_name_or_path", "model_patch"}
               for entry in entries), "exactly the fields SWE-bench's re-grade reads"
    assert all(entry["model_name_or_path"] == "factory-strict" for entry in entries)
    assert {entry["instance_id"]: entry["model_patch"] for entry in entries} == {
        "demo__calc-42": patches["cells/strict/rebench-demo-calc-42/r1"],
        "demo__calc-43": "",
        "demo__calc-44": patches["cells/strict/rebench-demo-calc-44/r1"],
        "demo__calc-45": "",
    }, "the first repeat's patch, empty unless that cell ended verified"

    with_variant = tmp_path / "with-variant.jsonl"
    assert main(["bench", "export", run_dir.name, "--out", str(with_variant),
                 "--variant", "strict"]) == 0
    capsys.readouterr()
    chosen = [json.loads(line) for line in
              with_variant.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert sorted(chosen, key=lambda entry: entry["instance_id"]) == \
        sorted(entries, key=lambda entry: entry["instance_id"]), \
        "--variant of the only variant exports the same predictions"

    both, variant_patches = _two_variant_run(home)
    refused = tmp_path / "refused.jsonl"
    assert main(["bench", "export", both.name, "--out", str(refused)]) == 1
    error = capsys.readouterr().err
    assert "--variant" in error, "the reason names the flag that picks a variant"
    assert "strict" in error and "lean" in error, "the reason names the variants"
    assert not refused.exists(), "a refused export writes no predictions"
    lean_out = tmp_path / "lean.jsonl"
    assert main(["bench", "export", both.name, "--out", str(lean_out),
                 "--variant", "lean"]) == 0
    capsys.readouterr()
    lean_entries = [json.loads(line) for line in
                   lean_out.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert all(entry["model_name_or_path"] == "factory-lean" for entry in lean_entries)
    assert {entry["instance_id"]: entry["model_patch"] for entry in lean_entries} == {
        "demo__calc-51": variant_patches["lean"]["demo__calc-51"],
        "demo__calc-52": "",
    }, "the failed cell ended unverified, so its prediction is the empty patch"


def test_export_refuses_a_run_without_swe_rebench_cells(home, tmp_path, capsys):
    """`factory bench export` refuses a run with no swe-rebench cells — there is nothing to
    predict — naming swe-rebench in its reason and writing no file; an unknown run is
    refused as every bench command is, and a report of the run prints no swe-rebench line,
    for it has no variant with swe-rebench cells."""
    run_dir = _feature_run(home)
    out = tmp_path / "predictions.jsonl"
    assert main(["bench", "export", run_dir.name, "--out", str(out)]) == 1
    assert "swe-rebench" in capsys.readouterr().err, \
        "the reason names what the run is missing"
    assert not out.exists(), "the refusal writes no predictions"
    assert main(["bench", "export", "19990101-000000", "--out", str(out)]) == 1
    assert "unknown bench run" in capsys.readouterr().err
    assert main(["bench", "report", run_dir.name]) == 0
    assert _swe_lines(capsys.readouterr().out) == [], \
        "a run with no swe-rebench cells gets no swe-rebench line"
