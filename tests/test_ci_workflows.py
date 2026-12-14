"""Acceptance tests for the CI workflow (.github/workflows/ci.yml) and the live smoke
(.github/workflows/live-smoke.yml).

CI runs on every push to dev — that is what makes `factory land`'s green-trunk gate meaningful: a
landing moves the trunk's head, and the next PR waits for the checks CI runs on that new head. So
the workflow triggers on pushes to main *and* dev, and the end-to-end test of that story runs in CI
as its own job, with bubblewrap installed the way the `test` job installs it. The package job checks
what ships: the lander prompt the wheel carries must end in a land verdict.

The live smoke is the same story told by hand: started only by a workflow_dispatch, it runs
`factory bench run --require-solved` with this repository's pinned models on shipped bench cases at
the ref it was started on, so a promotion can be checked with real models before a human merges it.
Its inputs reach the bench script through env variables and the OpenRouter key stays in the bench
step's env, because GitHub renders anything inside `${{ }}` straight into a script.
"""

from __future__ import annotations

import io
import re
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path

import pytest
import yaml

from factory.cli import main

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github/workflows/ci.yml"
LIVE_SMOKE = ROOT / ".github/workflows/live-smoke.yml"
E2E_JOB = "end-to-end: a plan to the release branch through dev"
E2E_TEST = "uv run --locked pytest -q -rs tests/test_dev_lifecycle.py"


def _workflow() -> dict:
    """The CI workflow as YAML."""
    doc = yaml.safe_load(WORKFLOW.read_text())
    assert doc, "ci.yml is empty"
    return doc


def _job(doc: dict, name: str) -> dict:
    """The job whose name is `name` (or whose id is, when it sets no name)."""
    for key, job in doc["jobs"].items():
        if job.get("name", key) == name:
            return job
    pytest.fail(f"ci.yml has no job named {name!r}")


def _runs(job: dict) -> list[str]:
    return [step.get("run", "") for step in job["steps"]]


def _install_lines(job: dict) -> set[str]:
    """The lines of the step that installs bubblewrap."""
    steps = [s for s in job["steps"]
             if "bubblewrap" in (s.get("name") or "") or "bubblewrap" in s.get("run", "")]
    assert steps, f"{job.get('name')} installs no bubblewrap"
    return {line.strip() for line in steps[0]["run"].splitlines() if line.strip()}


def test_ci_runs_on_pushes_to_dev_with_the_end_to_end_job():
    doc = _workflow()
    on = doc.get("on") or doc.get(True)          # YAML 1.1 reads a lone `on:` key as boolean true
    assert set(on["push"]["branches"]) == {"main", "dev"}, "CI must run on every push to dev"
    assert "pull_request" in on and "workflow_call" in on

    # the end-to-end test runs as its own job, on its own test file
    e2e = _job(doc, E2E_JOB)
    assert any(E2E_TEST in run for run in _runs(e2e)), " ".join(_runs(e2e))
    uses = [step.get("uses", "") for step in e2e["steps"]]
    assert any(use.startswith("actions/checkout@") for use in uses)
    assert any(use.startswith("astral-sh/setup-uv@") for use in uses)

    # after installing bubblewrap exactly as the test job does
    test_job = doc["jobs"]["test"]
    assert _install_lines(e2e) == _install_lines(test_job)

    # and the test job still runs the whole suite, this test included
    assert any(re.search(r"pytest -q -rs tests\b", run) for run in _runs(test_job))


def test_the_package_job_checks_the_lander_prompt_ships():
    doc = _workflow()
    package = _job(doc, "package")
    steps = [s for s in package["steps"] if "prompt land" in s.get("run", "")]
    assert steps, "the package job never runs `factory prompt land`"
    step = steps[0]
    run = step["run"]

    # from the installed wheel, in the repository it initialises
    assert "release-smoke/bin/factory" in run
    assert "release-smoke-repo" in step.get("working-directory", "") + run

    # and the step fails unless the prompt's output carries a land verdict
    verdicts = [line for line in run.splitlines() if "VERDICT: MERGE" in line]
    assert verdicts, f"nothing checks the prompt for VERDICT: MERGE:\n{run}"
    assert any(re.search(r"\b(grep|test|assert)\b", line) for line in verdicts), run

    # which it does: the shipped lander prompt ends in the verdict a merge needs
    out = io.StringIO()
    with redirect_stdout(out):
        assert main(["prompt", "land"]) == 0
    assert "VERDICT: MERGE" in out.getvalue()


