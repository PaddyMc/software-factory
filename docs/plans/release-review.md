# Plan: Release Review

**Status:** Planned (2026-12-01). Workstream scoped; awaiting kickoff.

## Plan at a Glance

**Problem:** Each factory change is reviewed on its own before it lands on `dev`. Nothing reviews everything that goes into `main` together. When you merge the promotion PR, you read a list of tasks and decide alone whether they fit together. Two changes that each looked fine can disagree with each other, or leave the docs behind.

**Goal:** When this workstream is complete, running `factory promote` also asks a read-only agent, the *releaser*, to read the whole change from `main` to `dev`. Its release notes and findings open the promotion PR. A `release review` check on the PR turns green when it finds nothing blocking and red when it does. You still merge the PR yourself.

**In scope:** the releaser role and its prompt; one review per `dev` commit, run when you run `factory promote`; the notes and findings in the PR; the `release review` check; docs.

**Out of scope:** merging into `main` automatically; fixing what the releaser finds; release notes in a file or a GitHub release; showing reviews on the board pages.

**Approach:**
1. Add the releaser: a prompt, a model setting, and a verdict of PROMOTE or HOLD.
2. Run one review of a `dev` commit and keep it on the board.
3. Have `factory promote` run it and put the result at the top of the PR.
4. Post the result as a check that `main`'s branch protection can require, without pausing landing on `dev`.
5. Document it.

**First task:** `release-review-t01`, the releaser role, comes first because everything else runs it.

> **Reading guide:** Start here for the purpose and scope. Read **Execution Plan** for sequencing and review boundaries, **Task Contracts** for factory-executable work, and **Design** plus the remaining sections for implementation detail.

---

## Execution Plan

### Locked Decisions

| Decision | Choice |
|---|---|
| What the agent produces | **Release notes plus a review of the whole change.** One read of the `main`..`dev` diff gives both. The notes are for the person merging: what's new, breaking changes and upgrade steps, and what to try first. The findings cover problems between tasks, not each task again |
| What its verdict does | **It posts a check.** The report opens the promotion PR, and the factory sets a commit status named `release review` on the reviewed head: success on PROMOTE, failure on HOLD. `main`'s branch protection can require it. You still merge the PR, and that merge remains the release approval |
| When it runs | **When you run `factory promote`.** A review covers one `dev` commit and is reused for that commit. The promote that `factory land` runs after each landing never starts a review: it marks the last review as out of date and sets the check to pending. So you pay for one review per release, not one per landing |
| After a HOLD | **You act on the findings.** They are listed as `file:line` items with the tasks involved. You fix them by hand or plan tasks for them, the fixes land on `dev`, and your next `factory promote` reviews the new head. Nothing is rebuilt or reverted automatically |
| Trust model | **Read-only, like the lander.** The releaser reads a throwaway worktree at `dev`'s head and diffs it against the merge base with `main`. It cannot write, run commands, reach the network or call GitHub. The factory's own code posts the status and edits the PR |
| Landing while held | **A HOLD never pauses landing.** `factory land` ignores the `release review` status when it decides whether `dev` is green, since the fixes a HOLD asks for have to land on `dev` |

### Milestones

| # | Outcome | Exit criteria | Parallelizable with |
|---|---|---|---|
| **M1** | The releaser role exists and gives a PROMOTE or HOLD verdict | The t01 tests in `tests/test_releaser.py` pass | — |
| **M2** | One review of a `dev` commit runs and is kept on the board | The t02 tests in `tests/test_releaser.py` pass | — |
| **M3** | `factory promote` runs the review and puts it at the top of the promotion PR | The t03 tests in `tests/test_promote.py` pass | — |
| **M4** | The review is a `release review` check that doesn't pause landing, shown end to end | `tests/test_release_review.py::test_a_release_review_holds_then_promotes` and the t04 tests in `tests/test_promote.py` and `tests/test_land.py` pass | — |
| **M5** | Docs | `tests/test_templates.py::test_the_docs_describe_the_release_review` passes | — |

**Sequence:** `M1 → M2 → M3 → M4 → M5`. Each task builds on the code and test files of the one before it: t01 and t02 share `tests/test_releaser.py`, t02 to t04 change `factory/promote.py`, and t05 documents what t01 to t04 built.

