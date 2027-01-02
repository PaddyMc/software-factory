# agent-loop-perf-t04 — 2026-12-15

## What changed

- Added `benchmarks/agent-loop/run.py`, a preview/live/offline-report driver for the paired
  agent-loop evaluation. It pins both revisions, resolves role models, limits and prompt
  hashes in separate arm checkouts, freezes the three-case suite, preflights both arms, and
  runs 36 serial counterbalanced native bench cells with publication disabled.
- Added explicit shared-budget accounting, cached-price validation, equally seeded per-arm
  offline state, separate native cell evidence, interruption/exhaustion records, fresh
  confirmation windows, offline verdict recomputation, and a non-blocking per-driver run lock.
- Added `docs/agent-loop-perf.md` with operating commands, exit codes, provider-side ceiling
  setup, confirmation/reporting, evidence layout, baseline reproduction and opt-in scheduling.

## Files

- `benchmarks/agent-loop/run.py` (new)
- `docs/agent-loop-perf.md` (new)
- `docs/sessions/2026-12-15-agent-loop-perf-t04.md` (new)

## Commands run

- `uv run --offline pytest -q tests/test_loop_perf_run.py::test_preview_resolves_both_real_configurations_without_calls` — exit 0.
- `uv run --offline pytest -q tests/test_loop_perf_run.py::test_run_and_report_use_the_same_recorded_cells` — exit 0.
- `uv run --offline pytest -q tests/test_loop_perf_run.py::test_budget_and_interruption_cannot_turn_green` — exit 0.
- `uv run --offline pytest -q tests/test_loop_perf_run.py::test_schedule_overlap_does_not_start_a_second_run` — exit 0.
- `uv run --offline pytest -q tests/test_loop_perf_run.py` — exit 0, 4 passed.
- `uv run --offline pytest -q tests/test_loop_perf_run.py::test_preview_resolves_both_real_configurations_without_calls tests/test_loop_perf_run.py::test_run_and_report_use_the_same_recorded_cells tests/test_loop_perf_run.py::test_budget_and_interruption_cannot_turn_green tests/test_loop_perf_run.py::test_schedule_overlap_does_not_start_a_second_run` — exit 0, 4 passed.
- `uv run pytest -q` — exit 0, 971 passed.
