# Session 2026-12-28 — thought-timeline-t02

## Changes

- Added a per-run incremental thought cursor with byte offsets and AI-turn positions. It retains incomplete trailing lines, discovers new runs and late transcript files, skips unchanged files, and supports a final drain.
- Added `factory thoughts TASK -f/--follow`, using the existing snapshot filters and formatting. Follow mode flushes new replies, waits through quiet and queued periods, stops after completion or a dead active worker, drains once more, and handles Ctrl-C without touching the worker.
- Documented follow behavior and flags in the command reference.

## Files

- `factory/observe.py`
- `factory/cli.py`
- `docs/reference.md`
- `docs/sessions/2026-12-28-thought-timeline-t02.md`

## Verification

- `uv run --offline pytest -q tests/test_observe.py::test_thoughts_follow_emits_split_reply_and_next_attempt_once tests/test_observe.py::test_thoughts_follow_waits_drains_and_stops` — PASS (2 passed).
- `uv run --offline pytest -q tests/test_observe.py` — PASS (14 passed).
- `uv run --offline python tests/_thought_timeline_fixture_check.py` — PASS.
- `uv run --offline pytest -q` — PASS (1143 passed).
