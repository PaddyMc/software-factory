# security-review-t05

## What changed

- Added `security` to flow parsing and ordering, including implicit gates after the last review or security step.
- Ran security nodes in flow order on fresh candidates and build reworks. Security findings are parsed in the pipeline: blocking-only feedback rebuilds the candidate, while other findings proceed to verification and the PR.
- Recorded security runs and outcomes, exposed the role to `show`, `trace`, `transcript`, and the web UI, and added its CHANGES rate to stats.
- Added security reports to the verifier brief and PR body, with visible capped findings, guarded-path disclosure, collapsible reports, and body-limit shrinking.
- Added `security.PR_FINDINGS` and kept human-review rework feedback out of the security prompt.
- Added two additive-only scripted-test setup entries: a fake-model security prompt and a CI-fix builder that actually applies the requested greeting change. No locked test line was changed or removed.
- Added end-to-end conflict-resolution coverage proving security runs before gates after both an agent-resolved conflict and a clean replay, with no builder on the clean replay.

## Files

- `factory/cli.py`
- `factory/db.py`
- `factory/flows.py`
- `factory/pipeline.py`
- `factory/prbody.py`
- `factory/security.py`
- `factory/stats.py`
- `factory/web/views.py`
- `tests/test_pipeline.py`
- `docs/sessions/2026-12-28-security-review-t05.md`

## Commands run

- `uv run pytest -q` — exit 0, 1137 passed.
- `uv run pytest -q tests/test_flows.py::test_a_security_step_goes_with_the_review_steps tests/test_pipeline.py::test_a_blocking_security_finding_sends_back_only_the_blocking_findings tests/test_pipeline.py::test_findings_below_the_threshold_go_to_the_prs_security_section tests/test_pipeline.py::test_an_unparsed_security_report_sends_the_build_back tests/test_pipeline.py::test_a_ci_fix_runs_the_flows_security_step tests/test_stats.py::test_stats_report_the_security_changes_rate` — exit 0, 6 passed.
- `uv run pytest -q tests/test_pipeline.py tests/test_flows.py tests/test_prbody.py tests/test_stats.py tests/test_db.py tests/test_web.py` — exit 0, 262 passed.
- `git diff --check` — exit 0.
- `uv run pytest -q tests/test_pipeline.py::test_a_conflict_resolution_runs_security_even_when_the_replay_is_clean` — exit 0, 1 passed.
- Attempt 2 contract targets — exit 0, 6 passed; pipeline/flows/PR/stats/DB/web suites — exit 0, 263 passed.
- Attempt 2 `uv run pytest -q` — exit 0, 1152 passed.
