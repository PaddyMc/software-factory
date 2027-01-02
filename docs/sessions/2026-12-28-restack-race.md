# Session log: restack-race

## What changed and why

`factory land --watch` and `factory start`, started two seconds apart, both restacked `security-review-t06`. They
share the scratch worktree `$FACTORY_HOME/restack/TASK`, and each cleared the other's under its push
(`fatal: Unable to read current working directory`, `src refspec HEAD does not match any`). Both exited.

- `stack.task_lock` is a per-task `flock` in `$FACTORY_HOME/locks/`. `restack` holds it from reading the task's row to
  recording the new candidate, so a second process waits, then finds the PR already moved.
- `land._replay_behind` takes the same lock, reads the row again, and skips a PR that moved since its pass began.
- A failed fetch or push during a restack or a replay is reported and retried on the next refresh or pass. It used to
  end the refresh, and so `land --watch` and the worker. A replay push that loses its lease is handled the same way.
- `land.readiness` waits on a PR the board still records as stacked, even when GitHub already retargeted it to the
  trunk, since a pass now goes on after a failed restack.

## Files

- `factory/stack.py`, `factory/land.py`, `factory/cli.py`
- `tests/test_stack.py`, `tests/test_land.py`, `tests/test_claims_refresh.py`
- `docs/reference.md`, and `references/troubleshooting.md` of the factory-ops skill (shipped and installed)

## Commands run

- `uv run pytest -q tests/test_stack.py tests/test_claims_refresh.py tests/test_land.py`: 61 passed
- The full suite, split into ten parallel shards: 1138 passed, 3 failed. The three interrupt a child process, and the
  shards ran as shell background jobs, which ignore SIGINT; they fail the same way on `origin/dev` under that
  condition, and all 3 passed when run without it
- Each new test was run with its fix removed, and failed
- `git diff --check`: clean
