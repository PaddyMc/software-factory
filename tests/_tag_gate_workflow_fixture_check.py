"""Recreate the tag-gate-t04 fixtures and prove the workflow tests' assertions work.

Run: uv run --offline python tests/_tag_gate_workflow_fixture_check.py

The acceptance tests read the workflow files as YAML and assert on their parsed shape, so
their fixtures are whole workflows.  This script writes the workflow set the acceptance
criteria describe — a tag gate workflow, a release workflow with the `tag gate passed` job,
and ci.yml's package job with a dry run of the gate — runs the checkers the four tests run
against them, and then breaks one criterion at a time and checks that the checker whose
criterion it is fails.  It also proves the parse helpers the checkers lean on: the flag
argument parser, the env-definition collector, the runner-temp resolution and the $10
fallback.
"""

import copy
import sys
import tempfile
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_ci_workflows as T  # noqa: E402  (the checkers live in the test module)

ROOT = Path(__file__).resolve().parent.parent

TAG_GATE_YAML = """\
name: tag gate

on:
  push:
    branches: [main]
  workflow_dispatch:
    inputs:
      max_cost:
        description: Total tag gate budget in USD
        required: false
        default: "10"
        type: string

permissions:
  contents: read

concurrency:
  group: ${{ github.workflow }}-${{ github.ref }}
  cancel-in-progress: true

jobs:
  tag-gate:
    name: tag gate
    runs-on: ubuntu-latest
    timeout-minutes: 120
    steps:
      - name: Set the tag gate run directory
        run: echo "TAG_GATE_OUT=$RUNNER_TEMP/tag-gate" >> "$GITHUB_ENV"
      - uses: actions/checkout@v4
      - name: bubblewrap (sandbox tests)
        run: |
          sudo apt-get update -q && sudo apt-get install -yq bubblewrap
          # Ubuntu 24.04 runners restrict unprivileged user namespaces, which bwrap needs.
          sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0 || true
      - uses: astral-sh/setup-uv@v5
      - uses: actions/setup-node@v4
        with:
          node-version: 22
      - name: Run the tag gate
        env:
          GIT_AUTHOR_NAME: Factory Tag Gate
          GIT_AUTHOR_EMAIL: tag-gate@factory.invalid
          GIT_COMMITTER_NAME: Factory Tag Gate
          GIT_COMMITTER_EMAIL: tag-gate@factory.invalid
          MAX_COST: ${{ inputs.max_cost || 10 }}
          OPENROUTER_API_KEY: ${{ secrets.OPENROUTER_API_KEY }}
        run: uv run --locked factory tag-gate --max-cost "$MAX_COST" --out "$TAG_GATE_OUT"
      - name: Append the tag gate summary to the job summary
        if: always()
        run: |
          summary="$TAG_GATE_OUT/summary.md"
          if [[ -f "$summary" ]]; then
            cat "$summary" >> "$GITHUB_STEP_SUMMARY"
          fi
      - name: Upload the tag gate run directory
        if: always()
        uses: actions/upload-artifact@v4
        with:
          name: tag-gate
          path: ${{ env.TAG_GATE_OUT }}
"""

RELEASE_YAML = """\
name: release

on:
  push:
    tags: ["v*"]

permissions:
  contents: read

concurrency:
  group: release-${{ github.ref }}
  cancel-in-progress: false

jobs:
  verify:
    uses: ./.github/workflows/ci.yml

  tag-gate-passed:
    name: tag gate passed
    runs-on: ubuntu-latest
    permissions:
      contents: read
      checks: read
    steps:
      - name: Require a passing tag gate on the tagged commit
        env:
          GH_TOKEN: ${{ github.token }}
          GH_REPO: ${{ github.repository }}
          SHA: ${{ github.sha }}
        run: |
          runs="$(gh api "repos/$GH_REPO/commits/$SHA/check-runs?check_name=tag%20gate")"
          conclusion="$(printf '%s' "$runs" | jq -r '[.check_runs[]] | sort_by(.started_at) | last | .conclusion')"
          if [[ "$conclusion" != "success" ]]; then
            echo "::error::The tag gate has not passed on this commit. Start it with 'gh workflow run tag-gate.yml --ref main', and once it is green re-run this release with 'gh run rerun $GITHUB_RUN_ID'."
            exit 1
          fi

  publish:
    needs: [verify, tag-gate-passed]
    runs-on: ubuntu-latest
    permissions:
      contents: write
    steps:
      - uses: actions/download-artifact@v4
        with:
          name: release-packages
          path: dist
      - name: Publish GitHub release
        env:
          GH_TOKEN: ${{ github.token }}
          GH_REPO: ${{ github.repository }}
          RELEASE_TAG: ${{ github.ref_name }}
        run: gh release create "$RELEASE_TAG" dist/* --verify-tag --title "$RELEASE_TAG" --generate-notes
"""

