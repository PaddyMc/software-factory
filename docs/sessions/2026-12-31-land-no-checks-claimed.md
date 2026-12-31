# Land no longer reports missing CI on a PR a run is working on

## What changed

- `factory land` told a person that "No CI checks have appeared" on #244, #252 and #268 while a factory run was working on each. A run puts a `[skip ci]` claim commit on the PR's head, so the head has no checks until the run ends. Land now records such a PR as `waits`, with the run as the reason: this board's live run, or another board's live claim. A claim silent for longer than `claims.TTL`, or a run whose process is gone, excuses nothing.
- The ten minutes before `no_checks` were counted from the start of any earlier `waits` at the same head, such as an hour of running CI. #252 was reported at 246 minutes, 23 minutes after its claim. Waiting for a first check now has its own start time in `handoff.carry`, which every write of a land record goes through.

## Files

- `factory/land.py`, `factory/handoff.py`
- `tests/test_land_stuck.py`, `tests/test_handoff.py`
- `docs/architecture.md`
- `docs/sessions/2026-12-31-land-no-checks-claimed.md`

## Commands run

- The five new cases in `tests/test_land_stuck.py` before the fix: 5 failed. After it, `uv run pytest -q tests/test_land_stuck.py`: 13 passed.
- `uv run pytest -q tests/test_handoff.py`: 6 passed.
- `uv run --with pytest-xdist pytest -q -n 9 tests` with `COLUMNS=200`: 1266 passed.
