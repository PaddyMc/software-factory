# land-handoffs-t04 — shared hold and fix counts

## What changed

- Land now adopts each fetched record's high-water hold and fix counts onto its matching board row before refreshing or judging a pass.
- Lander HOLDs add their head through a leased shared-record write before changing the board or commenting. Repeated HOLDs at one head do not increase the count.
- Fix launches reserve one shared fix through `landstate.write_task`, with the cap checked inside every leased retry. A failed reservation launches nothing; a reservation that finds the cap follows the existing fix-cap path.
- Missing records are seeded from legacy board counts and hold history. Fresh builds delete the shared task record, warn without aborting if deletion fails, and leave rework counts intact.
- Carry-forward preserves legacy hold totals even when the board cannot name every historical head. The locked acceptance tests are unchanged.

## Files

- `factory/land.py` — shared HOLD recording, leased fix reservations, and board-count seeding.
- `factory/cli.py` — fetched-count adoption and fresh-build record deletion.
- `factory/handoff.py` — high-water carry for partially named legacy hold histories.
- `docs/sessions/2026-12-15-land-handoffs-t04.md` — this log.

## Commands run

- `uv run python -m py_compile factory/land.py factory/cli.py factory/handoff.py factory/landstate.py` and `git diff --check` — passed.
- The contract's five-test `tests/test_land_shared_counts.py` verification command — **5 passed**.
- `uv run pytest -q tests/test_land.py tests/test_land_fix.py tests/test_land_rework.py tests/test_land_handoff.py tests/test_claims.py tests/test_dev_lifecycle.py` — **74 passed**.
- `uv run pytest -q tests/test_land_rework.py::test_a_fresh_build_resets_the_hold_count tests/test_handoff.py::test_carry_keeps_since_and_never_lowers_a_count tests/test_land_shared_counts.py` — **10 passed**.
- `uv run pytest -q` — **911 passed**.
