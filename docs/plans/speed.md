# Plan: Make the factory fast

**Status:** Planned (2027-01-01). Workstream scoped; `speed-t01`, `speed-t07` and `speed-t08` can start once this plan is merged and synced. Roadmap: [NEXT.md item 35](../../NEXT.md#35-the-factory-is-slow).

## Plan at a Glance

**Problem:** A task takes about an hour to become a pull request, then a median of 30 hours to merge. Most of the working time goes on one thing: running the same ten-minute test suite again and again. Merging is slow because each pull request is tested twice more and only one can land at a time.

**Goal:** When this workstream is complete, the suite takes about two minutes, no unchanged code is tested twice, and a pull request that is ready and first in line lands within ten minutes.

**In scope:** running tests in parallel and the slowest ones only after a merge; reusing test results for identical code; starting new tasks while the worker updates itself; timing figures in `factory stats`; rules for new tests and comments; deleting unit tests that add nothing.

**Out of scope:** changing which agents work on a task; merging without tests; more machines.

**Approach:**
1. Make the suite fast, on this machine and in CI.
2. Stop repeating it: agents, gates and landing reuse a result for the same code.
3. Keep every slot busy while merges arrive.
4. Keep it fast: measure it, set rules for new tests, and delete redundant ones.

**First task:** `speed-t01`, which fixes a test that fails every night at midnight and blocks all landing.

> **Reading guide:** Start here for the purpose and scope. Read **Execution Plan** for sequencing and review boundaries, **Task Contracts** for factory-executable work, and **Design** plus the remaining sections for implementation detail.

---

## Execution Plan

### Locked Decisions

| Decision | Choice |
|---|---|
| Tests | **Split, then delete.** Every pull request runs the fast tests in parallel. The 54 slowest test functions run on `dev` after each merge. Only unit tests that cover nothing the other tests miss are deleted. Agents stop writing tests of internals, and comments that restate the code |
| Merging | **Test the same code once.** If exactly the same files already passed, land reuses the result and doesn't wait for `dev`'s CI to repeat it. Nothing untested merges. A failure on `dev` still stops landing |
| Agents | **The test-writing agent stays on every task.** The `strict` flow is unchanged, including for low-risk tasks |

### Milestones

| # | Outcome | Exit criteria | Parallelizable with |
|---|---|---|---|
| **M1** | A fast suite that passes at any hour | `uv run pytest -q` passes in under 3 minutes on this machine while the factory works; the pull request checks finish in under 5 minutes | M3 |
| **M2** | No code is tested twice | `tests/test_suite_reuse.py`, `tests/test_proof.py` and `tests/test_land_same_tree.py` pass; a three-task stack lands on one CI run per task | M3 |
| **M3** | Slots stay busy, and time is measured | `tests/test_worker_updates.py` and `tests/test_stats_time.py` pass | M1, M2 |
| **M4** | It stays fast | `tests/test_house_rules.py` and `tests/test_redundant_tests.py` pass, and the redundant tests are gone | — |

**Sequence:** `t01 → t02 → t03`, `t01 → t04 → t05`, `t07` and `t08` at once, then `t05 + t07 → t06`, and last `t02 → t09 → t10 → t11`.

`t06` waits for `t07` on purpose. Today every merge stops the worker from starting tasks. Landing ten times faster without `t07` would leave it stopped most of the day.

### Task Contracts

| Milestone | Task IDs | Coverage |
|---|---|---|
| **M1** | `speed-t01`, `speed-t02`, `speed-t03` | Tests that depend on the clock or the terminal width; the parallel suite and its slow half; CI. Each updates its own docs |
| **M2** | `speed-t04`, `speed-t05`, `speed-t06` | Agents, then gates, then landing stop repeating a result |
| **M3** | `speed-t07`, `speed-t08` | The worker's updates; times in `factory stats` |
| **M4** | `speed-t09`, `speed-t10`, `speed-t11` | Rules; the report on redundant tests; the deletion |

```yaml
- id: speed-t01
  goal: "The test suite passes at any time of day and at any terminal width"
  spec_refs:
    - "docs/plans/speed.md#tests-that-depend-on-the-clock-or-the-terminal"
    - "factory/db.py"
    - "factory/board.py"
  depends_on: []
  non_goals:
    - "No change to what factory status, factory top or the worker print or spend"
    - "No parallel test run yet: speed-t02 adds it"
  acceptance:
    - "DB.spent_today takes an optional now and counts runs since 00:00 UTC of that day; without it, it uses the real clock as today"
    - "board.load passes its own now to it, so a board loaded for a past moment shows that day's spend"
    - "tests/test_board.py::test_todays_spend_and_the_workers_budget uses a fixed moment instead of the real clock, and a new test covers a board loaded at 00:05 UTC: a run that started at 23:55 the day before is not counted and one that started at 00:01 is"
    - "A fixture in tests/conftest.py removes COLUMNS for every test, and the two tests named in the second verification command pass with COLUMNS=80 set outside"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_board.py tests/test_db.py"
    - "COLUMNS=80 uv run pytest -q tests/test_pipeline.py::test_a_review_requesting_changes_marks_the_task_on_refresh tests/test_claims_refresh.py::test_readiness_names_the_board_holding_a_claim"
  risk: low
- id: speed-t02
  goal: "uv run pytest -q runs the fast tests in parallel, and uv run pytest -q --slow runs the slow ones"
  spec_refs:
    - "docs/plans/speed.md#the-fast-suite"
    - "docs/plans/speed.md#the-slow-tests"
  depends_on: [speed-t01]
  non_goals:
    - "No change to unit_tests in .factory/config.yaml: the command stays the same, so a pull request on an older base still runs its own way"
    - "No change to CI: it names the tests folder, so it keeps running everything in one process until speed-t03"
    - "No test is deleted or rewritten"
  acceptance:
    - "pytest-xdist and pytest-cov are development dependencies in pyproject.toml and uv.lock"
    - "With no file, -k or -m given, pytest leaves out tests marked slow and uses up to 8 processes, or fewer on a machine with fewer cores"
    - "pytest --slow runs only the tests marked slow, in parallel the same way"
    - "Naming a file, a test, -k or -m runs exactly what was named in one process, slow tests included, so a contract's verification command never selects zero tests because of the mark"
    - "The tests in the plan's slow table are marked slow, and the fast and slow counts add up to the full count"
    - "tests/test_suite.py checks the three selections by collecting them in a child pytest"
    - "README.md and docs/architecture.md say how to run each half"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_suite.py"
  risk: medium
- id: speed-t03
  goal: "CI runs the fast tests on every pull request and the slow ones on every push to dev and main"
  spec_refs:
    - "docs/plans/speed.md#ci"
    - ".github/workflows/ci.yml"
    - "tests/test_ci_workflows.py"
  depends_on: [speed-t02]
  non_goals:
    - "No change to the end-to-end, package, live smoke, tag gate or release jobs beyond what the release needs to run the slow tests too"
    - "No cancelling of older runs: a cancelled check on dev counts as a failure"
  acceptance:
    - "The test job runs uv run --locked pytest -q -rs with no path, so it runs the fast tests in parallel"
    - "A new job named slow tests runs uv run --locked pytest -q -rs --slow with bubblewrap installed as the test job installs it, on pushes and on workflow_call, and is skipped on pull requests"
    - "tests/test_ci_workflows.py checks both jobs and when they run, in place of its assertion that the test job runs the whole suite"
    - "docs/architecture.md says which tests run where, and that a slow test failing on dev stops landing"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_ci_workflows.py"
  risk: medium
- id: speed-t04
  goal: "Agents run the tests they touch, and a reviewer that asks for the whole suite gets the gates' result at once"
  spec_refs:
    - "docs/plans/speed.md#agents-and-the-whole-suite"
    - "factory/agents.py"
    - "factory/tools.py"
    - "factory/pipeline.py"
  depends_on: [speed-t01]
  non_goals:
    - "No change to the gates, to the review verdict or to how a REPRO is checked"
    - "No command is refused: only a reviewer's whole-suite command is answered, and only after the gates passed on that commit"
    - "No edit to the prompts in factory/prompts/"
  acceptance:
    - "With unit_tests configured, the project rules tell the tester and the builder to run the test files they write or change, and that the factory runs the whole suite right after the build"
    - "A review step that comes after passing gates gets the gate table in its task message, with one sentence saying the whole suite passed on this commit"
    - "In that step, a run command that is one of the plan's whole-suite forms starts nothing and returns exit 0 with the gates' result line for unit_tests; every other command runs as today"
    - "In a flow whose review comes before the gates, nothing changes for the reviewer"
    - "docs/architecture.md describes it, and docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_suite_reuse.py tests/test_tools.py tests/test_prompt_versions.py"
  risk: medium
- id: speed-t05
  goal: "A gate command that already passed on exactly the same files is not run again"
  spec_refs:
    - "docs/plans/speed.md#results-by-tree"
    - "factory/gates.py"
    - "factory/land.py"
    - "factory/db.py"
    - "factory/config.py"
  depends_on: [speed-t04]
  non_goals:
    - "No change to when land merges or what it waits for: speed-t06 does that"
    - "The gates that read the diff always run: only verification, unit_tests and e2e_tests commands are reused"
    - "Nothing is reused after a failure, an inconclusive result, or a run without the sandbox"
  acceptance:
    - "factory/proof.py records each passing gate command under the git tree of its commit, and the gates of a run and of factory land answer a command recorded for the same tree and the same text without running it"
    - "A change to one file, or to the command, runs the command again"
    - "A reused line in the gate table names the commit it passed on, and keeps its test count"
    - "A new setting land.ci_runs_unit_tests, false by default, lets a green pull request CI count as passing unit_tests for the tree it tested; this repository sets it to true"
    - "A pull request whose head doesn't contain its base branch's head records nothing from CI, because GitHub tested a merge of the two"
    - "docs/reference.md and the config template describe the setting, docs/architecture.md describes the reuse, and docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_proof.py tests/test_gates.py tests/test_config.py"
    - "uv run pytest -q tests/test_land.py"
  risk: high
- id: speed-t06
  goal: "factory land merges only code that was tested exactly as it will be on the trunk, and never waits for a test result it already has"
  spec_refs:
    - "docs/plans/speed.md#landing-by-tree"
    - "docs/architecture.md#a-green-trunk"
    - "factory/land.py"
  depends_on: [speed-t05, speed-t07]
  non_goals:
    - "No merge while a check on the trunk has failed, and no automatic revert"
    - "No merging of several pull requests in one step"
    - "No change to the lander's review, the hold and fix limits, or what only a human may merge"
  acceptance:
    - "A pull request whose head doesn't contain the trunk's head is behind, read from git rather than from GitHub's mergeStateStatus, and land replays one per pass before judging it"
    - "The trunk counts as green while its checks are missing or running when its tree has a recorded CI pass; one failed check still makes it red"
    - "A pull request whose own checks are missing or running is ready when its tree has a recorded CI pass"
    - "In a test with a stack of three, each pull request lands after one CI run of its own, and no gate command and no CI run is repeated for a tree that already passed"
    - "An independent pull request that is behind is replayed, waits for CI on its new head, and then lands"
    - "factory land --dry-run says when it relies on an earlier result, and names that commit"
    - "The green-trunk section of docs/architecture.md states the new rule, and docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_land_same_tree.py tests/test_land.py"
    - "uv run pytest -q tests/test_dev_lifecycle.py"
  risk: high
- id: speed-t07
  goal: "factory start keeps starting tasks when the trunk moves"
  spec_refs:
    - "docs/plans/speed.md#updating-without-stopping"
    - "docs/architecture.md#updating-the-checkout"
    - "factory/worker.py"
    - "factory/scheduler.py"
  depends_on: []
  non_goals:
    - "No change to when an update is refused: a changed, diverged or switched checkout is still left alone"
    - "No change to --parallel, the budget or the daily retry"
    - "factory run started by hand keeps using the installed code"
  acceptance:
    - "A clean checkout is fast-forwarded on the poll that finds the trunk ahead, while tasks run, and its contracts are loaded in the same pass"
    - "When the factory package is inside the checkout, each task the worker starts runs from a copy of the package at the commit checked out when it started, under $FACTORY_HOME/code/, and a later update doesn't change that copy"
    - "A copy no live task uses is deleted; the newest is kept"
    - "The worker restarts on new factory code as soon as no task runs. After 6 hours of waiting it starts nothing new until it has restarted, and only then says draining"
    - "worker.json's detail says when a restart is waiting"
    - "The sections Updating the checkout and State and signals in docs/architecture.md say this, and docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_worker_updates.py tests/test_worker.py"
  risk: high
- id: speed-t08
  goal: "factory stats shows where the time goes"
  spec_refs:
    - "docs/plans/speed.md#times-in-factory-stats"
    - "factory/stats.py"
  depends_on: []
  non_goals:
    - "No new database column and no reading of transcripts"
    - "No change to the existing lines or JSON keys"
  acceptance:
    - "The text has a time section: the median from a task's first run to its pull request, the median from pull request to merge, and hours and median minutes per step, longest first"
    - "--json has the same numbers under time, in seconds"
    - "A gate run recorded for both verify and land is counted once, and a run that hasn't ended is left out"
    - "A window with no finished runs prints the section with dashes rather than failing"
    - "docs/reference.md shows the section, and docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_stats_time.py tests/test_stats.py"
  risk: low
- id: speed-t09
  goal: "Agents working on this repository test behaviour rather than internals, and comment only what the code can't say"
  spec_refs:
    - "docs/plans/speed.md#rules-for-tests-and-comments"
    - "AGENTS.md"
    - "factory/prompts/builder.md"
  depends_on: [speed-t02]
  non_goals:
    - "No existing test or comment is removed"
    - "No edit between the factory:begin and factory:end markers in AGENTS.md"
  acceptance:
    - "AGENTS.md has a section Tests and comments with the plan's five rules"
    - "tests/test_house_rules.py fails when a test file uses more private names of the factory package than the plan's table allows it, names the file and line, and passes on today's tests"
    - "Step 2 of factory/prompts/builder.md asks for the surrounding style and naming, and for comments only where the code can't say why; it no longer asks to match comment density"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_house_rules.py tests/test_templates.py"
  risk: low
- id: speed-t10
  goal: "One command lists the unit tests that can be deleted without losing coverage, with the reason for each"
  spec_refs:
    - "docs/plans/speed.md#finding-redundant-tests"
    - "factory/bench/mutate.py"
  depends_on: [speed-t09]
  non_goals:
    - "The command edits and deletes nothing"
    - "No factory command: it is a script for this repository under benchmarks/redundant-tests/"
  acceptance:
    - "python benchmarks/redundant-tests/run.py --out FILE writes each candidate test with its file, lines, time and verdict: redundant, or kept with the branch or the mutant that only it catches"
    - "Only tests that never reach main, App or a child process are candidates"
    - "On a small project in the test, a duplicate test is redundant, a test with a branch of its own is kept, and a test that covers the same branches but catches a mutant the others miss is kept"
    - "The same inputs give the same list, and a test that fails or is skipped is never listed"
    - "A README beside the script says how to run it and how long it takes, and docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_redundant_tests.py"
  risk: medium
- id: speed-t11
  goal: "The redundant unit tests are gone, and both halves of the suite still pass"
  spec_refs:
    - "docs/plans/speed.md#finding-redundant-tests"
  depends_on: [speed-t10]
  non_goals:
    - "No test outside the script's list is deleted, and no product code changes"
  acceptance:
    - "Every deleted test is on the list the script wrote at this task's base commit, which is attached to the pull request"
    - "Branch coverage of factory/ is not lower than before the deletion"
    - "Helpers and fixtures used only by deleted tests are deleted too"
    - "The session entry records tests, lines, suite time and coverage before and after"
  verification:
    - "uv run pytest -q"
    - "uv run pytest -q --slow"
  risk: medium
```

Planned test additions, each a new file unless it says otherwise:

| Task | Tests | What they prove |
|---|---|---|
| `speed-t01` | In `tests/test_board.py` | Spend counts from midnight of the board's own moment |
| `speed-t02` | `tests/test_suite.py` | Nothing named runs the fast tests, `--slow` the slow ones, and a named slow file still runs |
| `speed-t03` | In `tests/test_ci_workflows.py` | Which job runs which half, and on which events |
| `speed-t04` | `tests/test_suite_reuse.py` | The rules' wording; the answered and the unanswered command forms; a flow with the review first |
| `speed-t05` | `tests/test_proof.py` | Reuse for the same tree; a new run after any change; CI's result and the base check |
| `speed-t06` | `tests/test_land_same_tree.py` | A stack of three; an independent pull request; a trunk that fails later; the dry run |
| `speed-t07` | `tests/test_worker_updates.py` | Tasks start during an update; each keeps its own code; the 6-hour limit |
| `speed-t08` | `tests/test_stats_time.py` | Medians, hours per step, double-recorded gates, an empty window |
| `speed-t09` | `tests/test_house_rules.py` | The rules are present; private names don't spread |
| `speed-t10` | `tests/test_redundant_tests.py` | The three verdicts on a small project |

Each verification filter must select the intended tests; zero matching tests is not a pass.

Prerequisite for `speed-t02`: **it is done by hand.** It needs the network to add packages, and agents work offline. Before its pull request merges, put the new packages in the sandbox's cache on every machine that runs the factory, from that branch: `UV_CACHE_DIR=~/.local/share/factory/software-factory/cache/uv uv sync --locked`. On 2027-01-01 that cache held pytest but not pytest-xdist. Without this step every agent run on the new `dev` fails to start its tests.

Prerequisite for `speed-t11`: **it is done by hand,** after running the script from `speed-t10`. Under `strict`, a task must start with failing tests, and a deletion has none.

After `speed-t05` and `speed-t06` merge: restart `factory land --watch` once the checkout is up to date. It doesn't reload its own code, and older code refuses a configuration with the new `land.ci_runs_unit_tests` setting.

Merged by a human: `speed-t03` changes `.github/`, `speed-t05` changes `.factory/config.yaml`, `speed-t09` changes `AGENTS.md`, and `speed-t05`, `speed-t06` and `speed-t07` are high risk. `factory land` reviews them and leaves the merge to you.

### Risks

1. **Reused results hide a real failure.** A test can pass once by luck. **Action:** only passes are reused, only for identical files and an identical command. The slow tests and a second run of the fast ones still run on `dev` after every merge, and a failure there stops landing.
2. **A slow test breaks after the merge.** A pull request no longer runs the slowest tests. **Action:** land stops at the first failure on `dev` and already names the commit that caused it. A contract that names a slow test still runs it before the pull request opens.
3. **Merging gets ahead of `dev`'s CI.** Several pull requests can land while the slow tests of the first still run. **Action:** each was tested as the exact code it put on `dev`, so only a slow test can fail late, and every push has its own CI run to find it in.
4. **Parallel tests fail each other.** **Action:** a working prototype ran all 1,505 tests in parallel without a failure on 2027-01-01. The only two that had failed were the width tests `speed-t01` fixes.
5. **Updating the checkout under a running task breaks it.** **Action:** each task gets its own copy of the factory's code, and its worktree already comes from `origin/dev` rather than from the checkout.
6. **The wiki and web-tools stacks change the same files.** `agents.py`, `db.py`, `gates.py`, `pipeline.py`, `stats.py` and `tools.py` are all in open pull requests. **Action:** both sides add separate functions, and land's fixer resolves conflicts. Land the web-tools stack first if it is ready, since it is nearly done.
7. **Changing many assertions uses up the test step.** Test-writing agents still hit their step limit. **Action:** each task is one behaviour in one or two modules, and [the tests each one changes](#tests-that-pin-todays-behaviour) are listed.

---

## Background and Evidence

### Where the time went

From this repository's board and the agents' transcripts, 2026-12-18 to 2026-12-31. Finished runs add up to 143 hours. Taking out 33 hours frozen in gaps of more than 30 minutes (one night the laptop was asleep for 10.4 hours with three runs open) and 4 hours of gates recorded twice leaves about **106 active hours**.

| Where | Measured |
|---|---|
| Agents running the whole suite | **459 times, 38.5 hours.** Builders 17 h, reviewers 12.6 h, test writers 6.2 h, fixers and resolvers 2.5 h |
| Gates, mostly the same suite | 138 runs, **25.3 hours**, median 10.9 minutes, slowest 30.7 |
| Both together | **64 of 106 hours, 60%** |
| Reviewers | 76 of 87 reviews ran the whole suite, minutes after the gates had passed it on the same commit |
| First run to first pull request | median 1.0 hour (41 tasks) |
| Pull request to merge | median **29.6 hours** (31 tasks) |

Landing one pull request takes about 40 minutes even when nothing goes wrong: CI on the restacked head (10 to 15), land's own gates (median 12.8), the lander's review (about 2), then CI on `dev` (10 to 14) before the next one is considered. A stack of six needs about four hours of that, one after another.

`dev` has no branch protection, so GitHub never reports a pull request as behind. Land's replay, which waits for that report, never starts. Independent pull requests therefore merge in combinations that were never tested together, and `dev`'s CI is the first to see them.

When `dev` moves, the worker starts nothing until every running task has finished. From 28 to 31 December that left up to 18 hours of free slots unused, not counting the night the laptop slept.

### Where the suite's time goes

1,505 tests take 1,763 seconds of test time.

| Group | Tests | Time |
|---|---|---|
| The 10 slowest | 10 | 27% |
| The 50 slowest | 50 | 51% |
| `tests/test_bench_swe_rebench.py` alone | 33 | 24% |
| Tests that only touch internals | 518 functions, 11,700 lines | **165 s, 9%** |
| Tests that go through a command, the page or a child process | 584 functions, 19,500 lines | 1,598 s, 91% |

Deleting every unit test would therefore save 9% of the suite. Running it in parallel without the slowest tests took 1 min 47 s with 8 processes, while two tasks were running. In slow tests, most of the time is spent starting `git`: a profile of two test files showed 41 of 57 seconds in child processes.

Test code grew by 14,700 lines since 18 December, against 7,900 lines of product code. That growth is why the suite got slow, and why `speed-t09` sets rules.

Comments are 2.6% of the characters in `factory/` and 7.4% in `tests/`; docstrings are 6.2% and 9.7%. Removing them would not make runs noticeably faster.

### The midnight failure

On 2027-01-01 at 00:01 UTC, CI on `dev` and three pull requests failed on `test_todays_spend_and_the_workers_budget` alone. It records a run "ten minutes ago" and expects it in today's spend, so it fails for the first ten minutes of every day. Landing stopped until the jobs were run again.

### Where the ideas come from

| Source | What it says | What this plan does |
|---|---|---|
| Paradigm, [swarms](https://www.paradigm.xyz/writing/swarms) | "Remove all unit tests written by the agent now and ban them in your AGENTS.md"; use deterministic simulation tests instead | Bans new tests of internals. Deletes old ones only when nothing is lost, because they are 9% of the time |
| The same post | "Comments waste tokens and they confuse agents... Remove them" | A rule for new comments. The old ones cost little here |
| The same post | "Push to master (hello merge queue) and remove CI", which the author calls controversial | Keeps the tests and removes the repeats |
| Lauren Tan (@poteto, SpaceXSI), in [captions of a stream](https://postgrok.com/sources/2026-10-05-youtube-poteto-software-factory) | "Every time you see a mistake ... how do I turn this into a lint rule?" | `tests/test_house_rules.py` enforces what a test can enforce |
| [A write-up of her talk](https://taude.xyz/posts/stop-saying-software-factory-start-saying-lint-rule/) | More integration and end-to-end tests, fewer unit tests, plus mutation testing (the author's summary) | End-to-end tests stay. Mutants decide which unit tests go |
| [Instant Software Factories](https://arxiv.org/html/2610.36254v1), two factories at one company | A merge queue rejected 29 failing pull requests and delayed the others by a median of 26 minutes; end-to-end tests moved to nightly runs | Land stays a queue that tests the exact result. Slow tests run after each merge rather than nightly |

Her pages are secondary sources, and the numbers in them disagree with each other. None of the sources measures how test time affects a factory's speed, so the targets here rest on this repository's own figures.

---

## Design

### Tests that depend on the clock or the terminal

`DB.spent_today(now=None)` computes midnight from `now`. `board.load` already receives `now` and passes it on. Its other callers, `worker.py` and `observe.py`, are unchanged.

pytest-xdist sets `COLUMNS=80` in its workers, and `factory top` cuts its lines to that. An autouse fixture in `tests/conftest.py` calls `monkeypatch.delenv("COLUMNS", raising=False)`. Tests that need a width set it themselves.

### The fast suite

This is the prototype that ran on 2027-01-01. In `pyproject.toml`:

```toml
[dependency-groups]
dev = ["pytest>=8", "pytest-xdist>=3.6", "pytest-cov>=5"]

[tool.pytest.ini_options]
testpaths = ["tests"]
addopts = "-n auto --dist worksteal"
markers = ["slow: runs after a merge, with --slow, or when named"]
```

In `tests/conftest.py`:

```python
def _suite(config):
    """Which tests this command runs: `named` when it selects any itself, else `fast` or `slow`."""
    if (config.args_source is not pytest.Config.ArgsSource.TESTPATHS
            or config.option.keyword or config.option.markexpr):
        return "named"
    return "slow" if config.option.slow else "fast"


def pytest_addoption(parser):
    parser.addoption("--slow", action="store_true", help="run only the slow tests")


def pytest_configure(config):
    config.suite = config.workerinput["suite"] if hasattr(config, "workerinput") else _suite(config)


def pytest_configure_node(node):
    node.workerinput["suite"] = node.config.suite


def pytest_xdist_auto_num_workers(config):
    return 0 if _suite(config) == "named" else min(8, os.cpu_count() or 1)


def pytest_collection_modifyitems(config, items):
    if config.suite == "named":
        return
    keep = [i for i in items if (i.get_closest_marker("slow") is not None) == (config.suite == "slow")]
    config.hook.pytest_deselected(items=[i for i in items if i not in keep])
    items[:] = keep
```

Two mistakes cost the prototype a run each:
- Use `args_source` to tell whether a path was given. Reading the raw arguments takes the value of `-p no:cacheprovider` for a path.
- Workers parse the command line again and don't see attributes set in the main process. `pytest_configure_node` hands them the choice.

The options live in the repository rather than in `unit_tests`, so each commit carries its own way to run. The gates read `.factory/config.yaml` from the main checkout but run in the pull request's worktree. A changed command would break every open pull request on an older base.

Results: 1,449 fast tests in 2 min 54 s and 56 slow ones in 3 min 36 s, with both running at once beside the factory's own work.

### The slow tests

Every test function that took more than 5 seconds on 2027-01-01. That is 54 functions, or 56 tests with their parameters, and about half of the suite's time.

| File | Tests to mark `@pytest.mark.slow` |
|---|---|
| `tests/test_bench.py` | `test_cells_record_why_they_failed`, `test_holdout_overuse_warns`, `test_parallel_cells_run_at_once_and_all_finish`, `test_screen_picks_the_most_informative_cases` |
| `tests/test_bench_check.py` | `test_mutants_are_deterministic`, `test_no_shipped_case_is_broken` |
| `tests/test_bench_swe_rebench.py` | `test_a_case_whose_gold_patch_fails_is_dropped`, `test_a_case_whose_template_counts_no_tests_is_dropped`, `test_a_cell_removes_its_containers`, `test_a_fail_to_pass_test_that_fails_is_a_false_pass`, `test_a_pass_to_pass_test_that_fails_is_regressed`, `test_a_prepared_case_hides_the_fix_and_its_tests`, `test_a_prepared_month_of_tasks_a_bench_run_scores`, `test_a_verified_cell_is_solved_when_every_listed_test_passes`, `test_bench_check_runs_the_swe_rebench_checks`, `test_prepare_again_changes_nothing`, `test_prepare_builds_every_task_of_the_month`, `test_prepare_preserves_repository_modes_and_symlinks`, `test_prepare_refuses_unusable_rows_with_reasons`, `test_prepare_retries_rows_refused_by_a_transient_image_failure`, `test_prepared_cases_are_holdout_in_the_suite_manifest`, `test_report_shows_the_month_and_its_refused_tasks`, `test_the_hidden_command_runs_the_test_patch_files`, `test_the_scored_patch_leaves_out_the_factory_files` |
| `tests/test_candidates.py` | `test_candidate_worktrees_are_removed_however_the_run_ends`, `test_later_attempts_and_reworks_build_one_change` |
| `tests/test_claims.py` | `test_a_stopped_run_ends_its_claim` |
| `tests/test_dev_lifecycle.py` | `test_a_plan_reaches_the_release_branch_through_dev` |
| `tests/test_land_fix.py` | `test_land_fixes_and_lands_every_blocked_pr`, `test_land_respects_fix_parallel_and_skips_running_tasks`, `test_land_starts_a_fix_for_each_blocker`, `test_land_stops_fixing_at_max_fixes` |
| `tests/test_land_handoff.py` | `test_a_one_shot_pass_ends_with_what_needs_you`, `test_land_shares_how_it_stopped` |
| `tests/test_land_rework.py` | `test_a_fresh_build_resets_the_hold_count`, `test_a_rework_clears_the_hold_and_land_reviews_the_new_head`, `test_after_max_holds_the_pr_waits_for_a_human`, `test_the_rework_feedback_holds_the_landers_findings_and_human_requests` |
| `tests/test_land_stuck.py` | `test_a_merge_refused_twice_needs_you_and_land_keeps_retrying`, `test_a_pr_its_own_run_is_working_on_is_not_missing_checks`, `test_land_records_the_open_promotion_pr`, `test_no_verdict_twice_needs_you_on_every_board` |
| `tests/test_loop_perf_cases.py` | `test_pinned_cases_export_reproducibly` |
| `tests/test_loop_perf_run.py` | `test_budget_and_interruption_cannot_turn_green`, `test_preview_resolves_both_real_configurations_without_calls`, `test_run_and_report_use_the_same_recorded_cells`, `test_schedule_overlap_does_not_start_a_second_run` |
| `tests/test_pipeline.py` | `test_a_task_runs_on_its_plans_flow_unless_flow_is_given` |
| `tests/test_release_review.py` | `test_a_release_review_holds_then_promotes` |
| `tests/test_tag_gate.py` | `test_the_gate_fails_when_a_hidden_check_fails`, `test_the_gate_passes_when_the_factory_lands_a_working_app`, `test_the_gate_stops_a_step_past_the_budget` |
| `tests/test_worker.py` | `test_a_checkout_it_cannot_fast_forward_is_left_alone_and_reported`, `test_one_worker_per_board_and_stop_worker_stops_it` |

### CI

| Job | Pull request | Push to `dev` or `main`, and a release |
|---|---|---|
| tests | fast | fast |
| slow tests | skipped | slow |
| end-to-end | yes | yes |
| package | yes | yes |

GitHub's runners for public repositories have 4 cores, so each half should take two to four minutes. Land already accepts a skipped check, both on a pull request (`ci.failing`) and on the trunk (`trunk_state`).

### Agents and the whole suite

`project_rules` states the rule from `unit_tests`, so it applies to every repository that sets it.

The reviewer's `run` tool gets the gates' result for `unit_tests` when its step comes after passing gates. A command is the whole suite when, after dropping `cd DIR &&`, leading environment settings, `timeout N`, `--offline`, other flags, redirections and a final `| tail`, `| head` or `| grep`, what is left equals a `unit_tests` command treated the same way.

| Command | With `unit_tests: ["uv run pytest -q"]` |
|---|---|
| `uv run pytest -q` | answered |
| `timeout 900 uv run --offline pytest -q 2>&1 \| tail -20` | answered |
| `uv run pytest -q --slow` | runs: it selects other tests |
| `uv run pytest -q tests/test_land.py` | runs |
| `uv run pytest -q -k midnight` | runs |
| `uv run pytest -q && ./check.sh` | runs: it does something else too |

A flag with a value the function doesn't know counts as a selection, so the command runs. When in doubt, it runs.

### Results by tree

A git tree is the hash of every file in a commit. Two commits with the same tree hold exactly the same code, whatever their history. A rebase onto a trunk that already has the same content changes the commit and keeps the tree.

```
proofs(tree TEXT, command TEXT, sha TEXT, source TEXT, output TEXT, at TEXT, PRIMARY KEY (tree, command))
```

`proof.Sandbox(inner, db, root, sha)` wraps the sandbox handed to `run_gates`, whose signature stays as it is: tests replace that function. Its `run(command)`:
1. runs the command as today if the worktree isn't clean at `sha`;
2. returns the recorded result when there is one, with `reused` set to the commit it passed on;
3. otherwise runs the command, and records it when `classify` says it passed.

`output` keeps the last lines, which hold the test count. Runs with `--no-sandbox` use the plain sandbox and record nothing.

CI is one more source, under the command name `ci`. Land and the refresh record it when every check at a pull request's head has finished and passed. GitHub tests the merge of the head and its base, not the head. The result belongs to the head's tree only if the head already contains the base branch's head, which `git merge-base --is-ancestor` checks. With `land.ci_runs_unit_tests`, a `ci` record also answers the `unit_tests` commands.

### Landing by tree

```
before   CI on the new head → gates → review → merge → CI on dev → next
after    (CI on the new head, only if these files are new) → review → merge → next
```

- **Behind** means `origin/TRUNK` is not an ancestor of the head. Land replays the first such pull request in each pass, as it does today for the ones GitHub reports.
- **The trunk's state** is red if any check failed. Otherwise it is green if all passed or its tree has a `ci` record, and it waits if neither. A squash merge of an up-to-date pull request gives the trunk that pull request's tree, so the record is already there.
- **In a stack,** the refresh after a merge rebases the next pull request onto the trunk. The files don't change, so its earlier CI result still counts. If the first one had to be replayed, the ones above it get new files and new CI runs, and those run at the same time.
- **A commit merged by hand** has no record, so land waits for its CI, as today.

### Updating without stopping

```
poll → trunk ahead and the checkout clean → fast-forward → load contracts → keep starting tasks
                                                  └→ factory code changed → copy to $FACTORY_HOME/code/SHA
```

A running task is a Python process that loads modules and prompts from the factory package as it goes, so the package must not change under it. The copy is `git archive SHA factory`. The launcher puts it first on the path with `python -c`, because `-m` would put the checkout's own `factory/` first, and Python 3.10 has no option to prevent that.

Each run still reads settings and its contract once, when it starts. A replaced role prompt under `.factory/agents/` or the threat model is read when its step starts, as today.

The worker's own process can't be replaced while it has children: after `exec` it would no longer know them. So it restarts when nothing runs, and after 6 hours of waiting it makes that happen.

`factory land` starts its fixes through the same launcher and gets the same copies. It still has to be restarted by hand for its own code.

### Times in factory stats

```
time                      median      total
  first run → PR          1.0 h
  PR → merge              29.6 h
  review                  15.5 min    32.4 h
  build                   13.5 min    28.7 h
  test                    16.7 min    25.7 h
  gates                   10.9 min    25.3 h
```

The pull request's time is the end of the task's first `pr` run; the merge time is its `merge` run.

### Rules for tests and comments

The section for `AGENTS.md`:

1. Test through a command, a web page, or a function that other modules call. Don't test a `_private` name.
2. Add to an existing test before writing a new one. One test per behaviour, not one per branch.
3. Mark a test `slow` when it takes more than 5 seconds.
4. Use a fixed time in tests, never "ten minutes ago".
5. Write a comment only for a reason the code can't show. Don't describe what the next line does.

Today 12 test files use private names of the factory package, 18 times in all. `tests/test_house_rules.py` holds the count for each file, and a count can only go down.

### Finding redundant tests

The script:
1. lists candidates: test functions that, with the helpers they call in their file, never use `main(`, `App(` or `subprocess` (518 today);
2. runs both halves of the suite with `--cov=factory --cov-branch --cov-context=test`, which records the branches each test covers;
3. goes through the candidates from the longest to the shortest, and marks one redundant when the tests that stay cover all its branches;
4. makes small deliberate bugs (mutants) in the lines those tests cover, with the existing generator in `factory/bench/mutate.py`, and keeps a test if it alone catches one;
5. writes the list. Tests that reach code through a child process record nothing there, which can only keep more tests.

### Tests that pin today's behaviour

| Task | Tests to change |
|---|---|
| `speed-t01` | `test_todays_spend_and_the_workers_budget` |
| `speed-t03` | `test_ci_runs_on_pushes_to_dev_with_the_end_to_end_job` |
| `speed-t05` | None expected |
| `speed-t06` | In `tests/test_land.py`: `test_one_pass_lands_one_pr_per_trunk_ci_run`, `test_a_behind_pr_waits_for_the_replay_land_makes`, `test_land_replays_the_next_behind_pr_onto_the_trunk`, `test_land_takes_a_stack_to_the_trunk_bottom_up`; and `tests/test_dev_lifecycle.py` |
| `speed-t07` | In `tests/test_worker.py`: `test_the_worker_fast_forwards_the_trunk_once_runs_finish`, `test_new_factory_code_restarts_the_worker` |

## Files Changed

| File | Change |
|---|---|
| `factory/db.py` | `spent_today(now)` (t01); the `proofs` table (t05) |
| `factory/board.py` | Passes `now` (t01) |
| `pyproject.toml`, `uv.lock`, `tests/conftest.py`, 16 test files | The two halves (t02) |
| `.github/workflows/ci.yml` | The slow job (t03) |
| `factory/agents.py`, `factory/tools.py`, `factory/pipeline.py` | The rule, and the answered command (t04) |
| `factory/proof.py` (new), `factory/gates.py`, `factory/pipeline.py`, `factory/land.py`, `factory/config.py`, `.factory/config.yaml` | Results by tree (t05) |
| `factory/land.py`, `factory/cli.py` | Landing by tree (t06) |
| `factory/worker.py`, `factory/scheduler.py` | Updating without stopping (t07) |
| `factory/stats.py` | Times (t08) |
| `AGENTS.md`, `factory/prompts/builder.md` | Rules (t09) |
| `benchmarks/redundant-tests/` (new) | The script (t10) |

## Test Plan

### Unit tests

None on their own: this plan's rules ask for tests through real entry points. `speed-t01` extends the existing test of `board.load`.

### End-to-end tests

Listed under the contracts. `speed-t06`'s stack test drives `factory land` through `cli.main` against the repository's stand-in for GitHub, with a real git origin. `speed-t07`'s drives `worker.run` with the existing fake clock and a real checkout.

## Verification

Once `speed-t08` and `speed-t06` have run for a week, compare `factory stats --since DATE` with the figures above:

| Figure | Before | Target |
|---|---|---|
| Gates, median | 10.9 min | under 3 min |
| First run to pull request, median | 1.0 h | under 40 min |
| Pull request to merge, median | 29.6 h | under 4 h |
| Pull request checks in CI | 10 to 15 min | under 5 min |

The pull request to merge figure also counts time when land wasn't running, or when a pull request waited for a person, and this plan changes neither.

If gates stay above 3 minutes, look at how many tasks run at once before adding processes: three tasks with 8 processes each already fill this machine's 22 cores.

## Cross-Workstream Coordination

- **Depends on:** nothing unfinished.
- **Required by:** none. Every other plan gets faster as these tasks land, so start them first.
- **Changes what these describe:**
  - [land](land.md): its rule of one landing per trunk CI run becomes one landing per tested tree (`speed-t06`).
  - [devbox](devbox.md): its worker no longer drains before each update (`speed-t07`).
  - [strict-flow](strict-flow.md): the flow is unchanged; its proving reviewer is given the gates' result (`speed-t04`).
  - [measure](measure.md): `factory stats` gains times (`speed-t08`).
- **Shares files with:** [wiki](wiki.md) and [web-tools](web-tools.md) (`agents.py`, `db.py`, `gates.py`, `pipeline.py`, `stats.py`, `tools.py`), and [polish](polish.md) (`cli.py`, the docs).

## Notes / Out of Scope

- **A shorter flow for low-risk tasks.** Considered and declined for now. The test-writing agent took about 25 of the 106 hours, and 131 of its 266 tries since mid-November gave nothing usable. `speed-t08` will show whether the faster suite changes that.
- **A laptop that sleeps.** Closing the lid on 30 December froze three runs for 10.4 hours. Starting the worker with `systemd-inhibit --what=sleep:handle-lid-switch factory start …` prevents it. An always-on server is [deploy](deploy.md)'s subject.
- **Landing several pull requests in one step,** and testing the next one while the first is still in CI. Worth looking at if landing is still the slowest part once `speed-t06` has run.
- **Faster test fixtures.** Most of a slow test's time goes on starting `git`. Copying a prepared repository instead of creating one is the next step if the fast half grows past 3 minutes.
- **Removing existing comments.** They are 2.6% of the product code.
