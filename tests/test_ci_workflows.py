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

The tag gate (tag-gate.yml) is the live smoke's bigger sibling: it runs on every push to main (a
promotion merge is one) and by hand on any branch, spends the OpenRouter key in the gate step's env
only, and publishes its summary and its run directory however the run ended. A release tag waits for
it: release.yml's `tag gate passed` job reads the newest `tag gate` check run on the tagged commit
and fails, saying what to do, unless it completed successfully. CI's package job dry-runs the gate
from the installed wheel, so the notes project and its hidden checks are known to ship.
"""

from __future__ import annotations

import io
import json
import re
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path

import pytest
import yaml

import factory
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


def _job(doc: dict, name: str, source: str = "ci.yml") -> dict:
    """The job whose name is `name` (or whose id is, when it sets no name)."""
    for key, job in doc["jobs"].items():
        if job.get("name", key) == name:
            return job
    pytest.fail(f"{source} has no job named {name!r}")


def _job_id(doc: dict, name: str, source: str = "ci.yml") -> str:
    """The id of the job named `name`, which other jobs `needs`."""
    for key, job in doc["jobs"].items():
        if job.get("name", key) == name:
            return key
    pytest.fail(f"{source} has no job named {name!r}")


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


# --- the tag gate (tag-gate-t04) -------------------------------------------------------
#
# docs/plans/tag-gate.md#on-github: a release is tagged only from a commit the tag gate passed on.

TAG_GATE = ROOT / ".github/workflows/tag-gate.yml"
RELEASE = ROOT / ".github/workflows/release.yml"
GATE = "tag gate"            # the workflow's name, its job's name and its check run's name
GATE_ARTIFACT = "tag-gate"   # the artifact the run directory is uploaded as
IDENTITY = ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")
_CONTEXTS = {"env", "github", "inputs", "jobs", "needs", "runner", "secrets", "steps", "temp", "with"}


def _tag_gate() -> dict:
    """The tag gate workflow as YAML."""
    assert TAG_GATE.is_file(), ".github/workflows/tag-gate.yml is missing"
    doc = yaml.safe_load(TAG_GATE.read_text())
    assert doc, "tag-gate.yml is empty"
    return doc


def _release() -> dict:
    """The release workflow as YAML."""
    assert RELEASE.is_file(), ".github/workflows/release.yml is missing"
    doc = yaml.safe_load(RELEASE.read_text())
    assert doc, "release.yml is empty"
    return doc


def _triggers(doc: dict) -> dict:
    """A workflow's `on:` block (YAML 1.1 reads a lone `on:` key as boolean true)."""
    on = doc.get("on") or doc.get(True)
    assert on, "the workflow declares no triggers"
    return on


def _gate_step(job: dict) -> dict:
    """The job's one step that runs `factory tag-gate`."""
    steps = [step for step in job["steps"] if "factory tag-gate" in step.get("run", "")]
    assert len(steps) == 1, f"expected one `factory tag-gate` step: {_runs(job)}"
    return steps[0]


def _at(steps: list, step: dict) -> int:
    """Where a step sits in its job's step list."""
    for index, candidate in enumerate(steps):
        if candidate is step:
            return index
    raise AssertionError(f"the step {step.get('name')!r} is not one of the job's steps")


def _argument(script: str, flag: str) -> str:
    """The argument a script passes to `flag`, or the empty string when it passes none."""
    match = re.search(re.escape(flag) + r"(?:=|\s+)\s*(\"[^\"]*\"|'[^']*'|\S+)", script)
    return match.group(1) if match else ""


def _identifiers(spec: str) -> set:
    """The identifiers a workflow value uses, with `${{ }}` expressions flattened."""
    flat = re.sub(r"\$\{\{([^}]*)\}\}", lambda m: m.group(1), str(spec))
    return set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", flat)) - _CONTEXTS


def _env_definitions(job: dict) -> dict:
    """Every environment variable the job defines: its own env, its steps' env, and the values
    its steps write to GITHUB_ENV."""
    definitions = {name: str(value) for name, value in (job.get("env") or {}).items()}
    for step in job["steps"]:
        definitions.update({name: str(value) for name, value in (step.get("env") or {}).items()})
        for line in step.get("run", "").splitlines():
            written = re.match(r"\s*echo\s+\"?([A-Za-z_][A-Za-z0-9_]*)=([^\"|>]*)", line)
            if written and "GITHUB_ENV" in line:
                definitions[written.group(1)] = written.group(2).strip()
    return definitions


