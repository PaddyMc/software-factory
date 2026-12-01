"""Acceptance tests for the CI workflow (.github/workflows/ci.yml).

CI runs on every push to dev — that is what makes `factory land`'s green-trunk gate meaningful: a
landing moves the trunk's head, and the next PR waits for the checks CI runs on that new head. So
the workflow triggers on pushes to main *and* dev, and the end-to-end test of that story runs in CI
as its own job, with bubblewrap installed the way the `test` job installs it. The package job checks
what ships: the lander prompt the wheel carries must end in a land verdict.
"""

from __future__ import annotations

import io
import re
from contextlib import redirect_stdout
from pathlib import Path

import pytest
import yaml

from factory.cli import main

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github/workflows/ci.yml"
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
