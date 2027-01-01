# Two runs of one task no longer collide

## What changed

- `factory run polish-t04` ended in `FileNotFoundError` on its own worktree. The run was still `queued` on the board, where it stays until its first agent starts, so `factory start` took the task for a ready one and ran it too. The second run removed the first one's worktree as a finished run's leftovers, then lost the claim and stopped.
- Every `factory run TASK` now holds a lock for its whole life (`factory/runlock.py`). A second one exits 75 and touches nothing.
- The worker, plan runs and land's fixes check the lock before they start a task, so they don't launch a run that would be refused. Land checks before it counts the fix against `land.max_fixes`. The worker also checks it before it updates the checkout.

## Files

- `factory/runlock.py` (new), `factory/cli.py`, `factory/worker.py`, `factory/scheduler.py`, `factory/land.py`
- `tests/test_runlock.py`
- `docs/reference.md`, `docs/architecture.md`
- `docs/sessions/2027-01-01-one-run-per-task.md`

## Commands run

- `uv run pytest -q tests/test_runlock.py`: 7 passed. With the lock in place but nothing using it, the five collision tests fail; the other two test the lock itself.
- The whole suite with `--with pytest-xdist -n 12 --dist worksteal` and `COLUMNS=200`: 1585 passed.