def _under_runner_temp(spec: str, definitions: dict) -> bool:
    """Whether a directory spec lives under the runner's temporary directory, directly or
    through an env variable whose definition does."""
    if "RUNNER_TEMP" in str(spec) or "runner.temp" in str(spec).replace(" ", ""):
        return True
    used = _identifiers(spec)
    return any(name in used and ("RUNNER_TEMP" in value or "runner.temp" in value.replace(" ", ""))
               for name, value in definitions.items())


def _default_cap(expression: str, script: str, variable: str) -> bool:
    """Whether the run falls back to the $10 default when the max_cost input is empty, as it is
    on a push: `|| 10` in the env expression that carries the input, or a parameter expansion
    in the script."""
    if re.search(r"\|\|\s*10", expression.replace(" ", "")):
        return True
    return bool(re.search(r"\$\{?" + re.escape(variable) + r"\s*:?\s*[-=?]{1,2}\s*10", script))


def _check_gate_shape(doc: dict) -> None:
    """tag-gate.yml: named `tag gate`, run on every push to main and by hand with one input,
    minimal permissions, a per-ref concurrency group, one 120-minute job that checks out the ref,
    installs bubblewrap, uv and Node.js 22, and runs `factory tag-gate`."""
    assert doc.get("name") == GATE, "the workflow must be named `tag gate`"

    on = _triggers(doc)
    assert set(on) == {"push", "workflow_dispatch"}, \
        "the gate runs on pushes to main and by hand — never on pull requests or a schedule"
    branches = on["push"].get("branches") or []
    assert set([branches] if isinstance(branches, str) else branches) == {"main"}, \
        "a push to main is the only push that runs the gate"
    inputs = (on["workflow_dispatch"] or {}).get("inputs") or {}
    assert set(inputs) == {"max_cost"}, "workflow_dispatch takes one input: max_cost"
    assert float(inputs["max_cost"]["default"]) == 10.0, "the cap defaults to $10"

    assert doc.get("permissions") == {"contents": "read"}
    concurrency = doc.get("concurrency") or {}
    group = str(concurrency.get("group", "")).replace(" ", "")
    assert "github.ref" in group, f"the concurrency group must be per ref: {group!r}"
    assert "github.workflow" in group or GATE in group or GATE_ARTIFACT in group, \
        f"the concurrency group must be the workflow and the ref: {group!r}"
    assert concurrency.get("cancel-in-progress") is True

    assert len(doc["jobs"]) == 1, "the tag gate is one job"
    key, job = next(iter(doc["jobs"].items()))
    assert job.get("name", key) == GATE
    assert job.get("timeout-minutes") == 120, "a gate run needs its own timeout, not the default"

    steps = job["steps"]
    checkouts = [step for step in steps if str(step.get("uses", "")).startswith("actions/checkout@")]
    assert checkouts, "the job must check out the ref the workflow runs on"
    assert all("ref" not in (step.get("with") or {}) for step in checkouts), \
        "checkout pins no ref: the gate runs on the ref it was started on"
    assert _install_lines(job) == _install_lines(_workflow()["jobs"]["test"]), \
        "bubblewrap must be installed exactly as ci.yml's test job installs it"
    assert any(str(step.get("uses", "")).startswith("astral-sh/setup-uv@") for step in steps)
    nodes = [step for step in steps if str(step.get("uses", "")).startswith("actions/setup-node@")]
    assert nodes, "the notes project's checks need Node.js"
    assert str((nodes[0].get("with") or {}).get("node-version", "")).startswith("22"), \
        "the gate sets up Node.js 22"

    gate = _gate_step(job)
    script = _script(gate)
    assert "uv run --locked factory tag-gate" in script
    assert "--max-cost" in script and "--out" in script
    out = _argument(script, "--out")
    assert out, f"the gate step must pass --out: {script}"
    assert _under_runner_temp(out, _env_definitions(job)), \
        f"--out must live under RUNNER_TEMP, never inside the workspace: {out}"

    # the checkout, uv and Node.js setup all come before the gate step
    gate_at = _at(steps, gate)
    setups = checkouts + nodes
    setups += [step for step in steps if str(step.get("uses", "")).startswith("astral-sh/setup-uv@")]
    assert setups, "the job must check out the ref and set up uv and Node.js"
    for step in setups:
        assert gate_at > _at(steps, step), \
            f"the gate runs after the {step.get('name') or step.get('uses')!r} step"


