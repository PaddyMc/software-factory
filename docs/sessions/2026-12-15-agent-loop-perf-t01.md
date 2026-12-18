# agent-loop-perf-t01 — 2026-12-15

## What changed

- Added `benchmarks/agent-loop/export.py`, an offline exporter that validates all
  pinned commit objects before writing, enforces the base as the reference's
  first parent, extracts selected base blobs and reference overlays, preserves
  symlinks/executable modes, and verifies held-out digests. It copies no Git
  metadata and requires no network or model.
- Added the three native cases under `benchmarks/agent-loop/cases/`:
  - `pr-descriptions-t01` → `loop-prbody` / `loop-prbody-t01` (`15df83c` → `33e7a89`)
  - `loop-pytest-t01` → `loop-pytest` / `loop-pytest-t01` (`d2e5876` → `d010ab8`)
  - `loop-spec-t01` → `loop-spec` / `loop-spec-t01` (`57e5ad2` → `23ec03a`)
- Each case contains its selected historical `factory/` and `tests/` source
  tree, stable manifest, visible/project test commands, independent stdlib
  held-out checks, exact reference overlay, and a plausible wrong overlay. Base
  fails behaviorally, reference and visible checks pass, and wrong answers are
  rejected. The spec case also extracts only chapter 09, not historical session
  logs or later commits.
- Documented the task-ID mapping and offline export flow in
  `benchmarks/agent-loop/README.md`.
- Updated `factory/bench/cases.py` so `load_cases` accepts one suite path as
  well as directory iterables, and repeated materialization resets/reuses a
  cell without changing its deterministic base commit.
- Updated `factory/bench/run.py` to name missing custom locked dependency
  sources before model construction, retain optional default toolchain source
  behavior, and keep `wrong/` out of dependency and sandbox exposure checks.

## Files

- `benchmarks/agent-loop/export.py`
- `benchmarks/agent-loop/README.md`
- `benchmarks/agent-loop/cases/{loop-prbody,loop-pytest,loop-spec}/`
- `factory/bench/cases.py`
- `factory/bench/run.py`
- `docs/sessions/2026-12-15-agent-loop-perf-t01.md`

The locked acceptance test file was not modified.

## Commands run

- `uv run --offline pytest -q tests/test_loop_perf_cases.py` — **6 passed**
- `uv run --offline pytest -q tests/test_loop_perf_cases.py::test_pinned_cases_export_reproducibly tests/test_loop_perf_cases.py::test_base_reference_and_wrong_answer tests/test_loop_perf_cases.py::test_answers_and_future_commits_stay_out_of_the_cell` — **3 passed**
- `uv run --offline pytest -q tests/test_bench_cases.py` — **62 passed**
- `uv run --offline pytest -q tests/test_loop_perf_cases.py::test_missing_prerequisites_are_named_before_any_model_call tests/test_bench.py::test_parallel_cells_run_at_once_and_all_finish tests/test_bench.py::test_parallel_runs_keep_to_the_budget tests/test_bench.py::test_a_crashed_cell_process_is_recorded_as_an_error tests/test_bench_mine.py::test_mined_cells_write_only_a_private_copy_of_the_dependency_cache` — **5 passed**
- `uv run pytest -q` — **944 passed**
- `git diff --check` — **exit 0**

## Attempt 2 gate revalidation

The reported synthetic wrong-answer failure was reproduced as a passing test in
isolation and within the complete locked file. Inspection confirmed that the
exporter emits distinct base, reference, and wrong implementations. No source
fix was needed for the non-reproducing failure; the required gates were rerun:

- `uv run --offline pytest -q tests/test_loop_perf_cases.py::test_a_synthetic_case_rejects_its_wrong_answer_offline` — **1 passed**
- `uv run --offline pytest -q tests/test_loop_perf_cases.py` — **6 passed**
- `uv run pytest -q` — **944 passed**
- Exact three-test acceptance command — **3 passed**
- `uv run --offline pytest -q tests/test_bench_cases.py` — **62 passed**

## Attempt 3 CI fix

Repeated execution reproduced the synthetic reference failure: `copytree` preserved an
identical mtime on the same-size base and reference implementations, so Git occasionally
committed only the reference's extra file and left the base implementation in the commit.
`materialize` now gives starting-tree files a fixed old mtime before indexing them, without
changing their bytes or deterministic commit IDs. A regression in
`tests/test_bench_cases.py` fails with an empty cached diff before the fix and passes after it.

Files changed by this fix: `factory/bench/cases.py`, `tests/test_bench_cases.py`, and this log.

- New same-size preserved-mtime regression — **1 passed** (failed before the fix)
- Exact synthetic CI test, 40 consecutive fresh runs — **40 passed**
- Exact three-test acceptance command — **3 passed**
- `uv run --offline pytest -q tests/test_bench_cases.py` — **63 passed**
- `uv run --locked pytest -q -rs tests` — **945 passed**
- `uv run --offline python -m py_compile factory/bench/cases.py tests/test_bench_cases.py` — **exit 0**
- `git diff --check` — **exit 0**
