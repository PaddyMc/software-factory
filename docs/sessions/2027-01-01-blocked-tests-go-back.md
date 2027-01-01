# A locked test no build can pass goes back to the tester

## What changed

- The builder's task message says to end with `RESULT: BLOCKED` when a locked test contradicts the contract, but the pipeline read that line only from testers. The run built again against the same test, then stopped. On this repository's board, builders in 22 tasks had reported a broken locked test. `polish-t07` is the latest: its heading test expected a project name its own fixture removes, and a quiet board after filling the same one.
- The pipeline now gives the builder's report to the tester, with the build in the worktree. The tester corrects its tests or keeps them and answers the builder. Corrected tests must still fail without the change, and are locked again.
- The build is kept. When it passes the corrected tests it goes on to the gates without another build.
- A run asks at most twice. A correction that leaves `test_paths`, deletes a locked file or passes without the change is discarded.

## Files

- `factory/pipeline.py`, `factory/agents.py`, `factory/prompts/tester.md`, `factory/board.py`
- `tests/test_blocked_builder.py`, `tests/test_board.py`
- `docs/architecture.md`, `docs/reference.md`
- `docs/sessions/2027-01-01-blocked-tests-go-back.md`

## Commands run

- `uv run pytest -q tests/test_blocked_builder.py`: 11 passed. Against the pipeline before the change, 9 of them fail; the other two check that nothing else changes.
- The whole suite in three parallel parts with `--with pytest-xdist -n 4` and `COLUMNS=200`: 1590 passed, 1 skipped.
- A replay of `polish-t07`'s blocked build of 2027-01-01 (base `1feb248`, tests `7faab07`, build `635911d`), with a scripted tester making the correction: both test commands are red without the change, the build passes the corrected tests, and the run goes on to the gates.