### Task Contracts

| Milestone | Task IDs | Coverage |
|---|---|---|
| **M1** | `release-review-t01` | New `factory/prompts/releaser.md`; the `release` role in `factory/agents.py`, `factory/config.py` and `factory/flows.py`; new `tests/test_releaser.py` |
| **M2** | `release-review-t02` | New `factory/releaser.py`; the `release_reviews` table in `factory/db.py`; the selection shared with `factory/promote.py`; tests in `tests/test_releaser.py` |
| **M3** | `release-review-t03` | `factory/promote.py` and `factory promote` in `factory/cli.py`; tests in `tests/test_promote.py`; `--no-review` in the existing promote calls of `tests/test_promote.py` and `tests/test_dev_lifecycle.py` |
| **M4** | `release-review-t04` | Commit statuses in `factory/promote.py`; `trunk_state` in `factory/land.py`; the fake `gh` in `tests/conftest.py` and the releaser in `tests/fake_model.py`; new end-to-end `tests/test_release_review.py` |
| **M5** | `release-review-t05` | `docs/architecture.md`, `docs/reference.md`, `README.md`, both copies of the factory-ops skill, `NEXT.md`; a test in `tests/test_templates.py` |

```yaml
- id: release-review-t01
  goal: "`release` is an agent role that reviews a whole promotion: a shipped read-only prompt (factory/prompts/releaser.md) whose report holds release notes, findings and `VERDICT: PROMOTE` or `VERDICT: HOLD`. `models.release` and `max_steps.release` configure it, `factory prompt release` prints it, and a release step runs without a task contract"
  spec_refs:
    - "docs/plans/release-review.md#the-releaser"
    - "factory/agents.py"
    - "factory/config.py"
    - "factory/flows.py"
    - "factory/prompts/lander.md"
    - "tests/test_lander.py"
  depends_on: []
  non_goals:
    - "Running the role from factory promote, or recording its runs (release-review-t02 and t03)"
    - "Commit statuses (release-review-t04) and docs other than the prompt itself (release-review-t05)"
    - "Changing the lander, its prompt or its verdict parsing"
    - "Adding `release` to this repository's .factory/config.yaml"
  acceptance:
    - "New factory/prompts/releaser.md has frontmatter `model: openrouter:z-ai/glm-5.3` and `max_steps: 60`, and its text starts `You are the RELEASER`. It says the releaser reviews the whole change from the release branch to the trunk, which carries several tasks that were each reviewed alone. It cannot edit files, run commands, reach the network or call GitHub. It starts with `git_diff(stat=True)`. It looks for problems between tasks and across the release, not each task's acceptance criteria again: tasks that conflict with or duplicate each other; docs, reference or README text that no longer matches the code; CLI flags, config keys or board columns removed or renamed without docs or a migration; scratch or debug files; deleted or skipped tests; secrets"
    - "The prompt's required report format is a `## Release notes` section for the person merging (what's new, breaking changes with upgrade steps, what to try first), then a `## Findings` section whose items read `file:line: problem (task ids)` tagged `blocker`, `major` or `minor`, ending with exactly one line, `VERDICT: PROMOTE` or `VERDICT: HOLD`. HOLD is for at least one blocker or major finding"
    - "agents.ROLE_FILES maps `release` to `releaser`, config.ROLES includes `release`, and flows.RESERVED includes `release` and `releaser`. `models.release` and `max_steps.release` are accepted, and role_model(root, 'release', cfg) follows --model, then models.release, then the prompt's frontmatter. `factory prompt release` and `factory prompt releaser` print .factory/agents/releaser.md when it exists, else the shipped prompt"
    - "agents.parse_release_verdict(text) returns the last `PROMOTE` or `HOLD` given on a `VERDICT:` line, or None when there is none. agents.parse_release_notes(text) returns the text of the `## Release notes` section without its heading, or an empty string when the report has none"
    - "LangChainRoles.step(Step('release', 'release'), ctx, message=...) gives the agent the read tools on ctx.worktree and git_diff against ctx.base_sha, and no write, run or network tool. Its system prompt is the releaser prompt plus the repository guidance, with no `# Task` contract block and no `# Project rules` section, so a Ctx for a release step needs no task. The default message is `Review the promotion. Start with git_diff(stat=True).`"
    - "A release report with no VERDICT line is handled as the lander's is: after the step limit, one more call without tools; otherwise one more ask, `Reply with your report in the format your instructions give, ending with exactly one line: VERDICT: PROMOTE or VERDICT: HOLD.` Output.verdict is set from parse_release_verdict"
  verification:
    - "uv run pytest -q tests/test_releaser.py::test_releaser_prompt_matches_the_release_verdict_parser tests/test_releaser.py::test_the_release_role_can_be_configured_overridden_and_printed tests/test_releaser.py::test_a_release_step_reads_the_diff_without_a_task_contract tests/test_releaser.py::test_a_missing_release_verdict_is_asked_for_once"
    - "uv run pytest -q tests/test_releaser.py tests/test_lander.py tests/test_config.py tests/test_flows.py tests/test_agent_loop.py"
  risk: medium

