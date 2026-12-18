"""external-evals-t02: `factory bench` runs SWE-rebench cases — a case of kind `swe-rebench`
runs in its task's image, and a verified cell is graded as SWE-bench grades it: solved only
when every listed fail-to-pass and pass-to-pass test passes.

The cases here are written by hand (external-evals-t03 builds them from the dataset): a tiny
calc repository whose `add` is broken, a hidden pytest file laid over the candidate, and one
hidden pytest command whose `-rA` summary the parser grades."""

import copy
import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from langchain_core.messages import AIMessage

from conftest import git
from factory import agents, config as C, sandbox as S
from factory.bench import cases
import factory.bench.run as bench_run
from factory.bench import swe_rebench
from factory.cli import main
from factory.db import open_db
from fake_model import ScriptedModel, call
from test_bench import BENCH_CASES, _args, _scripted, bench_repo, bench_run_dir, load_results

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
              "tampered", "diff_lines", "reference_lines", "extra_files", "failure", "transcripts"}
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
