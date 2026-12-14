# Plan: Land Fixes

**Status:** Planned (2026-12-01). Workstream scoped; awaiting kickoff.

## Plan at a Glance

**Problem:** `factory land` merges only PRs that are already mergeable. A PR that conflicts with `dev`, whose CI fails, or that the lander held just waits until someone runs `factory run`. If `dev` requires branches to be up to date before merging, every PR is behind after each landing, so landing stalls after the first PR.

**Goal:** When this workstream is complete, `factory land` clears these blockers itself. A PR that is only behind `dev` is replayed onto it without an agent. A conflict, a failing check or a lander HOLD gets a quick fix flow: a *fixer* makes the smallest change that clears it, the gates run, and a *fix reviewer* checks the fix. The fix is pushed to the PR's own branch, and the lander reviews the new head before merging it, as before.

**In scope:** a built-in quick `fix` flow with its own fixer and fix-reviewer prompts; bringing a behind PR up to date; land starting fixes in the background with cost and count limits; docs.

**Out of scope:** acting on human review requests; fixing a PR someone else pushed to; changing what the lander checks; merging into `main`.

**Approach:**
1. Ship the quick `fix` flow and its two prompts.
2. Bring the next PR to land up to date with `dev` when GitHub says it's behind.
3. Have land start fixes for conflicts, failing CI and HOLDs in the background, within caps, and prove the whole loop end to end.
4. Document it.

**First tasks:** `land-fix-t01` (the fix flow) and `land-fix-t02` (behind PRs) share no files and can run in parallel.

> **Reading guide:** Start here for the purpose and scope. Read **Execution Plan** for sequencing and review boundaries, **Task Contracts** for factory-executable work, and **Design** plus the remaining sections for implementation detail.

---

## Execution Plan

### Locked Decisions

| Decision | Choice |
|---|---|
| Fixer and reviewer | **A quick built-in `fix` flow.** It has three steps. `fixer` is a build step with its own prompt: make the smallest change that clears the blocker in its feedback. Then the gates run. `fix-review` is a review step with its own prompt: does the change clear the blocker, change nothing else, and keep the contract? There is no planner, tester or verifier. It runs through the existing rework paths (conflict resolution, CI fix and lander-hold rework), so the fix lands on the PR's own branch, leased on its old head. The lander then reviews the new head before merging |
| What land fixes | **Conflicts with the trunk, a PR behind the trunk, failing CI and lander HOLDs.** A human's request for changes stays with `factory run`, which runs the task's full flow. So do a PR someone else pushed to and a task at either cap |
| Behind the trunk | **Replayed with no agent, one PR at a time.** When GitHub reports a PR as `BEHIND`, which only happens when branch protection requires up-to-date branches, land replays the task's commits onto the trunk with the restack's rebase. It does this only for the first such PR in plan order, since every landing puts the rest behind again. A replay that doesn't apply becomes a conflict for the fixer. When the replayed change is identical, the lander's MERGE carries over, but the gates run again at the new head |
| Execution | **In the background.** Land starts each fix as a child `factory run TASK --flow fix --quiet`, up to `land.fix_parallel` at a time, and keeps landing other PRs. A fixed PR is picked up by a later pass once its CI is green. A task already running anywhere on the board is skipped |
| Cost | **On whenever `land:` is configured, with caps.** `land.fix_max_cost` (default 3 USD) is each fix's `--max-cost`. `land.max_fixes` (default 2) caps the fixes land starts per task until its next fresh build. Past it, the PR waits for a human, with a note and a comment. `land.max_holds` still caps HOLDs as before |

### Milestones

| # | Outcome | Exit criteria | Parallelizable with |
|---|---|---|---|
| **M1** | A quick `fix` flow reworks an open PR with a fixer, the gates and a fix reviewer | The t01 tests in `tests/test_fix_flow.py` pass | M2 |
| **M2** | Land brings the next PR up to date with the trunk without an agent | The t02 tests in `tests/test_land.py` pass | M1 |
| **M3** | Land fixes conflicts, failing CI and HOLDs in the background, within caps, end to end | `tests/test_land_fix.py::test_land_fixes_and_lands_every_blocked_pr` and the other t03 tests in `tests/test_land_fix.py` pass | — |
| **M4** | Docs | `tests/test_templates.py::test_the_docs_describe_land_fixes` passes | — |