# ci.yml with the one step t04 adds: the package job's dry run of the gate from the wheel
CI_DRY_RUN_STEP = {
    "name": "Dry-run the tag gate from the wheel",
    "working-directory": "${{ runner.temp }}/release-smoke-repo",
    "run": '"$RUNNER_TEMP/release-smoke/bin/factory" tag-gate --dry-run '
           '--out "$RUNNER_TEMP/tag-gate-dry-run"',
}


def _package_job(doc: dict) -> dict:
    return next(job for job in doc["jobs"].values()
                if job.get("name", "") == "package" or "package" == "")


def _ci_with_dry_run() -> dict:
    """The repository's ci.yml with the package job's tag gate dry run added."""
    doc = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    steps = T._job(doc, "package")["steps"]
    init = next(i for i, step in enumerate(steps)
                if step.get("name") == "Install the wheel and initialize a fresh repository")
    steps.insert(init + 1, copy.deepcopy(CI_DRY_RUN_STEP))
    return doc


def _gate_job(doc: dict) -> dict:
    return T._job(doc, "tag gate")


def _gate_env(doc: dict) -> dict:
    return _gate_job(doc)["steps"][_gate_step_index(doc)]["env"]


def _gate_step_index(doc: dict) -> int:
    job = _gate_job(doc)
    return next(i for i, step in enumerate(job["steps"]) if step is T._gate_step(job))


def _check(name: str, checker, doc: dict) -> None:
    """`checker(doc)` passes, and each of the documented mutations of `doc` fails it."""
    checker(doc)
    for label, mutate in _MUTATIONS[name].items():
        broken = copy.deepcopy(doc)
        mutate(broken)
        try:
            checker(broken)
        except AssertionError:
            continue
        raise SystemExit(f"{name}: the {label!r} mutation passed the checker")
    print(f"  {name}: ok")


def _no_dry_run(doc: dict) -> None:
    steps = T._job(doc, "package")["steps"]
    steps[:] = [step for step in steps if step.get("name") != CI_DRY_RUN_STEP["name"]]


_MUTATIONS = {
    # the shape checker: triggers, permissions, concurrency, one job, setup steps, the command
    "shape": {
        "wrong name": lambda d: d.update(name="gate"),
        "wrong timeout": lambda d: _gate_job(d).update(**{"timeout-minutes": 90}),
        "no cancel-in-progress": lambda d: d["concurrency"].update(**{"cancel-in-progress": False}),
        "ref-less concurrency group": lambda d: d["concurrency"].update(group="${{ github.workflow }}"),
        "no node setup": lambda d: _gate_job(d)["steps"].__setitem__(
            4, {"uses": "actions/setup-node@v4", "with": {"node-version": "20"}}),
        "workspace run directory": lambda d: _gate_job(d)["steps"][_gate_step_index(d)].update(
            run='uv run --locked factory tag-gate --max-cost "$MAX_COST" --out tag-gate'),
        "a second job": lambda d: d["jobs"].update(extra={"name": "tag gate"}),
    },
    # the input-and-secret checker: env plumbing, the key's scope, the identity, the after steps
    "inputs": {
        "key in the job env": lambda d: (_gate_env(d).pop("OPENROUTER_API_KEY"),
                                         _gate_job(d).setdefault("env", {}).update(
                                             **{"OPENROUTER_API_KEY": "${{ secrets.OPENROUTER_API_KEY }}"})),
        "literal cost in the script": lambda d: _gate_job(d)["steps"][_gate_step_index(d)].update(
            run='uv run --locked factory tag-gate --max-cost "${{ inputs.max_cost }}" --out "$TAG_GATE_OUT"'),
        "no $10 fallback": lambda d: (_gate_env(d).update(**{"MAX_COST": "${{ inputs.max_cost }}"}),
                                      _gate_job(d)["steps"][_gate_step_index(d)].update(
                                          run='uv run --locked factory tag-gate --max-cost "$MAX_COST"'
                                              ' --out "$TAG_GATE_OUT"')),
        "missing git identity": lambda d: _gate_env(d).pop("GIT_AUTHOR_EMAIL"),
        "summary only on success": lambda d: _gate_job(d)["steps"][_gate_step_index(d) + 1].pop("if"),
        "wrong artifact name": lambda d: _gate_job(d)["steps"][-1]["with"].update(name="tag-gate-run"),
        "artifact not under the runner temp": lambda d: _gate_job(d)["steps"][-1]["with"].update(
            path="tag-gate"),
    },
    # the release checker: the `tag gate passed` job and what publish needs
    "release": {
        "no checks permission": lambda d: T._job(d, "tag gate passed")["permissions"].update(
            **{"checks": "write"}),
        "any conclusion passes": lambda d: T._job(d, "tag gate passed")["steps"][0].update(
            run='echo ok'),
        "no re-run command": lambda d: T._job(d, "tag gate passed")["steps"][0].update(
            run=T._job(d, "tag gate passed")["steps"][0]["run"].replace("gh run rerun", "gh api")),
        "no way to start the gate": lambda d: T._job(d, "tag gate passed")["steps"][0].update(
            run=T._job(d, "tag gate passed")["steps"][0]["run"].replace(
                "gh workflow run tag-gate.yml --ref main", "run the tag gate on main")),
        "publish needs only verify": lambda d: T._job(d, "publish").update(needs=["verify"]),
    },
    # the package job checker: the dry run of the gate from the wheel
    "package": {
        "no dry run": _no_dry_run,
        "dry run from the checkout": lambda d: T._job(d, "package")["steps"].insert(
            _init_step_index(d) + 1, dict(CI_DRY_RUN_STEP, run="factory tag-gate --dry-run")),
        "before factory init": lambda d: T._job(d, "package")["steps"].insert(0, dict(CI_DRY_RUN_STEP)),
    },
}


