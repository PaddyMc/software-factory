# external-evals-t03 — 2026-12-19

## What changed

- Added `factory bench prepare --source FILE --month YYYY-MM --out DIR [--instances ID ...]` for local SWE-rebench JSONL/JSON-list sources. It validates rows and patches, inspects or pulls images, copies the `/testbed` working tree, applies hidden and gold patches at `base_commit`, writes the case and suite manifests, checks every case, publishes only sound cases, and short-circuits an identical clean invocation.
- Prepared case titles, goals, non-goals, acceptance criteria, requirements, sandbox settings and guidance now follow the plan's case section, including the installed-and-offline environment guidance. Repository files stream through one tar archive per image, preserving executable modes and symlinks.
- Suite entries use the evals-t04 `merged_at` field with the row's `created_at`. The manifest test's split guard now follows `mine._split` (low hashes are holdout, the rest dev) using additions only; no locked acceptance-test line changed or disappeared.
- Identical reruns with previous refusals retry those rows so transient image failures are recoverable; clean reruns still change no file.
- Added the swe-rebench template/base/gold checks to `factory bench check`, with no mutants. Prepared cases' narrow hidden test selection explicitly runs any listed PASS_TO_PASS node ids absent from that output before grading.
- Added regressions for exact plan metadata/guidance, the holdout manifest date and split rule, archive mode/symlink preservation, and transient-refusal retries.

## Files

- `factory/bench/prepare.py` (new)
- `factory/bench/swe_rebench.py`
- `factory/bench/check.py`
- `factory/bench/run.py`
- `factory/cli.py`
- `tests/test_bench_swe_rebench.py` (additions only relative to the locked test commit)
- `docs/sessions/2026-12-19-external-evals-t03.md` (new)

## Commands

- The reviewer's `_case_document` reproduction — exit 0: title, goal, requirements, non-goals and all three acceptance criteria match the plan.
- The contract's nine-test `tests/test_bench_swe_rebench.py` selection — exit 0: **9 passed**.
- `uv run pytest -q tests/test_bench_check.py tests/test_bench_swe_rebench.py` — exit 0: **42 passed**.
- `uv run pytest -q` — exit 0: **1053 passed**.
- `git diff --check` — exit 0.
