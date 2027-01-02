# compact-status-t01 — 2026-12-14

## What changed

- Added `factory status -v` / `--verbose`; plain status is now compact, while verbose output, a named plan and JSON retain every selected row.
- Added the shared `observe.needs_attention` predicate for active, dead, PR, problem, ready and claimed queued rows, without readiness checks on finished rows.
- Grouped wholly finished plans on one `done:` line and counted every omitted row in the closing hidden line.
- Documented compact status, claims, verbose output, named plans and JSON in the README, reference, spec and both identical factory-ops skill copies.
- Left the locked acceptance tests, including the two pipeline call sites now using `-v`, unchanged.
- Synchronized both factory-ops troubleshooting copies with the upstream `factory start --network` wording, clearing the installed/template parity CI failure.

## Files

- `factory/cli.py`
- `factory/observe.py`
- `README.md`
- `docs/reference.md`
- `docs/spec/07-spec.txt`
- `.claude/skills/factory-ops/SKILL.md`
- `factory/templates/skills/factory-ops/SKILL.md`
- `.claude/skills/factory-ops/references/troubleshooting.md`
- `factory/templates/skills/factory-ops/references/troubleshooting.md`
- `docs/sessions/2026-12-14-compact-status-t01.md` (new)

## Verification

- `uv run pytest -q tests/test_status.py::test_plain_status_lists_only_tasks_that_need_attention tests/test_status.py::test_finished_plans_share_one_done_line tests/test_status.py::test_verbose_status_lists_every_task tests/test_status.py::test_a_named_plan_and_json_list_every_task` — 4 passed (exit 0).
- `uv run pytest -q tests/test_pipeline.py::test_sync_loads_backlog_with_readiness tests/test_dev_lifecycle.py::test_a_plan_reaches_the_release_branch_through_dev tests/test_claims_refresh.py::test_readiness_names_the_board_holding_a_claim` — 3 passed (exit 0).
- `uv run pytest -q tests/test_observe.py tests/test_worker_status.py tests/test_templates.py tests/test_spec_t04.py` — 88 passed (exit 0).
- `uv run pytest -q` — 886 passed (exit 0).
- `git diff --check` — exit 0.
- Installed and template factory-ops skill copies compared byte-identical.
- `uv run --locked pytest -q -rs tests/test_templates.py::test_this_repository_uses_the_factory_it_ships` — 1 passed (exit 0).
- `uv run --locked pytest -q -rs tests` on the reconstructed CI merge with upstream `b8e9281` — 887 passed (exit 0).