def _init_step_index(doc: dict) -> int:
    steps = T._job(doc, "package")["steps"]
    return next(i for i, step in enumerate(steps)
                if step.get("name") == "Install the wheel and initialize a fresh repository")


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="tag-gate-workflow-") as tmp:
        gate = yaml.safe_load(TAG_GATE_YAML)
        release = yaml.safe_load(RELEASE_YAML)
        ci = _ci_with_dry_run()
        root = Path(tmp)

        # the YAML fixtures are what the checkers parse: a workflow file each, on disk
        for name, doc in (("tag-gate.yml", gate), ("release.yml", release), ("ci.yml", ci)):
            (root / name).write_text(yaml.safe_dump(doc, sort_keys=False))
        assert yaml.safe_load((root / "tag-gate.yml").read_text())["name"] == "tag gate"
        assert len(yaml.safe_load((root / "ci.yml").read_text())["jobs"]) == 3

        # ------------------------------------------------- the parse helpers the checkers use
        assert T._argument('gate --max-cost "$MAX_COST" --out "$TAG_GATE_OUT"', "--out") \
            == '"$TAG_GATE_OUT"'
        assert T._argument("gate --max-cost 10", "--max-cost") == "10"
        assert T._argument("gate", "--out") == ""
        assert T._identifiers("${{ env.TAG_GATE_OUT }}/summary.md") == {"TAG_GATE_OUT", "summary", "md"}
        definitions = T._env_definitions(_gate_job(gate))
        assert definitions["TAG_GATE_OUT"] == "$RUNNER_TEMP/tag-gate"
        assert T._under_runner_temp('"$TAG_GATE_OUT"', definitions)
        assert not T._under_runner_temp('"$GITHUB_WORKSPACE/tag-gate"', definitions)
        assert not T._under_runner_temp('"$TAG_GATE_IN"', definitions)
        assert T._default_cap("${{ inputs.max_cost || 10 }}", 'run --max-cost "$MAX_COST"', "MAX_COST")
        assert T._default_cap("${{ inputs.max_cost }}", 'run --max-cost "${MAX_COST:-10}"', "MAX_COST")
        for not_a_fallback in ("${{ inputs.max_cost }}", "${{ inputs.max_cost || 20 }}"):
            assert not T._default_cap(not_a_fallback, 'run --max-cost "$MAX_COST"', "MAX_COST")
            assert not T._default_cap(not_a_fallback, 'run --max-cost "${MAX_COST:-5}"', "MAX_COST")

        # ------------------------------------- a compliant workflow set passes every checker
        _check("shape", T._check_gate_shape, gate)
        _check("inputs", T._check_gate_inputs, gate)
        _check("release", T._check_release_gate, release)
        _check("package", T._check_package_dry_run, ci)

        # the identity the inputs checker returns lets git commit with no runner config
        identity = T._check_gate_inputs(gate)
        assert set(identity) == set(T.IDENTITY) and all(identity.values())
        print("fixture check ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
