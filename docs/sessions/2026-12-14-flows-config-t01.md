# Session: flows-config-t01 — configure every task flow

## What changed

- Replaced the code-defined default and strict flows with the single build → review → gates `FALLBACK`; configs without `flows:` receive that flow, while `flows:` entries are kept exactly as configured and require `flow:`.
- Made default and strict ordinary flow names, preserved the separate fix flow and its prompt/web selection, defaulted pipeline options to the fallback, and recorded fallback runs in the run log.
- Wrote this repository's default and strict flows into `.factory/config.yaml` beside gates-first and lean. The shipped template keeps equivalent flow examples commented, while `factory init` writes default and strict into a newly created config so existing init end-to-end runs keep their flow.
- Updated the architecture, reference, normative spec, and both identical factory-ops skill copies for configured flows and the fallback. Made the land-fix end-to-end fixture's default flow explicit.

## Files changed

- `.factory/config.yaml`
- `.claude/skills/factory-ops/SKILL.md`
- `docs/architecture.md`
- `docs/reference.md`
- `docs/spec/03-spec.txt`
- `docs/sessions/2026-12-14-flows-config-t01.md`
- `factory/cli.py`
- `factory/config.py`
- `factory/flows.py`
- `factory/pipeline.py`
- `factory/scaffold.py`
- `factory/templates/config.yaml`
- `factory/templates/skills/factory-ops/SKILL.md`
- `factory/web/server.py`
- `factory/web/views.py`
- `tests/test_land_fix.py`

## Commands run

- `uv run pytest -q tests/test_flows.py::test_without_flows_the_fallback_is_build_then_review tests/test_flows.py::test_default_and_strict_are_ordinary_flow_names tests/test_flows.py::test_flows_without_flow_are_refused tests/test_flows.py::test_this_repository_writes_out_todays_default_and_strict tests/test_flows.py::test_the_template_flows_parse_when_uncommented` — exit 0, **5 passed**.
- `uv run pytest -q tests/test_pipeline.py::test_a_repository_without_flows_runs_build_review_and_gates` — exit 0, **1 passed**.
- `uv run pytest -q tests/test_flows.py tests/test_config.py tests/test_pipeline.py tests/test_candidates.py tests/test_bench.py tests/test_templates.py tests/test_scheduler.py tests/test_loop.py tests/test_prove.py tests/test_lander.py` — exit 0, **329 passed**.
- `uv run pytest -q tests/test_web.py::test_a_run_needs_a_valid_cost_cap_and_limits tests/test_land_fix.py::test_land_fixes_and_lands_every_blocked_pr` — exit 0, **2 passed**.
- `uv run pytest -q tests/test_web.py::test_running_tasks_show_their_step_activity_and_quiet_time` — exit 0, **1 passed** (targeted rerun of a timing-sensitive full-suite failure).
- `uv run pytest -q` — exit 0, **886 passed**.
- `cmp -s factory/templates/skills/factory-ops/SKILL.md .claude/skills/factory-ops/SKILL.md` — exit 0; the skill copies are identical.
- `git diff --check` — exit 0.
