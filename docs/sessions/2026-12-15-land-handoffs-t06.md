# land-handoffs-t06 — stuck-land handoffs and release observability

## What changed

- Reviewer change requests, two verdict-less lander reviews, repeated merge refusals, missing checks, and failed or gone PR processes now produce their catalogue handoffs without changing land's retry or fix behavior.
- Verdict-less review and merge-refusal counts are written through the shared land records, so separate land instances agree on the current head and a new head clears a refusal streak.
- Red-trunk instance records retain failed-check links, identify the commit that turned the trunk red, and keep the red or check-less trunk clock across passes.
- Each pass reads the open trunk-to-release promotion PR once and records its URL and listed landed-task count, retaining the previous good values if that read fails.
- The locked acceptance tests were left unchanged.

## Files

- `factory/land.py` — stuck-case judgements, shared verdict/refusal counts, missing-check clocks, and failed-check links.
- `factory/cli.py` — shared-record pass integration, trunk commit/clock details, and promotion PR recording.
- `factory/handoff.py` — per-head refusal carry-forward and check-less trunk board cases.
- `docs/sessions/2026-12-15-land-handoffs-t06.md` — this log.

## Commands run

- The contract's eight-test `tests/test_land_stuck.py` verification command — **8 passed**.
- `uv run pytest -q tests/test_land.py tests/test_land_fix.py tests/test_land_rework.py tests/test_land_handoff.py tests/test_land_shared_counts.py tests/test_dev_lifecycle.py` — **59 passed**.
- `uv run pytest -q tests/test_handoff.py tests/test_landstate.py` — **13 passed**.
- `uv run pytest -q` — **922 passed**.
- `uv run python -m py_compile factory/land.py factory/cli.py factory/handoff.py` and `git diff --check` — passed.
