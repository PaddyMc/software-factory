# external-evals-t03 — 2026-12-19

## What changed

- Added `factory bench prepare --source FILE --month YYYY-MM --out DIR [--instances ID ...]` for local SWE-rebench JSONL/JSON-list sources. It validates rows and patches, inspects or pulls images, copies the `/testbed` working tree, applies hidden and gold patches at `base_commit`, writes the case and suite manifests, checks every case, publishes only sound cases, and short-circuits an identical subsequent invocation.
- Added the swe-rebench template/base/gold checks to `factory bench check`, with no mutants. Prepared cases' narrow hidden test selection explicitly runs any listed PASS_TO_PASS node ids absent from that output before grading.
- Added a third row to the holdout manifest test using additions only. `demo__beta-4` has case-id hash byte 21, so the test now genuinely exercises the documented case that the mine rule would assign to dev while prepare must assign to holdout. No locked line was changed or removed.
- Removed ignored bytecode under shipped bench fixtures left by recursively running `compileall` over `factory/`; no tracked fixture changed.

## Files

- `factory/bench/prepare.py` (new)
- `factory/bench/swe_rebench.py`
- `factory/bench/check.py`
- `factory/bench/run.py`
- `factory/cli.py`
- `tests/test_bench_swe_rebench.py` (additions only)
- `docs/sessions/2026-12-19-external-evals-t03.md` (new)

## Commands

- The contract's nine-test `tests/test_bench_swe_rebench.py` selection — exit 0: **9 passed**.
- `uv run pytest -q tests/test_bench_check.py tests/test_bench_swe_rebench.py` — exit 0: **40 passed**.
- `uv run pytest -q` — exit 0: **1051 passed**.
- `git diff --check` — exit 0.