- id: release-review-t02
  goal: "factory/releaser.py reviews one promotion. It writes the releaser's brief, runs the release role in a throwaway worktree at origin/TRUNK's head with the diff from its merge base with origin/RELEASE, and keeps the review in a new `release_reviews` board table with its head, outcome, notes, report, model and cost"
  spec_refs:
    - "docs/plans/release-review.md#a-release-review"
    - "factory/lander.py"
    - "factory/land.py"
    - "factory/promote.py"
    - "factory/db.py"
    - "tests/test_lander.py"
    - "tests/test_promote.py"
  depends_on: [release-review-t01]
  non_goals:
    - "Calling the review from factory promote, or changing the promotion PR (release-review-t03)"
    - "Commit statuses (release-review-t04)"
    - "Transcripts of release runs, factory stats, factory show or the web page"
  acceptance:
    - "factory/db.py creates a `release_reviews` table on every board, new or existing, with columns id, trunk, release, head, base, pr_url, model, prompt_version, outcome, notes, report, steps, tokens_in, tokens_out, cost_usd, started_at and ended_at. The board can return the newest review for a trunk and release, and the newest review of one head"
    - "The tasks and other commits to promote come from the selection `factory promote` already makes, moved out of promote.run into a function both use. The PR that promote writes doesn't change, and tests/test_promote.py passes without edits"
    - "releaser.message(...) builds the brief from the trunk, the release branch, the head and merge-base shas, the release-has-commits warning when there is one, every task being promoted (its id, plan, goal, risk, non-goals and PR URL, and whether factory land landed it or a human merged it, edited or not), the other commits by subject, and the findings of the newest earlier review of a different head. Each part has its own `## ` heading, and an empty part reads `(none)`"
    - "releaser.review(...) checks out a throwaway worktree at the head, runs the release step with base_sha set to the merge base, and removes the worktree afterwards, also when the run fails. It records one release_reviews row: outcome `promote`, `hold` or `no_verdict`; notes from parse_release_notes; the whole report; and the model, prompt version, steps, tokens and cost. It returns the decision, the notes and the report"
    - "An exception during the run records outcome `error` with the exception's message and is raised again. An interruption (KeyboardInterrupt or Stopped) records outcome `stopped` and is raised again"
  verification:
    - "uv run pytest -q tests/test_releaser.py::test_the_release_brief_lists_the_tasks_commits_and_earlier_findings tests/test_releaser.py::test_a_release_review_is_recorded_on_its_head tests/test_releaser.py::test_a_failed_release_review_is_recorded_and_leaves_no_worktree"
    - "uv run pytest -q tests/test_releaser.py tests/test_promote.py tests/test_db.py tests/test_lander.py"
  risk: medium

