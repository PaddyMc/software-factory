# external-evals-t04 — 2026-12-28

## What changed

- `factory bench report` now gives each SWE-rebench variant its resolved count over every planned cell, an all-cell case-clustered bootstrap interval, false-pass and regression counts, and cost and minutes per task. Prepared suites also report their month, month rows, resolved count over those rows, and refused instances grouped by reason; the same data is available under `swe_rebench` in `--json`.
- Added an all-cell case-clustered bootstrap helper to bench statistics without changing the eligible-cell rates used elsewhere. Runs now retain their suite path so reports can find `prepare.json`, with ledger lookup retained for older runs.
- Added `factory bench export RUN --out FILE [--variant ID]`, writing one SWE-bench prediction per SWE-rebench case from repeat 1. Verified outcomes export `patch.diff`; unverified outcomes export an empty patch. Empty and ambiguous exports are refused with a reason.

## Files

- `factory/bench/report.py`
- `factory/bench/stats.py`
- `factory/bench/export.py` (new)
- `factory/bench/run.py`
- `factory/cli.py`
- `docs/sessions/2026-12-28-external-evals-t04.md` (new)

## Commands

- `uv run pytest -q tests/test_bench_swe_rebench.py::test_report_counts_resolved_over_every_task tests/test_bench_swe_rebench.py::test_report_shows_the_month_and_its_refused_tasks tests/test_bench_swe_rebench.py::test_export_writes_swe_bench_predictions tests/test_bench_swe_rebench.py::test_export_refuses_a_run_without_swe_rebench_cells` — exit 0: **4 passed**.
- `uv run pytest -q tests/test_bench.py tests/test_bench_stats.py tests/test_bench_swe_rebench.py` — exit 0: **96 passed**.
- `uv run pytest -q` — exit 0: **1132 passed**.
- `git diff --check` — exit 0.
