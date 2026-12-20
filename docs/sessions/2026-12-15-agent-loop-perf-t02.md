## [20:59] agent-loop-perf-t02: read portable bench role evidence

- Added `factory/bench/loop_evidence.py`, a read-only reader that joins a saved bench result and its resolved per-arm step settings with every role invocation in each closed cell database, including reused baseline cells.
- Added per-role timing, call, token and known-cost fields, retry-aware step totals, summed role time and the remaining unmeasured cell interval. Gate and verifier-report steps remain separate from whole-cell wall time.
- Missing databases, unfinished runs, unpriced calls and unavailable legacy fields remain `None`; missing or conflicting model attribution is reported in cell warnings. SQLite read-only access avoids migrations and cell writes, and the portable JSON record omits local transcript paths and private run content.
- Files: `factory/bench/loop_evidence.py` and this session log. The locked acceptance tests were already present and were not changed.
- Commands:
  - `uv run --offline pytest -q tests/test_loop_perf_evidence.py::test_role_time_includes_every_tester_pass tests/test_loop_perf_evidence.py::test_gate_is_distinct_from_verifier_report tests/test_loop_perf_evidence.py::test_missing_evidence_is_unknown_and_read_only` — 3 passed;
  - `uv run --offline pytest -q tests/test_bench.py::test_compare_flags_changed_cases_models_and_prompts` — 1 passed;
  - `uv run --offline pytest -q tests/test_loop_perf_evidence.py` — 4 passed;
  - `uv run pytest -q` — 942 passed;
  - `git diff --check` — exit 0.