- id: release-review-t03
  goal: "`factory promote` run by hand reviews origin/TRUNK's head with the releaser, unless a review of that head is already recorded, and the promotion PR opens with the release notes and the review's findings and verdict. The promote that factory land runs after a landing never starts a review and marks an older review as out of date"
  spec_refs:
    - "docs/plans/release-review.md#the-promotion-pr"
    - "factory/promote.py"
    - "factory/cli.py"
    - "factory/prbody.py"
    - "tests/test_promote.py"
    - "tests/test_dev_lifecycle.py"
  depends_on: [release-review-t02]
  non_goals:
    - "Commit statuses (release-review-t04)"
    - "Changing factory land, apart from it calling promote without a review"
    - "Merging the promotion PR, starting the live smoke, or changing the PR's title"
    - "Showing release reviews in factory status, factory top, factory stats or the web page"
  acceptance:
    - "With something to promote, `factory promote` runs one release review of origin/TRUNK's head before writing the PR, unless the board already records a review of that head with outcome `promote` or `hold`. Then it reuses that review and runs no agent. `--no-review` writes the PR without a review, and `--model SPEC` sets the releaser's model. `--dry-run` runs no agent and prints the body it would write, using whatever review is recorded for the head. With nothing to promote it runs no review, as before"
    - "The body has these sections in order: the release-has-commits warning when there is one; `## Release notes` with the review's notes; `## Release review` with `**PROMOTE**` or `**HOLD**`, the head's 12-character sha, the model, the cost, and the report's Findings section, capped like other PR blocks with the pointer `factory promote --show`; then the plan sections, `## Other commits` and `## Merge with history`, unchanged"
    - "When the newest review is of an older head, the body has no Release notes section, and its Release review section reads `Not reviewed at NEW: the last review was of OLD. Run factory promote to review this head.`, with 12-character shas. With no review at all it reads `Not reviewed yet: run factory promote.`"
    - "A review that ends with outcome `no_verdict` or `error` still writes the PR, with `Release review failed at HEAD: REASON` in its Release review section. promote prints `release review failed: REASON` to stderr and exits 1"
    - "factory land's promote after a pass that merged never runs the release role, and the body it writes shows the not-reviewed line for the new head. `factory promote --show` prints the newest release review in full: head, outcome, model and cost, then the report. With none it prints `no release review yet`"
    - "The existing tests in tests/test_promote.py and tests/test_dev_lifecycle.py that run `factory promote` gain `--no-review`, and change nowhere else"
  verification:
    - "uv run pytest -q tests/test_promote.py::test_promote_by_hand_reviews_the_head_once_and_opens_the_pr_with_it tests/test_promote.py::test_an_older_review_is_marked_out_of_date tests/test_promote.py::test_a_failed_release_review_still_writes_the_pr_and_exits_1 tests/test_promote.py::test_land_promotes_without_a_release_review"
    - "uv run pytest -q tests/test_promote.py tests/test_releaser.py tests/test_land.py tests/test_dev_lifecycle.py"
  risk: medium

- id: release-review-t04
  goal: "factory promote sets a commit status named `release review` on the trunk head: success on PROMOTE, failure on HOLD, error when the review failed, and pending when the PR was written without a review of that head. So main's branch protection can require it. factory land ignores that status when it judges whether the trunk is green. A new end-to-end test goes from a HOLD, through a fix that lands, to a PROMOTE"
  spec_refs:
    - "docs/plans/release-review.md#the-release-review-check"
    - "factory/promote.py"
    - "factory/land.py"
    - "tests/conftest.py"
    - "tests/fake_model.py"
    - "tests/test_dev_lifecycle.py"
    - "tests/test_land.py"
  depends_on: [release-review-t03]
  non_goals:
    - "Setting branch protection, or merging into the release branch"
    - "Statuses on factory PRs, or any change to how factory land judges a PR's own checks"
    - "Starting the live smoke"
  acceptance:
    - "promote posts the status through `gh api -X POST repos/{owner}/{repo}/statuses/SHA` with context `release review`, target_url the promotion PR's URL, and these states and descriptions: PROMOTE `success`, `PROMOTE: no blocking findings`; HOLD `failure`, `HOLD: N blocking findings, see the promotion PR`, with N the number of blocker and major findings; no verdict or error `error`, `release review failed: run factory promote again`. A PR written without a review of its head (`--no-review`, or factory land's promote) gets `pending`, `not reviewed: run factory promote`. A reused review posts its status again. `--dry-run` posts nothing"
    - "A status that can't be posted is printed as `couldn't set the release review status: REASON`. factory promote then exits 1, and factory land logs it and goes on"
    - "land.trunk_state ignores every commit status whose context is `release review`. A trunk head whose check runs have all passed is green even when its release review status is failure or pending"
    - "The fake gh in tests/conftest.py handles `api -X POST repos/{owner}/{repo}/statuses/SHA` by adding the status first in commits[SHA].statuses in its state file, as GitHub lists the newest first, so `/commits/SHA/status` returns it. tests/fake_model.py recognises the releaser by `You are the RELEASER` in its system prompt"
    - "New tests/test_release_review.py::test_a_release_review_holds_then_promotes uses a real git repository whose bare origin has main and dev, a config with `trunk: dev` and a land: block, the fake gh, and scripted models for every role including the lander and the releaser. It goes only through `factory sync`, `factory run PLAN`, `factory land`, `factory promote` and `factory status`. First a task lands, and `factory promote` gets HOLD with one major finding. The PR body shows HOLD and the finding, and dev's head has a failure status. factory land still lands a second task. Its promote leaves the new head with a pending status and the not-reviewed line in the body. Then `factory promote` gets PROMOTE: the new head has a success status and the body has the release notes. A further `factory promote` at the same head runs no releaser. The releaser runs exactly twice in the test"
  verification:
    - "uv run pytest -q tests/test_promote.py::test_promote_sets_the_release_review_status_on_the_head tests/test_land.py::test_a_release_review_status_does_not_make_the_trunk_red tests/test_release_review.py::test_a_release_review_holds_then_promotes"
    - "uv run pytest -q tests/test_promote.py tests/test_land.py tests/test_releaser.py tests/test_dev_lifecycle.py tests/test_release_review.py"
  risk: medium

