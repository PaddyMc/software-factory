# land-handoffs-t09 — 2027-01-01

## Live-run result: blocked, not completed

The required two-board, at-least-one-day live run did **not** take place. This builder sandbox has no network access or GitHub credentials, and the plan assigns this live run, including its real model spend, to an operator. No successful landing, needs-you handoff, label removal, or shared fix-cap behavior is claimed here.

### Boards, dates, and counts

| Board | `FACTORY_HOME` | `factory land --watch` window | Fixes per PR from `factory show` |
|---|---|---|---|
| Board A | No dedicated `FACTORY_HOME` was provided; the environment variable was unset | Not started by this builder on 2027-01-01 | Unavailable; no watched-board `factory show` output was captured |
| Board B | Not provisioned | Not started on 2027-01-01 | Unavailable; no watched-board `factory show` output was captured |

There are no start/end timestamps covering a day and no per-board fix counts, so neither the shared-watch duration nor either board's adherence to `land.max_fixes` is established.

### GitHub records and needs-you observations

The read-only remote check failed before any watcher was started:

```text
$ git ls-remote origin 'refs/factory/land/*'
ssh: Could not resolve hostname github.com: Temporary failure in name resolution
fatal: Could not read from remote repository.
```

Consequently, GitHub acceptance of `refs/factory/land` pushes was not tested, and no current board-ref or open-PR task-ref listing was obtained. No ref pushes or merges were attempted. The clone's previously fetched refs are stale cached input, not evidence of a new two-board run.

No PR was driven through a needs-you transition, so there are no PR/case observations to report. Agreement of the reason and next step across the two land terminals, both boards' `factory status`, `factory web`, the land comment, and the `factory: needs you` label was not checked. Label removal after the PR stopped needing a person was also not checked. “No cases observed” means the run did not occur, not that a live run had zero cases.

There are no output pairs from which to identify disagreements; cross-board and cross-surface agreement remain unverified rather than passed. An operator must run both watchers for at least 24 hours and replace this blocked record with the requested observations before the task can be considered complete.

## Files changed

- `docs/sessions/2027-01-01-land-handoffs-t09.md` — records the blocked live run and the checks that could run locally. No factory code was changed.

## Commands run

- `timeout 30 git ls-remote origin 'refs/factory/land/*'` — **FAILED**, exit 128: DNS resolution for `github.com` failed, so no remote refs were read.
- `UV_OFFLINE=1 uv run pytest -q` — **FAILED**, exit 1: 1493 passed, 1 skipped, and `tests/test_board.py::test_todays_spend_and_the_workers_budget` failed because its run timestamps fell on the previous UTC day during the first ten minutes after midnight.
- `UV_OFFLINE=1 uv run pytest -q tests/test_board.py::test_todays_spend_and_the_workers_budget` — **PASS**, exit 0: 1 passed after the midnight boundary had passed.
- `UV_OFFLINE=1 uv run pytest -q` — **PASS**, exit 0: 1495 passed in 870.51 seconds.
- `ls docs/sessions | grep -q 'land-handoffs-t09'` — **PASS**, exit 0. This checks only that the entry exists; it does not satisfy or replace the blocked live-run acceptance criteria.
- `git diff --check` — **PASS**, exit 0.
