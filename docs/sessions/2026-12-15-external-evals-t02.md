# Session: external-evals-t02 (2026-12-15)

## What changed

- Added the `swe-rebench` case kind and validated its instance metadata, test lists, single hidden command, and matching sandbox image. `factory bench cases` now reports the instance and both test-list sizes.
- Added SWE-bench 4.0.3-compatible pytest status parsing and grading. Verified cells run the hidden command once in the case image, ignore its exit code, apply tamper and top-level pass-to-pass checks, write counts and a bounded not-passed summary to `hidden.log`, and emit a binary candidate patch without factory metadata or the case plan.
- Added Docker/image preflight before the run directory exists, including requires and hidden-file checks in the case container. Docker sandboxes used by preflight, pipelines, and scoring are closed on every exit path, and results record the instance and inspected image id.
- Re-exported the existing offline Docker fixture from `tests/conftest.py` so the bench acceptance suite can use it without editing its locked tests.

## Files

- `factory/bench/cases.py`
- `factory/bench/run.py`
- `factory/bench/swe_rebench.py` (new)
- `factory/cli.py`
- `factory/sandbox.py`
- `tests/conftest.py`
- `docs/sessions/2026-12-15-external-evals-t02.md` (new)

## Commands run

- `uv run pytest -q tests/test_bench_swe_rebench.py` — 23 passed.
- Contract acceptance selection (`tests/test_bench_swe_rebench.py`, nine named tests) — 22 passed.
- `uv run pytest -q tests/test_bench.py tests/test_bench_cases.py tests/test_bench_mine.py` — 118 passed.
- `uv run pytest -q` — 982 passed.
- `git diff --check` — passed.
