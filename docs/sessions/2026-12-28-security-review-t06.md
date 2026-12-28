# security-review-t06 — the secure flow template and run checks

Added the commented `secure` flow to the shipped config template, with plan, build, gates, review,
security and verify steps. `factory run` now rejects a configured threat model that is not a file in
the main checkout for both task and plan runs. Task runs also log and print warnings when a security
step has no `security:` configuration or shares a build step's resolved model; these warnings do not
stop the run.

## Files

- `factory/templates/config.yaml` — commented `secure` flow definition.
- `factory/cli.py` — threat-model preflight check and security flow warnings.
- `docs/sessions/2026-12-28-security-review-t06.md` — this session log.

## Commands

- The focused acceptance command initially selected 7 tests with 1 failure and 6 passes; after the
  implementation it passed: **7 passed**.
  `uv run pytest -q tests/test_flows.py::test_the_template_offers_the_secure_flow tests/test_pipeline.py::test_the_secure_flow_gates_reviews_and_security_reviews_before_a_pr tests/test_pipeline.py::test_a_missing_threat_model_is_refused_before_any_work tests/test_pipeline.py::test_a_security_step_without_security_config_is_warned_about tests/test_pipeline.py::test_a_security_step_on_the_builders_model_is_warned_about tests/test_pipeline.py::test_an_unknown_flow_is_refused_before_any_work tests/test_scheduler.py::test_a_plan_run_passes_its_flow_to_each_task`
- `uv run pytest -q tests/test_flows.py tests/test_pipeline.py tests/test_scheduler.py` —
  **176 passed**.
- `uv run pytest -q` — **1142 passed**.
- `git diff --check` — passed.