- id: release-review-t05
  goal: "The docs describe the release review: the releaser role, when factory promote runs it, what it puts in the promotion PR, the `release review` check and why landing ignores it, and how to require the check on main. NEXT.md marks item 26 done"
  spec_refs:
    - "docs/plans/release-review.md"
    - "docs/architecture.md#landing-on-the-trunk"
    - "docs/reference.md"
    - "README.md"
    - ".claude/skills/factory-ops/SKILL.md"
    - "NEXT.md"
    - "tests/test_templates.py"
  depends_on: [release-review-t04]
  non_goals:
    - "Any code change"
    - "AGENTS.md, factory/templates/agents-section.md, or the specification chapters under docs/spec/"
    - "Setting the branch protection itself"
  acceptance:
    - "docs/architecture.md's `Watching and promotion` subsection of `Landing on the trunk` describes the release review. It covers what the releaser reads and writes, that it runs only when `factory promote` is run by hand and once per trunk head, the out-of-date line after a landing, and the `release review` status with its four states. It also says factory land ignores that status, so a HOLD doesn't pause landing. The Roles table has a releaser row, and the Policy says the release review is advice and a check, while a human still merges into the release branch"
    - "docs/reference.md lists `factory promote [--dry-run] [--no-review] [--model SPEC] [--show]` with what each flag does, and `release` among the roles for models and max_steps. It has troubleshooting rows for `release review failed: …`, `Not reviewed at …`, and a promotion PR blocked by a failing `release review` check"
    - "README.md's `Protect the two branches` adds `release review` to main's required contexts. `Promote to the release branch` says `factory promote` runs the releaser, which needs OPENROUTER_API_KEY and spends one review per trunk head, and says to read the Release review section before merging"
    - ".claude/skills/factory-ops/SKILL.md and factory/templates/skills/factory-ops/SKILL.md, which stay identical, have a request row for a HOLD release review: `factory promote --show`, then fix on the trunk and run `factory promote` again"
    - "NEXT.md's item 26 is marked done with a link to the architecture section"
  verification:
    - "uv run pytest -q tests/test_templates.py::test_the_docs_describe_the_release_review"
    - "uv run pytest -q tests/test_templates.py"
  risk: low
