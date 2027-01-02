# land-handoffs-t07

## What changed

- Refreshes on land-enabled boards now fetch and cache every shared land record after the existing reconciliation; fetch failures warn without replacing the cache.
- `factory status` now shows recent cached land instances, board and task handoffs that need attention, current-record suffixes on open-PR task lines, and per-task records in `--json` output. Read-only status/show config discovery walks parent directories instead of invoking git.
- `factory show` renders the current land handoff and its counts between task fields and runs.
- Existing plain-status regression tests now run from a temporary no-land directory so they do not inherit this checkout's `land:` configuration.

## Files

- `factory/cli.py`
- `factory/observe.py`
- `tests/test_status.py`
- `tests/test_observe.py`
- `tests/test_worker_status.py`
- `docs/sessions/2026-12-16-land-handoffs-t07.md`

## Commands run

- `uv run pytest -q tests/test_status_land.py::test_refresh_caches_every_lands_records tests/test_status_land.py::test_status_starts_with_a_line_per_land tests/test_status_land.py::test_status_lists_what_needs_you_before_the_plans tests/test_status_land.py::test_pr_task_lines_show_their_record tests/test_status_land.py::test_show_prints_the_land_record tests/test_status_land.py::test_json_rows_carry_the_land_record tests/test_status_land.py::test_status_without_land_is_unchanged` — 7 passed.
- `uv run pytest -q tests/test_status.py tests/test_observe.py tests/test_worker_status.py tests/test_pipeline.py tests/test_dev_lifecycle.py` — 138 passed.
- `uv run pytest -q` — 996 passed.
