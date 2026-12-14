# land-handoffs-t01 — shared land handoff catalogue and records

## What changed

- Added the complete PR and board case catalogues, with the design's fixed reasons, PR-number substitution and task-specific next-step commands.
- Added immutable `Counts`, `Handoff` and `Instance` value records, tolerant JSON round trips, high-water count carrying, instance liveness and board-case selection.
- Added stacked-PR ancestry, terminal needs-you blocks and PR comment bodies. The module only transforms supplied values; it performs no git, GitHub or database operations and has no new callers.
- Synchronized the shipped and installed `factory-ops` troubleshooting guidance with the current base's `--network-for` and `--network` wording, fixing the template-parity CI failure on the PR merge tree.

## Files

- `factory/handoff.py`
- `factory/templates/skills/factory-ops/references/troubleshooting.md`
- `.claude/skills/factory-ops/references/troubleshooting.md`
- `docs/sessions/2026-12-14-land-handoffs-t01.md`

The locked `tests/test_handoff.py` acceptance file was not edited.

## Commands run

- `uv run pytest -q tests/test_handoff.py::test_every_case_says_why_and_what_you_do tests/test_handoff.py::test_records_round_trip_and_ignore_unknown_keys tests/test_handoff.py::test_carry_keeps_since_and_never_lowers_a_count tests/test_handoff.py::test_board_cases_follow_the_running_instances tests/test_handoff.py::test_stack_above_lists_every_pr_stacked_on_a_task tests/test_handoff.py::test_the_block_and_the_comment_name_why_do_and_blocks` — exit 0, 6 passed.
- `uv run pytest -q tests/test_handoff.py` — exit 0, 6 passed.
- `uv run pytest -q tests/test_land.py tests/test_observe.py` — exit 0, 39 passed.
- `uv run pytest -q` — exit 0, 888 passed.
- `uv run python -m py_compile factory/handoff.py` — exit 0.
- `uv run pytest -q tests/test_templates.py::test_this_repository_uses_the_factory_it_ships` — reproduced the CI failure against a reconstructed `origin/dev` merge tree before the fix; exit 0, 1 passed on the branch and merge tree after the fix.
- `uv run --locked pytest -q -rs tests` — exit 0, 888 passed.
- `git diff --check` — exit 0.