def _check_gate_inputs(doc: dict) -> dict:
    """The gate step's env: the max_cost input and the OpenRouter key reach the script through
    env variables, the key lives in this step's env only, the step sets a git identity, and the
    summary and the run directory are published however the run ended."""
    job = _job(doc, GATE, "tag-gate.yml")
    steps = job["steps"]
    gate = _gate_step(job)
    at = _at(steps, gate)
    script = _script(gate)
    definitions = _env_definitions(job)

    # MAX_COST is the input, passed through env and never rendered into the script
    scopes = [gate.get("env") or {}, job.get("env") or {}]
    variables = [(name, str(value)) for scope in scopes for name, value in scope.items()
                 if re.search(r"(inputs|github\.event\.inputs)\.max_cost", str(value).replace(" ", ""))]
    assert variables, "MAX_COST must come from the max_cost input through an env variable"
    variable, expression = variables[0]
    max_cost = _argument(script, "--max-cost")
    assert max_cost, f"the gate step must pass --max-cost: {script}"
    assert variable in max_cost and "${{" not in max_cost, \
        f"--max-cost must read ${variable} from the environment, not a literal: {max_cost}"
    assert _default_cap(expression, script, variable), \
        "the cap must fall back to $10 when the input is empty, as it is on a push"

    # no GitHub expression is ever rendered into a script
    for step in steps:
        assert "${{" not in step.get("run", ""), \
            f"the step {step.get('name')!r} renders a GitHub expression into its script"

    # the OpenRouter key is the repository secret of that name, in the gate step's env only
    key = str((gate.get("env") or {}).get("OPENROUTER_API_KEY", "")).replace(" ", "")
    assert key == "${{secrets.OPENROUTER_API_KEY}}", \
        "the gate step must read OPENROUTER_API_KEY from the repository secret of that name"
    for position, step in enumerate(steps):
        if position == at:
            continue
        assert "OPENROUTER_API_KEY" not in (step.get("env") or {}), \
            f"the step {step.get('name')!r} must not see the key"
        assert "OPENROUTER_API_KEY" not in step.get("run", "")
    assert "OPENROUTER_API_KEY" not in (job.get("env") or {})

    # the step sets a git identity, as live-smoke.yml's bench step does
    identity = {name: str(value) for name, value in (gate.get("env") or {}).items() if name in IDENTITY}
    assert set(identity) == set(IDENTITY) and all(value.strip() for value in identity.values()), \
        "the gate step must set a git identity (author and committer, name and email)"

    # after the gate step, also when it fails: the summary in the job summary, the run dir as an artifact
    out = _argument(script, "--out")
    after = steps[at + 1:]
    summaries = [step for step in after if "summary.md" in step.get("run", "")]
    assert summaries, "the job must append the gate's summary.md to the job summary"
    summary = summaries[0]
    _also_when_failed(summary)
    report = _script(summary)
    assert "GITHUB_STEP_SUMMARY" in report and (">>" in report or "tee -a" in report), \
        "the summary must be appended to the job summary"
    assert re.search(r"\s-f\s", report), "summary.md is appended only when the file exists"
    assert _identifiers(out) & _identifiers(report) or "RUNNER_TEMP" in report, \
        "the summary step must read the gate step's --out directory"

    uploads = [step for step in after if str(step.get("uses", "")).startswith("actions/upload-artifact@")]
    assert uploads, "the job must upload the gate's --out directory after the gate step"
    upload = uploads[0]
    _also_when_failed(upload)
    with_ = upload.get("with") or {}
    assert with_.get("name") == GATE_ARTIFACT
    path = str(with_.get("path", ""))
    assert _under_runner_temp(path, definitions), f"the artifact must be the --out directory: {path}"
    assert (_identifiers(path) & _identifiers(out)) or (path.replace(" ", "") == out.replace(" ", "")), \
        f"the artifact must be the same directory the gate ran in: {path} is not {out}"
    return identity