```

Planned test additions:
- **`release-review-t01`:** a new `tests/test_releaser.py` with `test_releaser_prompt_matches_the_release_verdict_parser`, `test_the_release_role_can_be_configured_overridden_and_printed`, `test_a_release_step_reads_the_diff_without_a_task_contract` and `test_a_missing_release_verdict_is_asked_for_once`.
- **`release-review-t02`:** `test_the_release_brief_lists_the_tasks_commits_and_earlier_findings`, `test_a_release_review_is_recorded_on_its_head` and `test_a_failed_release_review_is_recorded_and_leaves_no_worktree` in `tests/test_releaser.py`.
- **`release-review-t03`:** `test_promote_by_hand_reviews_the_head_once_and_opens_the_pr_with_it`, `test_an_older_review_is_marked_out_of_date`, `test_a_failed_release_review_still_writes_the_pr_and_exits_1` and `test_land_promotes_without_a_release_review` in `tests/test_promote.py`.
- **`release-review-t04`:**
  - `tests/test_promote.py::test_promote_sets_the_release_review_status_on_the_head`;
  - `tests/test_land.py::test_a_release_review_status_does_not_make_the_trunk_red`;
  - the new end-to-end `tests/test_release_review.py::test_a_release_review_holds_then_promotes`.
- **`release-review-t05`:** `tests/test_templates.py::test_the_docs_describe_the_release_review`.

Every task runs under the repository's `strict` flow. Each one's first verification command names only new tests, which fail before the change, and no task adds more than four. land-t07 failed for days with seven tests in three files, so this limit matters. Every task also adds its own session log entry under `docs/sessions/`.

Prerequisite for `release-review-t04`: the `gh` login that runs `factory promote` needs permission to create commit statuses on the repository. The maintainer's own login has it. A separate factory identity given through `GH_TOKEN` needs `statuses: write`.

By hand after `release-review-t01` merges: pin the releaser's model and step limit in this repository's `.factory/config.yaml` (`models.release`, `max_steps.release`), as every other role is pinned. The lander never lands `.factory/` changes, so this is a short PR you merge yourself.

### Risks

1. **A review of a large release is expensive or runs out of steps.** A release can carry many tasks and thousands of changed lines. **Action:**
   - One review per trunk head, started only by hand, and reused.
   - The step limit is 60 by default and configurable.
   - Cost is shown in the PR.
   - A review that runs out of calls is asked for its verdict without tools.
2. **A HOLD pauses all landing.** `factory land` counts every status on `dev`'s head, so a failing `release review` status would turn `dev` red and stop the very fixes it asks for. **Action:** t04 makes `trunk_state` ignore that context, and the end-to-end test lands a task while the release is held.
3. **A required check that nobody runs blocks every release.** If `main` requires `release review`, a new `dev` head has no passing status until someone runs `factory promote`. **Action:** factory land's promote sets it to pending with `not reviewed: run factory promote`, and the PR body says the same. The README explains it next to the protection command.
4. **The releaser's judgment is wrong.** A false HOLD wastes a release, and a false PROMOTE gives false comfort. **Action:**
   - Findings must be `file:line` with a severity, and HOLD needs a blocker or major finding.
   - The full report is one command away (`factory promote --show`).
   - The check advises your merge rather than replacing it, and an admin can still merge over it.
5. **A review of an old head is trusted for a new one.** `dev` moves after each landing. **Action:**
   - The status is tied to the exact commit it reviewed.
   - The body marks an older review as out of date and leaves out its release notes.
   - A new head gets a pending status.
6. **Changes to shared files collide.** t02 to t04 all change `factory/promote.py`, and other plans also change `factory/agents.py`, `factory/db.py` and `factory/cli.py`. **Action:** the five tasks are serialized, and conflicts with other plans go through the factory's usual conflict resolution.

---

## Background and Evidence

- `factory promote` (`factory/promote.py:97-153`) has no model call. It lists `origin/RELEASE..origin/TRUNK`, matches merge commits to board tasks, and writes the body in `_body` (`factory/promote.py:62-95`): the warning, one section per plan, other commits, and the merge-commit instruction.
- `factory land` calls `promote.run(root, cfg, db)` after every pass that merged (`factory/cli.py:676-684`). With `--watch`, that is after every landing.
- The lander (`factory/lander.py`) is the template for a read-only judge. It gets read tools and `git_diff` against a merge base (`factory/agents.py:797-799`), a brief built from evidence the caller supplies, a verdict parser with a reask (`factory/agents.py:98-101`, `674-699`), and one recorded run per head.
- Each lander review is of one task, and each task was reviewed earlier by the build reviewer. Nothing reads the release as a whole. Per-task review also lets things through. In the land plan, the build reviewer found four statements in land-t09's docs (PR #127) that contradicted code from earlier tasks. Its verdict still came out as `APPROVE (unproven)`, and they were fixed by hand before the merge. A release review reads the docs and the code they describe in one diff.
- Every agent step's system prompt includes `contract_block(ctx.task)` (`factory/agents.py:576-582`), and every `runs` row needs a `task_id` (`factory/db.py:39-41`). A promotion is not a task, so the releaser needs a step without a contract and its own board table.
- `land.trunk_state` (`factory/land.py:349-393`) counts every commit status on the trunk head: failure or error makes it red, and anything other than success makes it running. Without an exception, a `release review` status would stop landing.

## Design

### The releaser

```text
factory promote (by hand)
  │
  ├─ fetch TRUNK and RELEASE · select tasks and other commits (as today)
  ├─ a review of origin/TRUNK's head on the board? ── yes ─► reuse it
  │      no ─► worktree at head · base = merge-base(RELEASE, TRUNK)
  │            release step (read tools + git_diff, no contract) ─► report
  │            record release_reviews row ─► remove worktree
  ├─ write or update the promotion PR (notes, review, task list)
  └─ POST statuses/HEAD  context "release review"   (t04)
