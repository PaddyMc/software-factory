# Plan: A compact `factory status`

**Status:** Planned (2026-12-07). Workstream scoped; awaiting kickoff. Roadmap: [NEXT.md item 30](../../NEXT.md#30-factory-status-shows-too-much).

## Plan at a Glance

**Problem:** `factory status` prints every task of every plan. On this repository's board that is 179 lines, and 133 of them are tasks that are already merged, held, or waiting on another task. The few lines that need attention, such as a running build, an open pull request or a failure, are hard to find among them.

**Goal:** When this work is complete, plain `factory status` shows one summary line per unfinished plan and lists only the tasks that are moving or need you: running, with a pull request, failed, or ready to start. Finished plans share a single line. `factory status -v` prints the full board exactly as it does today.

**In scope:** the terminal output of `factory status`, a new `-v`/`--verbose` flag, the tests that read that output, and the docs that describe the command.

**Out of scope:** `factory top`, the web board, `factory status --json`, what `--refresh` does, and the format of the summary and task lines themselves.

**Approach:**
1. Decide per task whether plain `factory status` lists it, and fold plans with nothing left to do into one line.
2. Add `-v` to print every task, and keep a named plan (`factory status PLAN`) listing every task of that plan.
3. Update the tests and docs that assume the full listing.

**First task:** `compact-status-t01`. It delivers the whole change, which is one command's output and small enough for one reviewable PR.

> **Reading guide:** Start here for the purpose and scope. Read **Execution Plan** for sequencing and review boundaries, **Task Contracts** for factory-executable work, and **Design** plus the remaining sections for implementation detail.

---

## Execution Plan

### Locked Decisions

| Decision | Choice |
|---|---|
| Which task lines plain `factory status` lists | **Only tasks that are moving or need you:** running (or `DEAD`), PR open, conflict, CI failing, changes requested, failed, and queued tasks that are ready. Merged, held and waiting tasks are counted in their plan's summary line only |
| Plans whose tasks are all merged or held | **One shared line** after the other plans: `done: agent-flows, bench, … (12 plans)` |
| A named plan, `factory status PLAN` | **Every task of that plan, as today.** Naming a plan already narrows the board, and the reference tells you to run it to see what a queued task waits for |
| The full board | **`-v` / `--verbose`** prints exactly today's output: every plan's summary line and every task |
| `--json` | **Unchanged:** every row, with or without `-v` |
| What plain output says it left out | **One closing line** when anything was hidden: `133 tasks hidden (merged, held or waiting): factory status -v lists every task` |
| Size | **One contract.** One command's output in `factory/cli.py`, a row rule in `factory/observe.py`, four tests in one new file and two existing assertions |

### Milestones

| # | Outcome | Exit criteria | Parallelizable with |
|---|---|---|---|
| **M1** | Plain `factory status` lists only what is moving or needs you, and `-v` lists everything | The four t01 tests in `tests/test_status.py` pass, and the existing observe, worker-status, templates, spec and lifecycle suites pass | — |

**Sequence:** `M1`.

### Task Contracts

| Milestone | Task IDs | Coverage |
|---|---|---|
| **M1** | `compact-status-t01` | The row rule in `factory/observe.py`. `cmd_status` and the `-v`/`--verbose` flag in `factory/cli.py`. New `tests/test_status.py`. `-v` in the two existing tests that read hidden rows. `README.md`, `docs/reference.md`, `docs/spec/07-spec.txt` and both copies of the factory-ops skill |

```yaml
- id: compact-status-t01
  goal: "Plain `factory status` lists each unfinished plan's summary line with only its running, PR, failed and ready tasks under it, folds plans whose tasks are all merged or held into one `done:` line, and says how many tasks it left out; `factory status -v` (`--verbose`) and `factory status PLAN` list every task as today"
  spec_refs:
    - "docs/plans/compact-status.md#design"
    - "docs/spec/07-spec.txt"
    - "factory/cli.py"
    - "factory/observe.py"
  depends_on: []
  non_goals:
    - "Changing `factory top`, the web board or `factory status --json`, whose output stays every row with or without `-v`"
    - "Changing what `--refresh` reconciles, or when it runs"
    - "Changing the format of a plan's summary line (name, glyph strip, counter) or of a task line"
    - "Clearing old notes from merged tasks, colour, paging, or sorting plans by anything other than name"
    - "Adding a dependency to pyproject.toml"
  acceptance:
    - "`factory status` accepts `-v` and `--verbose`. With either, and with no plan named, it prints exactly what `factory status` prints before this change: the worker's line when there is one, then every plan's summary line in name order with every one of its task lines, and no `done:` or `hidden` line"
    - "Plain `factory status` with no plan named prints the worker's line first when there is one, as today. Then, in name order, it prints the summary line of each plan that has at least one task neither merged nor held (abandoned). Each summary line is identical to the one `-v` prints for that plan, with the same glyph strip and counter covering every task"
    - "Under each summary line, plain `factory status` prints the task lines (in the same format and order as `-v`) only of tasks displayed as DEAD, tasks in an active status (planning, testing, building, resolving, reviewing, verifying), and tasks that are pr_open, conflict, ci_failed, changes_requested or failed, plus queued tasks that are ready. It leaves out merged tasks, held (abandoned) tasks and queued tasks that wait for a dependency. A merged task whose dependencies are merged is still left out: being ready applies only to queued tasks"
    - "Plans whose tasks are all merged or held get no summary line in plain `factory status`. After the other plans, one line lists them in name order: `done: NAME, NAME (N plans)`, or `(1 plan)` for one. There is no `done:` line when no plan is finished"
    - "When plain `factory status` left out any task line, its last line is `N tasks hidden (merged, held or waiting): factory status -v lists every task`, or `1 task hidden (…)` for one, where N counts every task line `-v` would print that it didn't, the done plans' tasks included. Nothing is printed when no line was left out"
    - "`factory status PLAN` lists every task of that plan, with or without `-v`, finished plans included, and prints no `done:` or `hidden` line. `--refresh` combines with `-v` and with a plan as before, and `--json` prints every row whether or not `-v` is given"
    - "The empty-board message and `no tasks in PLAN` are unchanged"
    - "New tests/test_status.py holds the four tests named in the verification commands, each going through `main([\"status\", …])` on a board built in the test. Existing tests that read merged, held or waiting task lines from plain `factory status`, tests/test_pipeline.py::test_sync_loads_backlog_with_readiness and the status check in tests/test_dev_lifecycle.py, pass `-v` and otherwise keep their assertions"
    - "README.md's command list, the `factory status` row in docs/reference.md's commands table, docs/spec/07-spec.txt's command table and its section 4 (Board reads and refresh), and the factory-ops skill in both .claude/skills/factory-ops/SKILL.md and factory/templates/skills/factory-ops/SKILL.md (kept identical) describe the compact default, `-v`, and that a named plan lists every task"
    - "docs/sessions/ has this task's session log entry, as the project rules require"
  verification:
    - "uv run pytest -q tests/test_status.py::test_plain_status_lists_only_tasks_that_need_attention tests/test_status.py::test_finished_plans_share_one_done_line tests/test_status.py::test_verbose_status_lists_every_task tests/test_status.py::test_a_named_plan_and_json_list_every_task"
    - "uv run pytest -q tests/test_pipeline.py::test_sync_loads_backlog_with_readiness tests/test_dev_lifecycle.py"
    - "uv run pytest -q tests/test_observe.py tests/test_worker_status.py tests/test_templates.py tests/test_spec_t04.py"
  risk: low
```

Planned test additions, all in `compact-status-t01`: four tests in the new `tests/test_status.py`, described under [Test Plan](#test-plan). Each filter selects exactly the named test. All four fail before the change, because the board lists every task and `-v` is not an option, so strict's red check has something to turn red.

### Risks

1. **A test or script reads task lines that the default now hides.** A prototype of this change against the suite at `origin/dev` (2026-12-07) broke `test_sync_loads_backlog_with_readiness` (a waiting line) and the status check in `test_dev_lifecycle.py` (merged lines), and nothing else. **Action:** the contract names both and has them pass `-v`. Tests that other plans add later through plain `factory status`, such as land-fix-t03's and release-review-t05's end-to-end tests, are written against whichever output is on the trunk when they run; the unit gate runs the whole suite, so a mismatch surfaces as a failing test the builder fixes with `-v`.
2. **Someone misses a task they expected to see.** **Action:** every plan's summary line still counts every task, the closing line says how many lines were left out and how to see them, and `factory status PLAN` keeps listing a plan in full.
3. **A ready check that lets merged tasks through.** `DB.ready` looks only at a task's dependencies, not at its own status, so a merged task whose dependencies merged counts as ready; the first prototype listed every merged task this way. **Action:** the acceptance says that being ready applies only to queued tasks, and `test_plain_status_lists_only_tasks_that_need_attention` has a merged task whose dependency is merged.
4. **Overlap with devbox's claims.** `devbox-t10` makes `DB.readiness` say when another board holds a claim, so that `factory status` shows it. A claimed queued task is neither ready nor running. **Action:** whichever task lands second keeps claimed tasks in plain `factory status`. devbox-t10's acceptance names `factory status`, so its tests go red if this rule hides them. See Cross-Workstream Coordination.

---

## Background and Evidence

`cmd_status` (`factory/cli.py:799`) prints the worker's line, then for each plan from `observe.plan_groups` a summary line (`name  strip  counts`) followed by every task's line (`factory/cli.py:812-816`). Nothing filters rows unless a plan is named (`observe.in_plan`).

`factory top` already condenses the board (`observe.render_top`, `factory/observe.py:150`). Plans with something running, a PR or a failure list every task, and other plans get one line each. `factory status` has no condensed form.

The board on 2026-12-07 (28 plans, 151 tasks):

| | Lines |
|---|---|
| `factory status` today | 179 |
| Plans whose tasks are all merged or held | 12, with 66 task lines |
| Merged, held or waiting task lines in the 16 unfinished plans | 67 |
| Prototype of this plan, plain | 36: 16 summary lines, 18 task lines, the `done:` line and the hidden line |
| Prototype with `-v` | 179, identical to today |

Several hidden lines carry old notes that no longer need action, such as land-t02's "its commits conflict with main" and pr-descriptions-t03's "merged into factory/pr-descriptions-t02, not main". `-v` still shows them.

`DB.ready(task)` and `DB.readiness(task)` (`factory/db.py`) look only at dependencies. `observe.counts` applies them to queued tasks only, and the new row rule must do the same.

## Design

### Which lines plain `factory status` prints

```
worker: pid 4242 since 09:05 UTC · waiting · …          (when a worker runs, unchanged)
devbox  ✓✓✓✓✓▶·····  5/11 merged · 1 running · 5 waiting     summary line, unchanged
  devbox-t07                       building   builds=0   $6.97 test#1 step 55/110 …
evals  ✓▶◆◆▶····  1/9 merged · 2 PR open · 2 running · 4 waiting
  evals-t02                        reviewing  builds=1   $5.15 review#1 step 17/110 …
  evals-t03                        pr_open    builds=1   $1.14 https://github.com/…/pull/112 · stacked on evals-t02
  …
wiki  ·······  0/7 merged · 7 waiting                    unfinished, nothing to list
done: agent-flows, bench, factory-spec, land, measure, plan-pages, pr-descriptions, pr-review-rework, strict-flow, thoughts, version, webui (12 plans)
133 tasks hidden (merged, held or waiting): factory status -v lists every task
```

| Task | Plain | `-v`, or a named plan |
|---|---|---|
| Displayed `DEAD` | listed | listed |
| Active: planning, testing, building, resolving, reviewing, verifying | listed | listed |
| `pr_open`, `conflict`, `ci_failed`, `changes_requested` | listed | listed |
| `failed` | listed | listed |
| `queued`, ready | listed | listed |
| `queued`, waits for a dependency | counted only | listed |
| `merged` | counted only | listed |
| `abandoned` (held) | counted only | listed |

A plan is *finished* when every task is `merged` or `abandoned`. Plain output gives it no summary line and names it on the `done:` line.

### Shape of the change

- `factory/observe.py` gains the row rule as one function, for example `listed(db, row) -> bool`, beside `counts` and `strip`, so devbox-t10 can extend it for claims.
- `cmd_status` decides `full = a.verbose or a.plan`. When it is not full, it skips finished plans (collecting their names) and unlisted rows (counting them), then prints the `done:` and hidden lines. When it is full, it prints exactly what it prints today.
- The `status` parser gains `-v`/`--verbose` with the help text "list every task, merged, held and waiting ones included".

## Files Changed

| File | Change |
|---|---|
| `factory/observe.py` | The row rule |
| `factory/cli.py` | `cmd_status` prints the compact board unless `-v` or a plan is given; `-v`/`--verbose` on the `status` parser |
| `tests/test_status.py` | New: the four t01 tests |
| `tests/test_pipeline.py` | `test_sync_loads_backlog_with_readiness` reads `factory status -v` |
| `tests/test_dev_lifecycle.py` | The status check reads `factory status -v` |
| `README.md` | The command list's `factory status` line, and `factory status -v` |
| `docs/reference.md` | The `factory status [PLAN] [-v] [--refresh] [--json]` row |
| `docs/spec/07-spec.txt` | The command table row and section 4 |
| `.claude/skills/factory-ops/SKILL.md`, `factory/templates/skills/factory-ops/SKILL.md` | The command list and the "What's left" row, identical in both |
| `docs/sessions/<date>-compact-status-t01.md` | Session log |

## Test Plan

### Unit tests

All in the new `tests/test_status.py`, built like `tests/test_observe.py`'s board tests: tasks upserted from `conftest.plan_text`, statuses set with `DB.update`, and output read from `main(["status", …])` with `capsys`.

- `test_plain_status_lists_only_tasks_that_need_attention`: an unfinished plan with a merged task, a merged task whose dependency is merged, a held task, a ready queued task, a waiting queued task, a building task, a `pr_open` task and a failed task. Plain output has the plan's summary line identical to `-v`'s, the lines of the building, PR, failed and ready tasks, and no line of the merged, held or waiting ones.
- `test_finished_plans_share_one_done_line`: two finished plans (one all merged, one merged and held) and one unfinished plan. Plain output has no summary line for the finished plans, then `done: NAME, NAME (2 plans)`, then `N tasks hidden (merged, held or waiting): factory status -v lists every task` as its last line with the right N. A board with one finished plan says `(1 plan)`, and one with nothing to leave out prints neither line.
- `test_verbose_status_lists_every_task`: on the same board, `-v` and `--verbose` print the same output, which has every plan's summary line and every task's line, and no `done:` or `hidden` line.
- `test_a_named_plan_and_json_list_every_task`: `factory status PLAN` and `factory status PLAN -v` print the same output, listing every task of the plan, finished plans included, with no `done:` or `hidden` line. `--json` and `--json -v` print the same rows, all of them.

### End-to-end tests

This repository configures no `e2e` gate. `tests/test_dev_lifecycle.py` runs a plan through sync, run, land and promote, and reads `factory status -v` at the end.

## Verification

- The three verification commands in the contract pass, and `uv run pytest -q` passes.
- By hand, on a real board: `factory status` lists only moving tasks and ends with the `done:` and hidden lines, `factory status -v | wc -l` matches today's `factory status | wc -l`, and `factory status devbox` lists all of devbox's tasks.

## Cross-Workstream Coordination

- **Depends on:** none.
- **Required by:** [land-handoffs](land-handoffs.md) `land-handoffs-t07` builds on this task's `cmd_status`: it adds a line per land instance and a needs-you section above the plans, and land's state on open-PR task lines, without changing the row rule.
- **Overlaps, with no ordering:**
  - [devbox](devbox.md) `devbox-t10` makes `factory status` say which board holds a claim. A claimed queued task isn't ready, so whichever of the two lands second keeps claimed tasks in plain `factory status`, by extending the row rule in `factory/observe.py`.
  - [land-fix](land-fix.md) `land-fix-t03` and [release-review](release-review.md) `release-review-t05` add end-to-end tests that go through `factory status`. A test that reads merged or waiting lines needs `-v` once this lands.
  - `cmd_status` and the `status` parser are in `factory/cli.py`, which [steer](steer.md) `steer-t01`, [security-review](security-review.md) `security-review-t06` and devbox's later tasks also change. Those changes are elsewhere in the file, and the factory's conflict rework handles a clash.

## Notes / Out of Scope

- **`factory top` and the web board** keep listing every task of a live plan. If the compact rule works well in `status`, applying it there is a separate change.
- **Old notes on merged tasks** stay in the database and in `-v`. Clearing a note when a task merges is a separate change.
- **`--json`** keeps every row so scripts are unaffected. A filtered JSON view is not planned.
