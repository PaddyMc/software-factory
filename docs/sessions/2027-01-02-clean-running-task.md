# `factory clean` refuses a running task

## What changed

- `factory clean TASK` removes nothing while the task's run is alive. It names the run's status and pid, points to `factory stop TASK`, leaves the board row alone and exits 1. Before, it force-removed the worktree under the agent and marked the task `failed`.
- This happened to `polish-t04` on 2027-01-02. `clean` ran at 17:53:26 UTC while the builder's full test run was going. The builder's uncommitted work was lost, and the run ended `git add -A: fatal: not a git repository`.
- "Running" is an active status, or `queued`, with a live pid. `queued` counts because a new run claims its task just before it starts planning. A run whose process is gone is still cleaned and marked `failed`, which is what `clean` is for.
- The web page already offered **Remove worktree** only for a task that isn't running, so it hasn't changed.

## Files

- `factory/cli.py`, `tests/test_clean.py`
- `docs/reference.md`, `docs/spec/07-spec.txt`
- `docs/sessions/2027-01-02-clean-running-task.md`

## Commands run

- `uv run pytest -q tests/test_clean.py`: 5 of its 8 tests fail on the old code, because `clean` exits 0 for a running task; 8 pass now.
- Every test file, each in its own process: 1,598 passed. `tests/test_loop_perf_run.py` needed `GIT_CONFIG_GLOBAL=/dev/null` on this machine, where git signs tags; it fails the same way on `dev` without it.

## Left for later

- A run can't replace a leftover worktree directory that git no longer knows: `git worktree remove` fails and the task stays `queued`.
- The worker then skips that task until it is restarted.
