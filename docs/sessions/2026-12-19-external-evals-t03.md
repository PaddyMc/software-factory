# external-evals-t03 — 2026-12-19

## What changed

- Added `factory bench prepare --source FILE --month YYYY-MM --out DIR [--instances ID ...]` for local SWE-rebench JSONL/JSON-list sources. It validates rows and patches, inspects or pulls images, copies the `/testbed` working tree, applies hidden and gold patches at `base_commit`, writes the case and suite manifests, checks every case, publishes only sound cases, and short-circuits an identical subsequent invocation.
- Added the swe-rebench template/base/gold checks to `factory bench check`, with no mutants. Prepared cases' narrow hidden test selection now explicitly runs any listed PASS_TO_PASS node ids absent from that output before grading.
- Left both locked acceptance-test files unchanged.

## Files

- `factory/bench/prepare.py` (new)
- `factory/bench/swe_rebench.py`
- `factory/bench/check.py`
- `factory/bench/run.py`
- `factory/cli.py`
- `docs/sessions/2026-12-19-external-evals-t03.md` (new)

## Commands

- `uv run python -m compileall -q factory` — passed.
- The contract's nine-test `tests/test_bench_swe_rebench.py` selection — exit 1: **8 passed, 1 failed**. Every implementation-dependent assertion passed; the failure is the locked fixture contradiction below.
- `uv run pytest -q tests/test_bench_check.py tests/test_bench_swe_rebench.py` — exit 1: **39 passed, 1 failed**, the same locked fixture contradiction.
- `uv run pytest -q tests/test_bench_check.py tests/test_bench_swe_rebench.py -k 'not prepared_cases_are_holdout_in_the_suite_manifest'` — exit 0: **39 passed, 1 deselected**.
- `uv run pytest -q` — exit 1: **1028 passed, 23 failed**. One failure is the locked fixture contradiction; the other 22 were shipped-fixture integrity failures after test execution wrote ignored `__pycache__`/`.pyc` files into those fixtures. Those generated files were removed with a scoped `git clean -fdX factory/bench/fixtures tests/bench_cases`; no tracked fixture was changed.

## Blocker in the locked acceptance test

`test_prepared_cases_are_holdout_in_the_suite_manifest` derives `ids` solely with its own `_case_id`, then asserts that one of those two IDs has `sha256(id).digest()[0] < 77`. The actual first bytes are:

- `rebench-demo-alpha-1`: **115**
- `rebench-0b01001001-spectree-64-with-a-very-long-instanc-2d56bb96`: **99**

Consequently `ruled` is `{'rebench-demo-alpha-1': 'holdout', 'rebench-0b01001001-spectree-64-with-a-very-long-instanc-2d56bb96': 'holdout'}` and `assert "dev" in ruled.values()` cannot pass for any implementation that uses the contract's case-id algorithm. The implementation writes both entries with split `holdout` as required; the test fails before it examines that split.
