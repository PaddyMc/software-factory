# thought-timeline-t01 — task thought timeline and exact transcript runs

## What changed

- Added a shared task-scoped timeline reader in `factory/observe.py`. It reads only the task's recorded run paths in run ID and append order, filters role, flow step and attempt (including zero), falls back to role for old step-less runs, and skips legacy replies with neither a nonblank thought nor a positive thinking-token count.
- Added tolerant JSONL record reading for missing/malformed records and active files with unterminated final writes. Finished files still accept a final JSON record without a newline. Missing transcripts are reported per run without hiding other runs' thoughts.
- Added `factory thoughts TASK` terminal output with run and turn labels, full thoughts or explained token counts, ordered tool names or capped one-line reply excerpts, and a copyable exact-run full-transcript hint per displayed run. Unknown tasks fail; known empty selections explain the result and succeed.
- Added task-scoped `factory transcript TASK --run-id ID` selection, including safe reads of active partial transcripts. Latest-run, `--all` and existing filters remain in place when no run ID is supplied.
- Documented both commands in `docs/reference.md` and added the new command to the operator-interface map in `docs/spec/07-spec.txt`.

## Files

- `factory/observe.py`
- `factory/cli.py`
- `docs/reference.md`
- `docs/spec/07-spec.txt`
- `docs/sessions/2026-12-28-thought-timeline-t01.md`

## Commands run

- `uv run --offline pytest -q tests/test_observe.py::test_thoughts_cli_orders_and_filters_runs tests/test_observe.py::test_thoughts_cli_handles_old_missing_and_partial_records tests/test_observe.py::test_thoughts_hint_opens_exact_transcript` — 3 passed.
- `uv run --offline pytest -q tests/test_observe.py::test_transcripts_without_thoughts_print_as_before` — 1 passed.
- `uv run --offline python tests/_thought_timeline_fixture_check.py` — passed.
- `uv run --offline pytest -q tests/test_spec_t04.py::test_07_maps_every_shipped_top_level_command` — 1 passed.
- `uv run --offline pytest -q` — final full-suite run 1130 passed (an earlier run exposed the missing `07-spec.txt` command-map row, which was added).
- `git diff --check` — passed.
