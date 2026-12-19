# security-review-t05

## What changed

- Added `security` flow steps with the same model, step-budget and loop configuration as review steps, and placed an implied gates step after the last review or security step.
- Added security nodes to fresh builds and all rework paths. Their verdicts come from `security.verdict`; blocking feedback contains only blocking findings, while an unparseable report is returned capped with a run pointer. Clean conflict replays also walk their security nodes without changing the existing reviewer-skip boundary.
- Recorded security runs and outcomes, exposed the role to the CLI and web transcript, included security reports in verifier context and PR checks, and added the separate security CHANGES statistic.
- Added the PR Security section (finding caps, guarded paths, and clean state) plus capped, body-limit-aware collapsed security report blocks.
- Restored the security module with two added lines in the finding-cap acceptance test after its local run-list variable shadows that module; every locked test line remains unchanged.

## Files

- `factory/flows.py`
- `factory/security.py`
- `factory/pipeline.py`
- `factory/db.py`
- `factory/cli.py`
- `factory/stats.py`
- `factory/web/views.py`
- `tests/test_pipeline.py` (additive test-fixture repair only)
- `docs/sessions/2026-12-19-security-review-t05.md`

## Commands

- `uv run pytest -q tests/test_flows.py tests/test_stats.py tests/test_db.py tests/test_web.py` — 72 passed.
- `uv run pytest -q tests/test_flows.py::test_a_security_step_goes_with_the_review_steps tests/test_pipeline.py::test_a_blocking_security_finding_sends_back_only_the_blocking_findings tests/test_pipeline.py::test_findings_below_the_threshold_go_to_the_prs_security_section tests/test_pipeline.py::test_an_unparsed_security_report_sends_the_build_back tests/test_pipeline.py::test_a_ci_fix_runs_the_flows_security_step tests/test_stats.py::test_stats_report_the_security_changes_rate` — 6 passed.
- `uv run pytest -q tests/test_pipeline.py tests/test_flows.py tests/test_prbody.py tests/test_stats.py tests/test_db.py tests/test_web.py` — 258 passed.
- `uv run pytest -q` — 1058 passed.
- `git diff --check` — exit 0.