```

The prompt (`factory/prompts/releaser.md`, model `openrouter:z-ai/glm-5.3`, 60 steps) asks for this report:

```markdown
## Release notes
- `factory land` merges ready PRs into dev while dev is green (land-t04, land-t07).
- Breaking: `trunk:` and `land:` are needed before `factory promote` runs.
- Try first: `factory land --dry-run`.

## Findings
- docs/reference.md:238: says plan-only passes don't promote; factory/cli.py:676 promotes after any merge (land-t04, land-t09) [major]
- tests/scratch_driver.py:1: a scratch script shipped in tests/ (none) [minor]

VERDICT: HOLD
```

### A release review

The brief (`releaser.message`) holds:
- the trunk, the release branch, the head and the merge base;
- the release-has-commits warning;
- every task: its id, plan, goal, risk, non-goals and PR URL, and whether it was landed or merged and edited;
- the other commits;
- the newest earlier review's findings, so the releaser can check whether they were fixed.

The contracts stay out of the system prompt, since there are many of them. Acceptance criteria were already judged per task.

The board table:

| Column | Holds |
|---|---|
| `trunk`, `release` | The branch names |
| `head`, `base` | The reviewed trunk sha and the merge base it was diffed against |
| `pr_url` | The promotion PR, when one exists |
| `model`, `prompt_version` | As for every agent run |
| `outcome` | `promote`, `hold`, `no_verdict`, `error` or `stopped` |
| `notes`, `report` | The Release notes section, and the whole report |
| `steps`, `tokens_in`, `tokens_out`, `cost_usd`, `started_at`, `ended_at` | As for every agent run |

### The promotion PR

```markdown
## Release notes
…the releaser's notes…

## Release review
**HOLD** at 1a2b3c4d5e6f · openrouter:z-ai/glm-5.3 · $0.41
- docs/reference.md:238: … [major]
(cut: `factory promote --show` prints the whole report)

