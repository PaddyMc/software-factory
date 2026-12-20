# land-handoffs-t03 — land handoffs

## What changed

- Added pure readiness-to-handoff mapping in `factory/land.py`, including human codes, lander-reviewed risk and protected paths, running fixes, stack blocking, candidate SHAs, stack blocks, and carry-forward clocks and counts.
- Integrated shared fetching, task and instance writes, deletion of closed or merged PR records, comment and label synchronization, board caching, watch transitions and reminders, one-shot summaries, and stop or exception reporting into `factory/cli.py`.
- Reused the same judgement for dry runs without writing GitHub or board state, and avoided treating land's own replay as an external push.
- Updated the existing dry-run human wording and the legacy comment-count assertions so they distinguish the original cap comment from the additional machine-record land comment. The locked `tests/test_land_handoff.py` is unchanged.

## Files

- `factory/land.py` — handoff record construction from land's readiness and open stack.
- `factory/cli.py` — live and dry-run handoff orchestration, notifications, and instance lifecycle.
- `tests/test_land.py`, `tests/test_land_fix.py`, `tests/test_land_rework.py` — dry-run wording and handoff-comment compatibility assertions.
- `docs/sessions/2026-12-14-land-handoffs-t03.md` — this log.

## Commands run

- `uv run python -m py_compile factory/cli.py factory/land.py` and `git diff --check` — passed.
- The contract's eight-test `tests/test_land_handoff.py` verification command — **8 passed**.
- `uv run pytest -q tests/test_land.py tests/test_land_fix.py tests/test_land_rework.py tests/test_landstate.py tests/test_dev_lifecycle.py` — **50 passed**.
- `uv run pytest -q` — **903 passed**.