def _check_release_gate(doc: dict) -> None:
    """release.yml's `tag gate passed`: read the newest `tag gate` check run on the tagged commit
    through gh api with the workflow's token, and fail unless it completed successfully."""
    gate_id = _job_id(doc, "tag gate passed", "release.yml")
    gate = _job(doc, "tag gate passed", "release.yml")
    assert gate.get("permissions") == {"contents": "read", "checks": "read"}
    scripts = "\n".join(step.get("run", "") for step in gate["steps"])
    as_yaml = json.dumps(gate)

    # the check runs named `tag gate` on the tagged commit, read through gh api with the workflow's token
    assert "gh api" in scripts, "the check runs are read through gh api"
    assert "check-runs" in scripts and "commits" in scripts
    assert "tag gate" in scripts or "tag%20gate" in scripts, \
        "it reads the check runs named `tag gate`"
    assert "github.token" in as_yaml or "secrets.GITHUB_TOKEN" in as_yaml, \
        "gh must use the workflow's own token"
    assert "github.sha" in as_yaml or "head_commit" in as_yaml, \
        "it must read the check runs on the tagged commit"

    # it fails unless the newest one completed with conclusion success
    assert "success" in scripts, "the check run's conclusion is compared to success"
    assert re.search(r"sort_by|reverse|\blast\b|\[-1\]|first|newest|started_at|completed_at", scripts), \
        "the newest `tag gate` check run is the one that counts"
    assert re.search(r"exit 1|::error|sys\.exit|SystemExit", scripts), \
        "the job must fail unless the gate passed"

    # and its failure message says what to do about it
    assert re.search(r"n[o']t\s+(been\s+)?pass", scripts) or "did not pass" in scripts, \
        "the failure message must say the tag gate has not passed on that commit"
    assert re.search(r"gh workflow run tag-gate\.yml", scripts), \
        "the failure message must give the command that starts the gate"
    assert "--ref main" in scripts, "the command starts the gate on main"
    assert re.search(r"gh run rerun|gh workflow run release\.yml", scripts), \
        "the failure message must give the command that re-runs the release"

    # and a tag publishes only after it: publish needs verify and this job
    publish = _job(doc, "publish", "release.yml")
    needs = publish.get("needs") or []
    needs = [needs] if isinstance(needs, str) else needs
    assert {"verify", gate_id} <= set(needs), f"publish must need verify and {gate_id}"

    # the rest of the release workflow is this task's non-goal, so it stays as it was
    assert doc["jobs"]["verify"].get("uses") == "./.github/workflows/ci.yml"
    assert "gh release create" in "".join(step.get("run", "") for step in publish["steps"])


def _check_package_dry_run(doc: dict) -> None:
    """ci.yml's package job dry-runs the tag gate from the installed wheel, in the repository
    `factory init` created, after that init."""
    package = _job(doc, "package")
    steps = package["steps"]
    dry = [step for step in steps if "tag-gate" in step.get("run", "") and "--dry-run" in step.get("run", "")]
    assert len(dry) == 1, "the package job must dry-run the tag gate once"
    step = dry[0]
    run = step["run"]
    assert "release-smoke/bin/factory" in run, "the dry run must run the installed wheel's entry point"
    assert "tag-gate --dry-run" in run
    assert "release-smoke-repo" in step.get("working-directory", "") + run, \
        "the dry run must run in the repository `factory init` created"
    init_at = next((index for index, step in enumerate(steps) if "factory\" init" in step.get("run", "")), None)
    assert init_at is not None, "the package job still initializes a fresh repository"
    assert _at(steps, step) > init_at, "the dry run comes after `factory init`"


def test_the_tag_gate_runs_on_pushes_to_main_and_by_hand():
    _check_gate_shape(_tag_gate())


def test_the_tag_gate_keeps_its_input_and_secret_out_of_scripts(tmp_path):
    identity = _check_gate_inputs(_tag_gate())

    # the identity the gate step sets lets git commit without the runner's config
    env = {"HOME": str(tmp_path), "GIT_CONFIG_NOSYSTEM": "1"}
    env.update(identity)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, env=env, check=True)
    subprocess.run(["git", "-c", "user.useConfigOnly=true", "commit", "--allow-empty", "-qm", "gate build"],
                   cwd=tmp_path, env=env, check=True)


def test_a_release_publishes_only_after_the_tag_gate_passed():
    _check_release_gate(_release())


def test_the_package_job_dry_runs_the_tag_gate_from_the_wheel(monkeypatch, tmp_path, capsys):
    _check_package_dry_run(_workflow())

    # the notes project and its hidden checks ship in the wheel: the wheel packages the
    # factory tree, they live under it, and its dry run works from a fresh project
    pyproject = (ROOT / "pyproject.toml").read_text()
    wheel = pyproject.split("[tool.hatch.build.targets.wheel]", 1)[-1].split("\n[", 1)[0]
    assert re.search(r"packages\s*=\s*\[[^\]]*\"factory\"", wheel), \
        "the wheel must package the factory tree"
    shipped = Path(factory.__file__).resolve().parent / "tag_gate" / "notes"
    assert (shipped / "repo").is_dir() and (shipped / "hidden").is_dir(), \
        "the notes project and its hidden checks must ship inside the factory package"

    monkeypatch.chdir(ROOT)
    out = tmp_path / "tag-gate"
    assert main(["tag-gate", "--dry-run", "--out", str(out)]) == 0
    printed = capsys.readouterr()
    for token in ("sync", "land", "promote", "checks", "steps"):
        assert token in printed.out + printed.err, f"the dry run must print the {token} step"