## land
- `land-t04` — … — PR #119 — risk medium — landed by factory land
…
## Other commits
…
## Merge with history
Merge this PR with a merge commit, …
```

After factory land promotes a new head, both review sections are replaced by:

```markdown
## Release review
Not reviewed at 9f8e7d6c5b4a: the last review was of 1a2b3c4d5e6f. Run factory promote to review this head.
```

### The release review check

| Event | State | Description |
|---|---|---|
| Review says PROMOTE | `success` | `PROMOTE: no blocking findings` |
| Review says HOLD | `failure` | `HOLD: N blocking findings, see the promotion PR` |
| No verdict, or an error | `error` | `release review failed: run factory promote again` |
| PR written without a review of this head | `pending` | `not reviewed: run factory promote` |

The status goes on the trunk head, which is the promotion PR's head, so the PR shows it and branch protection on `main` can require it. `trunk_state` skips this context, and every other status and check run on `dev` still counts.

## Files Changed

| File | Change |
|---|---|
| `factory/prompts/releaser.md` | New: the releaser's prompt (t01) |
| `factory/agents.py` | `release` role, its tools, no contract block, verdict and notes parsing, reask (t01) |
| `factory/config.py`, `factory/flows.py` | `release` in the roles and the reserved names (t01) |
| `factory/releaser.py` | New: the brief and one recorded review (t02) |
| `factory/db.py` | The `release_reviews` table (t02) |
| `factory/promote.py` | Shared selection (t02); review, body sections, `--show` (t03); statuses (t04) |
| `factory/cli.py` | `factory promote --no-review --model --show` (t03) |
| `factory/land.py` | `trunk_state` skips the `release review` status (t04) |
| `tests/test_releaser.py` | New (t01, t02) |
| `tests/test_promote.py` | New tests (t03, t04); `--no-review` in existing calls (t03) |
| `tests/test_dev_lifecycle.py` | `--no-review` in its `factory promote` call (t03) |
| `tests/test_land.py` | One test (t04) |
| `tests/conftest.py`, `tests/fake_model.py` | Status POSTs in the fake gh; the releaser in the scripted model (t04) |
| `tests/test_release_review.py` | New end-to-end test (t04) |
| `docs/architecture.md`, `docs/reference.md`, `README.md`, both factory-ops skills, `NEXT.md` | Docs (t05) |
| `tests/test_templates.py` | Docs test (t05) |

## Test Plan

### Unit tests

- `tests/test_releaser.py` (t01, t02):
  - the prompt's verdict line matches the parser;
  - the role is configurable and printable;
  - a release step gets read and diff tools and no contract;
  - a missing verdict is asked for once;
  - the brief's sections;
  - a review recorded on its head;
  - a failed review recorded, with no worktree left.
- `tests/test_promote.py`:
  - t03: one review per head, opening the PR; the out-of-date line; a failed review still writes the PR and exits 1; land's promote runs no review;
  - t04: the status for each outcome.
- `tests/test_land.py` (t04): a failing or pending `release review` status leaves the trunk green.

### End-to-end tests

- `tests/test_release_review.py::test_a_release_review_holds_then_promotes` (t04). Through the real entry points with the scripted models and the fake `gh`, it covers a HOLD, a landing while held, the pending status after land's promote, a PROMOTE, and reuse at the same head.

## Verification

- Every task's verification commands, and `uv run pytest -q`.
- By hand after t04 merges:
  1. Run `factory promote` on this repository and read the Release notes and Release review sections of the promotion PR.
  2. Check that the PR shows a `release review` status.
  3. Run `factory land --dry-run` and check that `dev` still reads green.

## Cross-Workstream Coordination

- **Depends on:** [land](land.md) (done): `factory promote`, the lander pattern, `trunk_state` and the promotion PR.
- **Required by:** none.
- **Related:**
  - [security-review](security-review.md): a security reviewer of one task. The releaser could later look for security problems across a release, but this plan doesn't.
  - [factory-spec](factory-spec.md): owns `docs/spec/`, which this plan doesn't update.
  - [tag-gate](tag-gate.md): a live build of a shipped project through land and promote, run after the promotion merges, that gates the release tag. The releaser reviews the promotion PR before it merges. They don't touch the same files.
- **Overlaps, with no ordering:** `devbox-t01`, `devbox-t02`, `steer-t01` and `security-review-t06` change `factory/cli.py`; `steer-t01` and `devbox-t02` change `factory/db.py`; flow-tuning and security-review tasks change `factory/agents.py`. The factory's conflict resolution handles these.

## Notes / Out of Scope

- **Merging into `main` automatically.** The release approval stays a human merge.
- **Acting on findings.** No rework, revert or follow-up contracts come from a HOLD. You fix or plan the work.
- **Release notes outside the PR.** No CHANGELOG file, tags or GitHub releases.
- **Reviewing again at the same head.** A recorded PROMOTE or HOLD is reused. To review again, change `dev`, or delete the row by hand.
- **Transcripts and stats.** Release runs record cost and outcome but no transcript, as for the lander. `factory stats`, `factory show` and the web page don't show them.
- **Including the live smoke's result in the review.** The smoke is still started by hand after promoting, so its result can't be in the review.
- **A CI check that the shipped wheel contains `releaser.md`.** The package job checks the lander's prompt; adding the releaser to it changes `.github/`, which is left to a hand PR.
