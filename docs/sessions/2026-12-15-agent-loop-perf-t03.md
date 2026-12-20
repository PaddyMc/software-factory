## [22:40] agent-loop-perf-t03: offline paired-window verdicts

- Added `factory/bench/loop_verdict.py`, a deterministic offline decision-rule implementation for independent default and strict comparisons.
- The verdict validates complete, sandboxed, matched workloads and run settings; rejects interrupted, incomplete, duplicated, missing and reused evidence; and requires fresh comparable run IDs and settings for confirmation windows. Credible candidate false passes, repeated solve losses and confirmed slowdowns take precedence over timing or cost improvements.
- Added per-case paired-solve medians, ratios and signed time deltas, flow-level three-case medians with inclusive slowdown thresholds, all-spend cost per solve with explicit unavailable values, and step-time attribution over paired solves. Outputs include decisive reasons and remain JSON-compatible without mutating the saved samples.
- Files: `factory/bench/loop_verdict.py` and this session log. The locked acceptance tests were not changed.
- Commands:
  - `uv run --offline pytest -q tests/test_loop_perf_verdict.py` — 6 passed;
  - `uv run --offline pytest -q tests/test_loop_perf_verdict.py::test_quality_precedes_speed tests/test_loop_perf_verdict.py::test_slowdown_needs_two_independent_windows tests/test_loop_perf_verdict.py::test_incomplete_or_unmatched_evidence_is_inconclusive tests/test_loop_perf_verdict.py::test_fast_failures_never_improve_latency` — 4 passed;
  - `uv run pytest -q` — 948 passed;
  - `uv run --offline python -m py_compile factory/bench/loop_verdict.py` — exit 0;
  - `git diff --check` — exit 0.
