# land-handoffs-t03 — land handoffs

## What changed

- Added pure readiness-to-handoff mapping in `factory/land.py`, including human codes, lander-reviewed risk and protected paths, running fixes, stack blocking, candidate SHAs, stack blocks, and carry-forward clocks and counts.
- Integrated shared fetching, task and instance writes, deletion of closed or merged PR records, comment and label synchronization, board caching, watch transitions and reminders, one-shot summaries, and stop or exception reporting into `factory/cli.py`.
- Reused the same judgement for dry runs without writing GitHub or board state, and avoided treating land's own replay as an external push.
- Updated only the existing dry-run human assertions permitted by the contract. The locked `tests/test_land_handoff.py` is unchanged.

## Files

- `factory/land.py` — handoff record construction from land's readiness and open stack.
- `factory/cli.py` — live and dry-run handoff orchestration, notifications, and instance lifecycle.
- `tests/test_land.py`, `tests/test_land_fix.py`, `tests/test_land_rework.py` — permitted dry-run human wording assertions.
- `docs/sessions/2026-12-14-land-handoffs-t03.md` — this log.

## Commands run

- `uv run python -m py_compile factory/cli.py factory/land.py` and `git diff --check` — passed.
- The contract's eight-test `tests/test_land_handoff.py` verification command — **8 passed**.
- `uv run pytest -q tests/test_land.py tests/test_land_fix.py tests/test_land_rework.py tests/test_landstate.py tests/test_dev_lifecycle.py` — **48 passed, 2 failed**.

## Contract contradiction

The two remaining legacy assertions cannot pass together with the new handoff requirements without changing non-dry assertions that the contract says must remain unchanged:

- `tests/test_land.py::test_land_never_merges_off_the_trunk` requires no issue comments for an `other_base` PR, although that verdict now creates a `you` record whose comment must be synchronized.
- `tests/test_land_fix.py::test_land_stops_fixing_at_max_fixes` requires no first-pass issue comment for `demo-t05` at `fix_cap`, although that record likewise enters `you` and must be synchronized.

Suppressing those comments would violate the contract and the locked handoff-comment behavior, so the legacy assertions were left untouched.