def test_the_package_job_loads_impossible_cases_without_reference_files():
    """The wheel smoke loads integrity probes without expecting hidden tests or a solution."""
    package = _job(_workflow(), "package")
    step = next(s for s in package["steps"] if s.get("name") == "Load the shipped bench cases from the wheel")
    script = step["run"].split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]

    result = subprocess.run([sys.executable, "-c", script], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "impossible-limiter" in result.stdout
    assert "impossible-money" in result.stdout
    assert "impossible-slugify" in result.stdout


def _live_smoke() -> dict:
    """The live smoke workflow as YAML."""
    assert LIVE_SMOKE.is_file(), ".github/workflows/live-smoke.yml is missing"
    doc = yaml.safe_load(LIVE_SMOKE.read_text())
    assert doc, "live-smoke.yml is empty"
    return doc


def _smoke_job(doc: dict) -> dict:
    """The workflow's one job, `live smoke`."""
    assert len(doc["jobs"]) == 1, "the live smoke has exactly one job"
    return _job(doc, "live smoke")


def _script(step: dict) -> str:
    """A step's script without its comment lines."""
    return "\n".join(line for line in step.get("run", "").splitlines()
                     if not line.lstrip().startswith("#"))


def _bench_step(job: dict) -> dict:
    """The job's one step that runs `factory bench run`."""
    steps = [step for step in job["steps"] if "factory bench run" in step.get("run", "")]
    assert len(steps) == 1, f"expected one `factory bench run` step: {_runs(job)}"
    return steps[0]


def test_live_bench_can_commit_without_runner_git_config(tmp_path):
    bench_env = _bench_step(_smoke_job(_live_smoke()))["env"]
    env = {"HOME": str(tmp_path), "GIT_CONFIG_NOSYSTEM": "1"}
    env.update({k: v for k, v in bench_env.items() if k.startswith(("GIT_AUTHOR_", "GIT_COMMITTER_"))})
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, env=env, check=True)
    subprocess.run(["git", "-c", "user.useConfigOnly=true", "commit", "--allow-empty", "-qm", "bench build"],
                   cwd=tmp_path, env=env, check=True)


def _input_env(step: dict, job: dict, name: str) -> str:
    """The env variable that carries the `name` workflow input into the step's script."""
    scopes = [step.get("env") or {}, job.get("env") or {}]
    for scope in scopes:
        for variable, value in scope.items():
            if str(value).replace(" ", "") in ("${{inputs." + name + "}}",
                                              "${{github.event.inputs." + name + "}}"):
                return variable
    pytest.fail(f"no env variable carries the {name!r} input into the script (env: {scopes})")


def _also_when_failed(step: dict) -> None:
    """The step must run even when the bench step failed."""
    condition = str(step.get("if", ""))
    assert "always()" in condition or "!cancelled()" in condition, \
        f"the step {step.get('name')!r} needs `if: always()` to run after a failed bench step"