**Sequence:** `(M1 ∥ M2) → M3 → M4`.
- t01 changes the flows, prompts and `factory run`.
- t02 changes `factory/land.py`'s pass.
- t03 starts t01's flow from the pass and must come after t02, which also changes `factory/land.py`.

### Task Contracts

| Milestone | Task IDs | Coverage |
|---|---|---|
| **M1** | `land-fix-t01` | The built-in `fix` flow in `factory/flows.py` and `factory/config.py`; shipped step prompts `factory/prompts/fixer.md` and `factory/prompts/fix-review.md` and their lookup in `factory/agents.py`; `factory run --flow fix` in `factory/cli.py`; the scripted model; new `tests/test_fix_flow.py` |
| **M2** | `land-fix-t02` | Behind PRs in `factory/land.py` (with `factory/stack.py`'s rebase) and the PR state `factory/cli.py` reads; the fake `gh`; tests in `tests/test_land.py` |
| **M3** | `land-fix-t03` | Fixes started by land in `factory/land.py` and `factory/cli.py`; `land.max_fixes`, `land.fix_max_cost`, `land.fix_parallel` in `factory/config.py`; the `land_fixes` column in `factory/db.py`; new `tests/test_land_fix.py` with an end-to-end test |
| **M4** | `land-fix-t04` | `docs/architecture.md`, `docs/reference.md`, `README.md`, both copies of the factory-ops skill, `NEXT.md`; a test in `tests/test_templates.py` |

```yaml
- id: land-fix-t01
  goal: "A built-in `fix` flow reworks an open PR quickly: a `fixer` build step with its own shipped prompt makes the smallest change that clears the blocker in its feedback, the gates run, and a `fix-review` review step with its own shipped prompt checks the fix. `factory run TASK --flow fix` uses it for a conflict, failing CI or a review rework, and refuses a task with no open PR to rework"
  spec_refs:
    - "docs/plans/land-fix.md#the-fix-flow"
    - "factory/flows.py"
    - "factory/config.py"
    - "factory/agents.py"
    - "factory/cli.py"
    - "factory/pipeline.py"
    - "tests/fake_model.py"
  depends_on: []
  non_goals:
    - "factory land starting fixes (land-fix-t03), or bringing behind PRs up to date (land-fix-t02)"
    - "Changing the default or strict flows, the builder's or reviewer's prompts, or how reworks push"
    - "Fresh builds with the fix flow"
  acceptance:
    - "factory/flows.py defines FIX = Flow('fix', ...) with three steps: Step('fixer', 'build', max_steps=60, loop=('map', 'trim', 'nudge')), Step('gates', 'gates') and Step('fix-review', 'review', max_steps=40, loop=('trim',)). The config always has it next to default and strict, and a `flows:` entry named `fix` raises the ConfigError the other built-ins raise. `fixer` and `fix-review` are reserved step names"
    - "New factory/prompts/fixer.md starts `You are the FIXER`. It says the task's PR is blocked by what its feedback names: conflicted files, failing checks with their logs, or a reviewer's findings. The fixer makes the smallest change that clears that blocker and keeps the contract's acceptance criteria. It adds no features or refactors and touches no test line the task's test step wrote. If the blocker can't be cleared with a small change, it says so with `RESULT: BLOCKED` and the reason"
    - "New factory/prompts/fix-review.md starts `You are the FIX REVIEWER` and keeps the reviewer's `VERDICT: APPROVE` / `VERDICT: CHANGES` format. It approves only when the change clears the named blocker, changes nothing unrelated, and leaves the contract's acceptance criteria and non-goals intact"
    - "agents.step_prompt_source looks for a step's own prompt in .factory/agents/<step name>.md, then in the shipped factory/prompts/<step name>.md, and only then uses its kind's prompt. So the fix flow's steps get the fixer and fix-review prompts unless a repository overrides them, and `factory prompt fixer` prints the one in use"
    - "`factory run TASK --flow fix` on a task whose status is conflict, ci_failed or changes_requested runs that rework with the fix flow. The fixer's feedback is the conflict brief, the failing checks or the review requests. Then come the gates, then fix-review, and no verifier. The fix is pushed to the same PR, leased on its old head, as other reworks are. On a task in any other status it exits 2 with `the fix flow reworks an open PR: TASK is STATUS`. The runs record flow `fix`"
    - "tests/fake_model.py recognises `You are the FIXER` and `You are the FIX REVIEWER` as the roles FIXER and FIX REVIEWER"
  verification:
    - "uv run pytest -q tests/test_fix_flow.py::test_the_fix_flow_is_built_in_and_reserved tests/test_fix_flow.py::test_fix_steps_use_their_shipped_prompts_unless_overridden tests/test_fix_flow.py::test_the_fix_flow_refuses_a_task_without_an_open_pr tests/test_fix_flow.py::test_a_ci_fix_runs_the_fixer_gates_and_fix_review_and_pushes_the_pr"
    - "uv run pytest -q tests/test_fix_flow.py tests/test_flows.py tests/test_config.py tests/test_pipeline.py tests/test_merges.py"
  risk: medium

- id: land-fix-t02
  goal: "factory land brings the next PR to land up to date with the trunk without an agent: when GitHub reports that PR as BEHIND, land replays the task's commits onto origin/TRUNK, pushes them leased on the old head, and records the new head as the task's candidate. A replay that doesn't apply marks the task conflict. An unchanged replay keeps the lander's MERGE"
  spec_refs:
    - "docs/plans/land-fix.md#behind-the-trunk"
    - "factory/land.py"
    - "factory/stack.py"
    - "factory/cli.py"
    - "tests/conftest.py"
    - "tests/test_land.py"
  depends_on: []
  non_goals:
    - "Agent fixes for conflicts, CI or holds (land-fix-t01 and t03)"
    - "Rebasing PRs that GitHub doesn't report as BEHIND, or more than one PR per pass"
    - "Changing how the refresh restacks stacked PRs"
  acceptance:
    - "The PR state land reads includes GitHub's mergeStateStatus. land.readiness reports `behind TRUNK` for an open PR whose mergeStateStatus is BEHIND and that would otherwise be ready, and --dry-run prints it as `waits: behind TRUNK (land replays it)`"
    - "In a pass, only the first behind PR in plan order is replayed. It uses stack.rebase(task's base..candidate onto origin/TRUNK), pushed with --force-with-lease on the old head. The board then records the new head as candidate_sha and the trunk sha as base_sha, and the PR gets one comment, `Replayed onto TRUNK at SHA by factory land: no conflicts`. The other behind PRs wait for later passes"
    - "When the replayed commits have the same patch as before (equal `git patch-id --stable` over base..candidate), the newest land review with outcome merge at the old head counts for the new head, so no new lander review runs. The gates still run at the new head before a merge"
    - "A replay that doesn't apply pushes nothing and sets the task's status to conflict, with the note `behind TRUNK and its commits conflict with it: factory land fixes it, or factory run TASK`"
    - "A merge that GitHub refuses because the head branch is out of date is treated as BEHIND on the next pass"
    - "The fake gh in tests/conftest.py reports a PR's mergeStateStatus from its state file (default CLEAN)"
  verification:
    - "uv run pytest -q tests/test_land.py::test_land_replays_the_next_behind_pr_onto_the_trunk tests/test_land.py::test_an_unchanged_replay_keeps_the_lander_merge tests/test_land.py::test_a_replay_that_does_not_apply_becomes_a_conflict"
    - "uv run pytest -q tests/test_land.py tests/test_land_rework.py tests/test_stack.py tests/test_dev_lifecycle.py"
  risk: medium

- id: land-fix-t03
  goal: "factory land fixes what blocks a PR: for a task in a selected plan that is conflict, ci_failed or held by the lander, it starts `factory run TASK --flow fix` in the background, up to land.fix_parallel at once, with land.fix_max_cost as each fix's budget and at most land.max_fixes fixes per task until its next fresh build. Past that, the PR waits for a human. An end-to-end test lands every PR of a plan through a conflict, a failing check and a HOLD"
  spec_refs:
    - "docs/plans/land-fix.md#land-starts-fixes"
    - "factory/land.py"
    - "factory/cli.py"
    - "factory/config.py"
    - "factory/db.py"
    - "factory/scheduler.py"
    - "tests/test_dev_lifecycle.py"
    - "tests/conftest.py"
  depends_on: [land-fix-t01, land-fix-t02]
  non_goals:
    - "Fixing a human's request for changes, a PR someone else pushed to, or a stacked PR whose dependency hasn't landed"
    - "Changing the lander, its hold cap, or what makes a head ready"
    - "Claims across boards (devbox-t08)"
  acceptance:
    - "land: accepts `max_fixes` (non-negative integer, default 2), `fix_max_cost` (positive number, default 3.0) and `fix_parallel` (positive integer, default 2), each with the ConfigError other land keys give when invalid. The tasks table gains `land_fixes` (integer, default 0), which a fresh build resets to 0, as it does land_holds"
    - "In each pass, after its landings, land starts a fix for each task in the selected plans that meets four conditions. Its status is conflict or ci_failed, or changes_requested with a land_hold. No live process is running it on the board. Its land_fixes is below land.max_fixes. And fewer than land.fix_parallel fixes started by this land process are still running. It launches `factory run TASK --flow fix --quiet --max-cost FIX_MAX_COST --max-attempts 2` as a detached child in the checkout (as the plan scheduler launches tasks), increments land_fixes, and logs `TASK: fixing BLOCKER (pid N)`, where BLOCKER is `a conflict with TRUNK`, `failing CI (CHECKS)` or `the lander's hold`"
    - "Under --watch, land reaps its finished children each pass and logs `TASK: fix finished: STATUS`. A one-shot land starts fixes and exits without waiting. A fixed PR is judged afresh by a later pass once its CI is green: gates at the new head, then the lander"
    - "A task whose land_fixes has reached land.max_fixes and that is still blocked gets the note `fixed N times by factory land: fix it by hand or factory run TASK` and one PR comment saying so, and land starts no more fixes for it. --dry-run prints `would fix: BLOCKER` or `waits for a human: fixed N times by factory land` for blocked tasks and starts nothing"
    - "New tests/test_land_fix.py has four tests: test_land_starts_a_fix_for_each_blocker, test_land_respects_fix_parallel_and_skips_running_tasks, test_land_stops_fixing_at_max_fixes and test_land_fixes_and_lands_every_blocked_pr. The last uses a real git repository whose bare origin has main and dev, a config with `trunk: dev` and a land: block, the fake gh, and scripted models for every role including the fixer, fix reviewer and lander. It goes only through `factory sync`, `factory run PLAN`, `factory land --watch` (stopped once the plan has landed) and `factory status`, and runs land's fix children in-process through the same launch hook the plan scheduler's tests use. Its plan has three tasks. One conflicts with dev after another lands, one has a failing check, and one the lander holds once. Each is fixed by one fix-flow run and then landed, all three end merged, and no fix ran a verifier or a tester"
  verification:
    - "uv run pytest -q tests/test_land_fix.py::test_land_starts_a_fix_for_each_blocker tests/test_land_fix.py::test_land_respects_fix_parallel_and_skips_running_tasks tests/test_land_fix.py::test_land_stops_fixing_at_max_fixes tests/test_land_fix.py::test_land_fixes_and_lands_every_blocked_pr"
    - "uv run pytest -q tests/test_land_fix.py tests/test_land.py tests/test_land_rework.py tests/test_config.py tests/test_db.py tests/test_dev_lifecycle.py"
  risk: high

- id: land-fix-t04
  goal: "The docs describe land fixes: the quick fix flow with its fixer and fix reviewer, the behind-the-trunk replay, the fixes factory land starts in the background, their caps, and what still needs a human. NEXT.md marks item 27 done"
  spec_refs:
    - "docs/plans/land-fix.md"
    - "docs/architecture.md#landing-on-the-trunk"
    - "docs/reference.md"
    - "README.md"
    - ".claude/skills/factory-ops/SKILL.md"
    - "NEXT.md"
    - "tests/test_templates.py"
  depends_on: [land-fix-t03]
  non_goals:
    - "Any code change"
    - "AGENTS.md, factory/templates/agents-section.md, or the specification chapters under docs/spec/"
  acceptance:
    - "docs/architecture.md's `Landing on the trunk` has a subsection headed `### Fixes`. It covers which blockers land fixes (conflicts, behind the trunk, failing CI, HOLDs) and which wait for a human (human review requests, someone else's push, either cap). It also covers the behind replay with no agent and the carried MERGE, the fix flow's steps and prompts, the background children, and land.max_fixes, land.fix_max_cost and land.fix_parallel. Its Agent flows section lists `fix` as a third built-in flow"
    - "docs/reference.md describes the three new land keys with their defaults, the `fix` flow, `factory prompt fixer` and `factory prompt fix-review`, and the new --dry-run lines. It has troubleshooting rows for `fixed N times by factory land`, `behind TRUNK and its commits conflict with it`, and `the fix flow reworks an open PR`"
    - "README.md's `Run the lander` says land fixes conflicts, failing CI and holds by itself within those caps, and that the fixes spend from the same OPENROUTER_API_KEY"
    - ".claude/skills/factory-ops/SKILL.md and factory/templates/skills/factory-ops/SKILL.md, which stay identical, have a request row for a PR land keeps fixing or has stopped fixing, with `factory show TASK --step fixer` and the caps"
    - "NEXT.md's item 27 is marked done with a link to the architecture section"
  verification:
    - "uv run pytest -q tests/test_templates.py::test_the_docs_describe_land_fixes"
    - "uv run pytest -q tests/test_templates.py"
  risk: low
```

Planned test additions:
- **`land-fix-t01`:** a new `tests/test_fix_flow.py` with `test_the_fix_flow_is_built_in_and_reserved`, `test_fix_steps_use_their_shipped_prompts_unless_overridden`, `test_the_fix_flow_refuses_a_task_without_an_open_pr` and `test_a_ci_fix_runs_the_fixer_gates_and_fix_review_and_pushes_the_pr`.
- **`land-fix-t02`:** `test_land_replays_the_next_behind_pr_onto_the_trunk`, `test_an_unchanged_replay_keeps_the_lander_merge` and `test_a_replay_that_does_not_apply_becomes_a_conflict` in `tests/test_land.py`.
- **`land-fix-t03`:** a new `tests/test_land_fix.py` with `test_land_starts_a_fix_for_each_blocker`, `test_land_respects_fix_parallel_and_skips_running_tasks`, `test_land_stops_fixing_at_max_fixes` and the end-to-end `test_land_fixes_and_lands_every_blocked_pr`.
- **`land-fix-t04`:** `tests/test_templates.py::test_the_docs_describe_land_fixes`.

Every task runs under the repository's `strict` flow. Each one's first verification command names only new tests, which fail before the change, and no task adds more than four. Every task adds its own session log entry under `docs/sessions/`.

`land-fix-t03` is `risk: high` because land starts paid runs unattended. The lander leaves it for a human to merge.


### Risks

1. **Unattended spending.** Land now starts builder runs, not just lander reviews. **Action:**
   - Each fix has a `--max-cost` (`land.fix_max_cost`, default 3 USD) and at most 2 build attempts.
   - Only `land.fix_parallel` fixes run at once.
   - A task gets at most `land.max_fixes` land-started fixes before a human decides.
   - Every fix is logged with its pid and shows in `factory top`.
2. **A fix that loops.** A fix can clear one blocker and earn a HOLD, whose fix fails CI, and so on. **Action:** `land.max_fixes` counts every land-started fix since the last fresh build, whatever the blocker, and `land.max_holds` still caps HOLDs.
3. **The "small" fix grows.** **Action:**
   - The fixer's prompt limits it to the blocker and lets it give up with `RESULT: BLOCKED`.
   - The fix reviewer rejects unrelated changes.
   - The gates include `acceptance_untouched`, so locked tests can't be edited.
   - The lander still reviews the whole PR at the new head.
4. **Two processes fix one task.** A plan run, the devbox worker (when built) or a second land may also start a rework. **Action:** land skips any task with a live process on the board. Across boards, devbox-t08's claims cover it, and the pushes are leased on the old head, so a loser changes nothing.
5. **Replays churn CI.** Rebasing every behind PR after each landing would rerun every PR's CI. **Action:** only the next PR to land is replayed, and only when GitHub says it's BEHIND. A clean replay keeps the lander's MERGE, so landing costs a gate run, not another review.
6. **A fix starts from a stale view.** **Action:** each pass starts with the refresh. A child `factory run` re-reads the task's status and PR, and exits without changes when the PR was already fixed or merged.

---

## Background and Evidence

- **What `factory land` does today.** A PR's readiness (`factory/land.py:19-66`) returns `waits` for any status other than `pr_open`, so `conflict`, `ci_failed` and a held `changes_requested` just wait. The land plan deferred starting reworks from land (docs/plans/land.md, Notes: "Starting reworks from `factory land`").
- **The fixes already exist as reworks.** `factory run TASK` picks one by the task's status (`factory/cli.py:200-220`): a conflict replays and resolves, `ci_failed` fixes with the check logs, and `changes_requested` addresses the requests, including a lander hold (land-t05). A rework enters the flow at its build step (`factory/pipeline.py:1026`), skipping planner and tester. It then runs every gates, review and verify step, and pushes the same PR leased on its old head. Under `strict` that is a 170-step build, a proving review and a verifier, which is more than a merge blocker needs.
- **Behind PRs stall landing.** The README's `dev` protection sets `"strict": true`, so GitHub refuses a merge whose head is behind the base. After each landing every other PR is behind. Land logs the refusal and keeps the MERGE decision (`factory/land.py`, `run_pass`), but nothing updates the branch. `stack.rebase` (`factory/stack.py:96-115`) already replays a task's commits onto a new base and pushes them leased, without an agent.
- **Background runs.** The plan scheduler starts tasks as detached `factory run TASK --quiet` children (`factory/scheduler.py:50-55`), and skips tasks running elsewhere.
- **Step prompts.** A step whose name differs from its kind can have its own prompt, but only as a repository override (`factory/agents.py:121-127`). A shipped flow needs shipped step prompts.

## Design

### The fix flow

```text
FIX = fixer (build, 60 steps, map/trim/nudge) → gates → fix-review (review, 40 steps, trim)

factory run TASK --flow fix      (status conflict | ci_failed | changes_requested)
  rework entry ── conflict: replay onto the trunk, brief = conflicted files and both sides
               ── ci_failed: build on the head, brief = failing checks and their logs
               ── changes_requested: build on the head, brief = lander findings / review requests
  fixer ─► gates ─► fix-review ── CHANGES ─► fixer (≤ 2 attempts)
                       └ APPROVE ─► push to the PR branch (leased on the old head) · comment
```

The prompts are `factory/prompts/fixer.md` (`You are the FIXER`) and `factory/prompts/fix-review.md` (`You are the FIX REVIEWER`). A repository can override them with `.factory/agents/fixer.md` and `.factory/agents/fix-review.md`, and can point `models` at the build and review kinds as usual, or set `model` on the steps of its own flow.

### Behind the trunk

```text
pass ─► first PR in plan order that is otherwise ready and mergeStateStatus == BEHIND
          stack.rebase(base..candidate onto origin/TRUNK)  (no agent)
            applies ─► push leased · candidate_sha/base_sha updated · comment
                       patch-id unchanged? ─► lander's MERGE carries over; gates run at the new head
            doesn't ─► status conflict ─► a fix (t03)
```

### Land starts fixes

```text
end of a land pass
  for task in selected plans (plan order):
    blocked = conflict | ci_failed | changes_requested with land_hold
    skip: no blocker · a live process runs it · land_fixes ≥ max_fixes (note + comment once)
    while running fixes < fix_parallel:
      Popen factory run TASK --flow fix --quiet --max-cost fix_max_cost --max-attempts 2
      land_fixes += 1 · log "TASK: fixing BLOCKER (pid N)"
  --watch: reap finished children, log their status
later pass: fixed head ─► CI green ─► gates ─► lander ─► merge
```

New `land:` keys:

```yaml
land:
  max_fixes: 2          # land-started fixes per task until its next fresh build
  fix_max_cost: 3.0     # each fix's --max-cost, USD
  fix_parallel: 2       # fixes running at once from one land process
```

## Files Changed

| File | Change |
|---|---|
| `factory/flows.py`, `factory/config.py` | The built-in `fix` flow and reserved step names (t01); three `land:` keys (t03) |
| `factory/prompts/fixer.md`, `factory/prompts/fix-review.md` | New step prompts (t01) |
| `factory/agents.py` | Shipped step prompts by step name (t01) |
| `factory/cli.py` | `factory run --flow fix` refuses without an open PR (t01); PR state with mergeStateStatus (t02); starting and reaping fixes, dry-run lines (t03) |
| `factory/land.py` | `behind` readiness and the replay (t02); finding blocked tasks and the fix cap (t03) |
| `factory/db.py` | `land_fixes` column (t03) |
| `tests/fake_model.py` | FIXER and FIX REVIEWER roles (t01) |
| `tests/conftest.py` | mergeStateStatus in the fake gh (t02) |
| `tests/test_fix_flow.py` | New (t01) |
| `tests/test_land.py` | Three tests (t02) |
| `tests/test_land_fix.py` | New, with the end-to-end test (t03) |
| `docs/architecture.md`, `docs/reference.md`, `README.md`, both factory-ops skills, `NEXT.md` | Docs (t04) |
| `tests/test_templates.py` | Docs test (t04) |

## Test Plan

### Unit tests

- `tests/test_fix_flow.py` (t01):
  - the flow is built in and reserved;
  - its steps get the shipped prompts unless overridden;
  - it refuses a task with no open PR;
  - a CI fix runs fixer, gates and fix-review, with no verifier, and pushes the same PR.
- `tests/test_land.py` (t02):
  - the next behind PR is replayed and recorded;
  - an unchanged replay keeps the MERGE;
  - a replay that doesn't apply becomes a conflict.
- `tests/test_land_fix.py` (t03):
  - one fix per blocker kind;
  - `fix_parallel` and running tasks are respected;
  - fixing stops at `max_fixes` with a note and one comment.

### End-to-end tests

- `tests/test_land_fix.py::test_land_fixes_and_lands_every_blocked_pr` (t03). A plan whose three PRs hit a conflict, a failing check and a HOLD ends with all three merged, through `factory sync`, `factory run PLAN`, `factory land --watch` and `factory status`, with scripted models and the fake `gh`.

## Verification

- Every task's verification commands, and `uv run pytest -q`.
- By hand after t03 merges, on this repository with `dev` protected as the README says:
  1. Let two PRs become ready and watch `factory land --watch` land the first, replay the second, and land it after its CI.
  2. Make one PR conflict and check that land starts `factory run TASK --flow fix`, the PR gets the fix, and a later pass lands it.

## Cross-Workstream Coordination

- **Depends on:** [land](land.md) (done): `factory land`, holds as rework, the restack's rebase.
- **Required by:** [land-handoffs](land-handoffs.md): reports land's fixes as `fixing`, and the fix cap and a reviewer's request as cases that need a person, with their next step. It also moves the hold and fix counts into a record on GitHub, so `land.max_holds` and `land.max_fixes` hold across every machine running land.
- **Related:** [devbox](devbox.md). Its worker (`factory start`) starts conflict, CI and review reworks with each plan's full flow, and its claims (devbox-t08) keep two boards from building one task. A task land is fixing has a live process, so the worker skips it, and the leased pushes keep a lost race harmless.
- **Overlaps, with no ordering:** release-review-t01 to t04 change `factory/agents.py`, `factory/config.py`, `factory/flows.py`, `factory/db.py`, `factory/cli.py`, `factory/land.py`, `tests/conftest.py` and `tests/fake_model.py`. devbox and security-review tasks change `factory/cli.py`, `factory/config.py` and `factory/pipeline.py`. The factory's conflict resolution handles these.

## Notes / Out of Scope

- **Human review requests.** A person asking for changes gets the task's full flow through `factory run`. Land doesn't fix them.
- **PRs someone else pushed to.** They stay human-only, as land-t02 made them.
- **Replaying every behind PR at once.** Only the next one to land is replayed. Replaying ahead would rerun CI for PRs that will be behind again after the next landing.
- **Merging the trunk into a PR instead of replaying.** A merge commit would keep the push a fast-forward. Replays match what the restack and conflict resolution already do.
- **Choosing the fix flow per repository.** Land always starts the built-in `fix` flow. A repository changes it through the two prompt overrides; a `land.fix_flow` key is deferred.
- **Fix statistics.** Fix runs record their flow, cost and outcome. `factory stats` can split by the `fix` flow, but doesn't report land's fix rates separately.
