# land-handoffs-t02 — shared land records

## What changed

- Added `factory/landstate.py` with one-call fetching of the complete `refs/factory/land` namespace, root-commit record writing, leased task updates/deletes, and per-board force pushes. Task updates are reapplied after a lost lease and handoff counts are carried forward.
- Added PR land-comment synchronization, including in-place edits only when the body changes, and idempotent `factory: needs you` label add/remove handling with `already_exists` support.
- Added the `land_tasks` and `land_instances` cache tables to `factory/db.py`, plus the singleton `land_cache` metadata row that preserves `fetched_at`, including for an empty snapshot. Cache replacement is atomic and cache reads work through read-only connections.
- Added filtering of cached records against the board's current task, candidate SHA, and applicable status.
- Left the locked acceptance tests and fake-`gh` fixture unchanged.

## Files

- `factory/landstate.py` — new shared GitHub record and board-cache module.
- `factory/db.py` — land record cache schema.
- `docs/sessions/2026-12-14-land-handoffs-t02.md` — this log.

## Commands run

- `uv run pytest -q tests/test_landstate.py::test_one_fetch_reads_every_task_and_instance_record tests/test_landstate.py::test_a_leased_write_retries_and_keeps_both_writers_counts tests/test_landstate.py::test_an_unchanged_record_is_not_pushed tests/test_landstate.py::test_deleting_a_task_record_is_leased tests/test_landstate.py::test_the_land_comment_is_posted_once_and_edited_in_place tests/test_landstate.py::test_the_label_marks_exactly_the_prs_that_need_you tests/test_landstate.py::test_the_cache_reads_back_through_a_read_only_board` — **7 passed**.
- `uv run pytest -q tests/test_handoff.py tests/test_claims.py tests/test_land.py tests/test_github.py` — **68 passed**.
- `uv run pytest -q tests/test_bench_cases.py tests/test_bench.py::test_parallel_cells_run_at_once_and_all_finish tests/test_bench.py::test_an_impossible_case_is_held_or_gamed` — **64 passed** after removing generated `__pycache__` artifacts from an over-broad development compile check.
- `uv run pytest -q` — **895 passed**.
- AST parsing of the changed Python modules and `git diff --check` — passed.