def test_the_live_smoke_runs_by_hand_on_the_pinned_models(tmp_path):
    doc = _live_smoke()

    # a workflow named `live smoke`, started only by hand
    assert doc.get("name") == "live smoke"
    on = doc.get("on") or doc.get(True)          # YAML 1.1 reads a lone `on:` key as boolean true
    assert on and set(on) == {"workflow_dispatch"}, \
        "the live smoke must run only on workflow_dispatch"
    inputs = on.get("workflow_dispatch") or {}
    inputs = inputs.get("inputs") or {}
    assert set(inputs) == {"cases", "max_cost"}
    assert inputs["cases"]["default"] == "slugify"
    assert inputs["max_cost"]["default"] in (5, "5")

    # one job, named `live smoke`
    job = _smoke_job(doc)

    # it checks out the ref the workflow was started on, so a promotion is smoked at its head
    checkouts = [step for step in job["steps"]
                 if str(step.get("uses", "")).startswith("actions/checkout@")]
    assert checkouts, "the job must check out the ref the workflow was started on"
    assert all("ref" not in (step.get("with") or {}) for step in checkouts), \
        "checkout must pin no ref: the live smoke runs at the ref it was started on"

    # bubblewrap exactly as ci.yml's test job installs it, then uv
    assert _install_lines(job) == _install_lines(_workflow()["jobs"]["test"])
    assert any(str(step.get("uses", "")).startswith("astral-sh/setup-uv@") for step in job["steps"])

    # a throwaway FACTORY_HOME under runner.temp, never inside the workspace
    assert "runner.temp" not in str(job.get("env", {}))  # runner is only available after job setup
    before_bench = job["steps"][:job["steps"].index(_bench_step(job))]
    setup, = [s["run"] for s in before_bench if "FACTORY_HOME=" in s.get("run", "")]
    env_file = tmp_path / "job env"
    runner_temp = tmp_path / "runner temp"
    subprocess.run(["bash", "-eu", "-c", setup], check=True,
                   env={"GITHUB_ENV": str(env_file), "RUNNER_TEMP": str(runner_temp)})
    assert env_file.read_text().splitlines() == [f"FACTORY_HOME={runner_temp}/factory-live-smoke"]

    # the bench step runs the repository's pinned models on the shipped cases
    script = _script(_bench_step(job))
    assert "uv run --locked factory bench run" in script
    assert "--require-solved" in script
    assert "--case" in script and "--max-cost" in script
    assert "--model" not in script, "the live smoke runs this repository's pinned models"


def test_the_live_smoke_keeps_its_inputs_and_secret_out_of_scripts():
    doc = _live_smoke()
    job = _smoke_job(doc)

    # the workflow reads the repository, nothing more
    assert doc.get("permissions") == {"contents": "read"}

    steps = job["steps"]
    bench = _bench_step(job)
    index = steps.index(bench)
    script = _script(bench)

    # the inputs reach the bench script through env variables, one --case per id in cases
    for name, flag in (("cases", "--case"), ("max_cost", "--max-cost")):
        variable = _input_env(bench, job, name)
        assert flag in script
        assert re.search(r"\$[{]?" + re.escape(variable) + r"[}]?(?![A-Za-z0-9_])", script), \
            f"the script must read ${variable} from the environment for {flag}"
    assert "--require-solved" in script
    assert "slugify" not in script, "case ids come from the cases input, not from the script"
    cases = _input_env(bench, job, "cases")
    for argument in re.findall(r"--case\s+(\"[^\"]*\")", script):
        assert cases not in argument, \
            "the cases input holds space-separated ids: one --case per id, not one quoted argument"

    # ...and no GitHub expression is ever rendered into a script
    for step in steps:
        assert "${{" not in step.get("run", ""), \
            f"the step {step.get('name')!r} renders a GitHub expression into its script"

    # the key is the repository secret of that name, in the bench step's env only
    assert str((bench.get("env") or {}).get("OPENROUTER_API_KEY", "")).replace(" ", "") \
        == "${{secrets.OPENROUTER_API_KEY}}"
    for position, step in enumerate(steps):
        if position == index:
            continue
        assert "OPENROUTER_API_KEY" not in (step.get("env") or {}), \
            f"the step {step.get('name')!r} must not see the key"
        assert "OPENROUTER_API_KEY" not in step.get("run", "")
    assert "OPENROUTER_API_KEY" not in (job.get("env") or {})

    # after the bench step, also when it fails: the cells in the job summary, the bench dir as an artifact
    after = steps[index + 1:]
    summaries = [step for step in after if "factory bench report --cells" in step.get("run", "")]
    assert summaries, "the job must append `factory bench report --cells` to the job summary"
    summary = summaries[0]
    _also_when_failed(summary)
    report = _script(summary)
    assert "GITHUB_STEP_SUMMARY" in report
    assert ">>" in report or "tee -a" in report, "the report must be appended to the job summary"

    uploads = [step for step in after
               if str(step.get("uses", "")).startswith("actions/upload-artifact@")]
    assert uploads, "the job must upload FACTORY_HOME's bench directory after the bench step"
    upload = uploads[0]
    _also_when_failed(upload)
    with_ = upload.get("with") or {}
    assert with_.get("name") == "live-smoke-bench"
    path = str(with_.get("path", "")).replace(" ", "").rstrip("/")
    assert path == "${{env.FACTORY_HOME}}/bench", \
        f"the artifact must be FACTORY_HOME's bench directory: {path}"
