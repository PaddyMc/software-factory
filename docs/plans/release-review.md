# Plan: Release Review

**Status:** Planned (2026-12-01). Workstream scoped; awaiting kickoff.

## Plan at a Glance

**Problem:** `factory land` opens the `dev` → `main` promotion PR as soon as the first task lands, so `main` is always one click away from half a workstream. Each task is also reviewed on its own, and nothing reviews what goes into `main` as a whole. You merge from a list of tasks and judge alone whether they fit together.

**Goal:** When this workstream is complete, `factory land` opens the promotion PR only once a whole plan has landed on `dev`. At that point a read-only agent, the *releaser*, reads the whole change from `main` to `dev`. Its release notes and findings open the PR, and a `release review` check turns green when it finds nothing blocking and red when it does. You still merge the PR yourself.

**In scope:** promoting when a plan has landed; the releaser and its prompt; one review per `dev` commit; the notes and findings in the PR; the check; docs.

**Out of scope:** merging into `main` automatically; fixing what the releaser finds; release notes in a file or a GitHub release; showing reviews on the board pages.

**Approach:**
1. Make `factory land` promote when a plan has fully landed, not after every landing.
2. Add the releaser: a prompt, a model setting, and a verdict of PROMOTE or HOLD.
3. Run one review of a `dev` commit and keep it on the board.
4. Review at each promotion and put the result at the top of the PR.
5. Post it as a check that doesn't pause landing, then document it.

**First tasks:** `release-review-t01` changes when land promotes, and `release-review-t02` adds the releaser role. They share no files and can run in parallel.

> **Reading guide:** Start here for the purpose and scope. Read **Execution Plan** for sequencing and review boundaries, **Task Contracts** for factory-executable work, and **Design** plus the remaining sections for implementation detail.

---

## Execution Plan

### Locked Decisions

| Decision | Choice |
|---|---|
| When the promotion PR opens | **When a whole plan has landed.** After a pass, `factory land` promotes if some plan it covers has every task merged or abandoned, at least one merged, and a merged task not yet on `main`. Tasks other plans have already landed on `dev` go along too, since the PR's head is `dev` itself. An open promotion PR still gets its task list updated after any landing. `factory promote` run by hand works at any time |
| What the agent produces | **Release notes plus a review of the whole change.** One read of the `main`..`dev` diff gives both. The notes are for the person merging: what's new, breaking changes and upgrade steps, and what to try first. The findings cover problems between tasks, not each task again |
| When it runs | **At each promotion.** It runs when `factory land` promotes because a plan has landed, and when you run `factory promote`. A review covers one `dev` commit and is reused for that commit. When land only updates an open PR's list after another landing, no review runs: the last one is marked out of date and the check goes to pending |
| What its verdict does | **It posts a check.** The report opens the promotion PR, and the factory sets a commit status named `release review` on the reviewed head: success on PROMOTE, failure on HOLD. `main`'s branch protection can require it. You still merge the PR, and that merge remains the release approval |
| After a HOLD | **You act on the findings.** They are listed as `file:line` items with the tasks involved. You fix them by hand or plan tasks for them. The fixes land on `dev`, and the next promotion reviews the new head. Nothing is rebuilt or reverted automatically |
| Trust model | **Read-only, like the lander.** The releaser reads a throwaway worktree at `dev`'s head and diffs it against the merge base with `main`. It cannot write, run commands, reach the network or call GitHub. The factory's own code posts the status and edits the PR |
| Landing while held | **A HOLD never pauses landing.** `factory land` ignores the `release review` status when it decides whether `dev` is green, since the fixes a HOLD asks for have to land on `dev` |

### Milestones

| # | Outcome | Exit criteria | Parallelizable with |
|---|---|---|---|
| **M1** | `factory land` promotes when a plan has fully landed, not after every landing | The t01 tests in `tests/test_promote.py` pass | M2 |
| **M2** | The releaser role exists and gives a PROMOTE or HOLD verdict | The t02 tests in `tests/test_releaser.py` pass | M1 |
| **M3** | One review of a `dev` commit runs and is kept on the board | The t03 tests in `tests/test_releaser.py` pass | — |
| **M4** | Each promotion is reviewed, and the review opens the promotion PR | The t04 tests in `tests/test_promote.py` pass | — |
| **M5** | The review is a `release review` check that doesn't pause landing, shown end to end | `tests/test_release_review.py::test_a_release_review_holds_then_promotes` and the t05 tests in `tests/test_promote.py` and `tests/test_land.py` pass | — |
| **M6** | Docs | `tests/test_templates.py::test_the_docs_describe_the_release_review` passes | — |

**Sequence:** `(M1 ∥ M2) → M3 → M4 → M5 → M6`.
- t01 and t02 share no files.
- t03 needs the role from t02, and it moves promote's selection, which t01 changes.
- t03 to t05 all change `factory/promote.py`.
- t06 documents what the earlier tasks built.

### Task Contracts

| Milestone | Task IDs | Coverage |
|---|---|---|
| **M1** | `release-review-t01` | When land promotes, in `factory/cli.py` and `factory/promote.py`; tests in `tests/test_promote.py`; existing promotion expectations in `tests/test_promote.py` and `tests/test_dev_lifecycle.py` |
| **M2** | `release-review-t02` | New `factory/prompts/releaser.md`; the `release` role in `factory/agents.py`, `factory/config.py` and `factory/flows.py`; new `tests/test_releaser.py` |
| **M3** | `release-review-t03` | New `factory/releaser.py`; the `release_reviews` table in `factory/db.py`; the selection shared with `factory/promote.py`; tests in `tests/test_releaser.py` |
| **M4** | `release-review-t04` | Reviews at each promotion in `factory/promote.py` and `factory/cli.py`; tests in `tests/test_promote.py`; `--no-review` in existing calls of `tests/test_promote.py` and `tests/test_dev_lifecycle.py` |
| **M5** | `release-review-t05` | Commit statuses in `factory/promote.py`; `trunk_state` in `factory/land.py`; the fake `gh` in `tests/conftest.py` and the releaser in `tests/fake_model.py`; new end-to-end `tests/test_release_review.py` |
| **M6** | `release-review-t06` | `docs/architecture.md`, `docs/reference.md`, `README.md`, both copies of the factory-ops skill, `NEXT.md`; a test in `tests/test_templates.py` |

```yaml
- id: release-review-t01
  goal: "factory land promotes when a plan has fully landed, instead of after every pass that merged: it opens or updates the promotion PR once every task of a plan it covers is merged or abandoned, at least one is merged, and a merged task isn't on the release branch yet. An open promotion PR still has its task list updated after each pass that merged"
  spec_refs:
    - "docs/plans/release-review.md#when-land-promotes"
    - "factory/cli.py"
    - "factory/promote.py"
    - "factory/land.py"
    - "tests/test_promote.py"
    - "tests/test_dev_lifecycle.py"
  depends_on: []
  non_goals:
    - "The release review (release-review-t02 to t05)"
    - "Changing which PRs factory land merges, or how it merges them"
    - "Changing `factory promote` run by hand, apart from leaving an unchanged PR alone"
  acceptance:
    - "At the end of every pass, including one that merged nothing (for instance after a human merged a plan's last task), factory land runs promote when a plan has fully landed. A plan has fully landed when it is among the pass's selected plans (`--plan`, or every plan), every one of its tasks is `merged` or `abandoned` on the board, at least one is `merged`, and at least one merged task's PR merge commit is not on origin/RELEASE"
    - "factory land also runs promote after a pass that merged a PR when an open promotion PR exists, one with head the trunk and base land.release, so its task list stays current. In every other case a landing no longer promotes"
    - "When a plan has fully landed, factory land logs `PLAN has landed: promoting TRUNK to RELEASE` once per plan and trunk head, then the promotion PR's URL as before. A promote failure is still logged without stopping the pass or --watch"
    - "promote leaves an open promotion PR alone when its title and body would not change, so a --watch that promotes on every pass edits the PR only when something changed"
    - "Existing tests that expected a promotion after a landing that leaves its plan unfinished change only to get it in one of three ways: from a plan that has fully landed, from an already open promotion PR, or from `factory promote` run by hand. tests/test_dev_lifecycle.py's plan never fully lands, because demo-t04 has risk: high and stays open, so its promotion PR comes from a `factory promote` run by hand after the last landing"
  verification:
    - "uv run pytest -q tests/test_promote.py::test_land_promotes_once_a_plan_has_fully_landed tests/test_promote.py::test_land_opens_no_promotion_pr_mid_plan tests/test_promote.py::test_land_updates_an_open_promotion_pr_after_any_landing"
    - "uv run pytest -q tests/test_promote.py tests/test_land.py tests/test_land_rework.py tests/test_dev_lifecycle.py"
  risk: medium

- id: release-review-t02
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
    - "Running the role from factory promote or factory land, or recording its runs (release-review-t03 and t04)"
    - "Commit statuses (release-review-t05) and docs other than the prompt itself (release-review-t06)"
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

- id: release-review-t03
  goal: "factory/releaser.py reviews one promotion. It writes the releaser's brief, runs the release role in a throwaway worktree at origin/TRUNK's head with the diff from its merge base with origin/RELEASE, and keeps the review in a new `release_reviews` board table with its head, outcome, notes, report, model and cost"
  spec_refs:
    - "docs/plans/release-review.md#a-release-review"
    - "factory/lander.py"
    - "factory/land.py"
    - "factory/promote.py"
    - "factory/db.py"
    - "tests/test_lander.py"
    - "tests/test_promote.py"
  depends_on: [release-review-t01, release-review-t02]
  non_goals:
    - "Calling the review from factory promote or factory land, or changing the promotion PR (release-review-t04)"
    - "Commit statuses (release-review-t05)"
    - "Transcripts of release runs, factory stats, factory show or the web page"
  acceptance:
    - "factory/db.py creates a `release_reviews` table on every board, new or existing, with columns id, trunk, release, head, base, pr_url, model, prompt_version, outcome, notes, report, steps, tokens_in, tokens_out, cost_usd, started_at and ended_at. The board can return the newest review for a trunk and release, and the newest review of one head"
    - "The tasks and other commits to promote come from the selection `factory promote` already makes, moved out of promote.run into a function both use. The PR that promote writes doesn't change, and tests/test_promote.py passes without edits"
    - "releaser.message(...) builds the brief from the trunk, the release branch, the head and merge-base shas, the release-has-commits warning when there is one, every task being promoted (its id, plan, goal, risk, non-goals and PR URL, whether factory land landed it or a human merged it, edited or not, and whether its plan has fully landed), the other commits by subject, and the findings of the newest earlier review of a different head. Each part has its own `## ` heading, and an empty part reads `(none)`"
    - "releaser.review(...) checks out a throwaway worktree at the head, runs the release step with base_sha set to the merge base, and removes the worktree afterwards, also when the run fails. It records one release_reviews row: outcome `promote`, `hold` or `no_verdict`; notes from parse_release_notes; the whole report; and the model, prompt version, steps, tokens and cost. It returns the decision, the notes and the report"
    - "An exception during the run records outcome `error` with the exception's message and is raised again. An interruption (KeyboardInterrupt or Stopped) records outcome `stopped` and is raised again"
  verification:
    - "uv run pytest -q tests/test_releaser.py::test_the_release_brief_lists_the_tasks_commits_and_earlier_findings tests/test_releaser.py::test_a_release_review_is_recorded_on_its_head tests/test_releaser.py::test_a_failed_release_review_is_recorded_and_leaves_no_worktree"
    - "uv run pytest -q tests/test_releaser.py tests/test_promote.py tests/test_db.py tests/test_lander.py"
  risk: medium

- id: release-review-t04
  goal: "Every promotion is reviewed: `factory promote` run by hand, and factory land's promote when a plan has fully landed, review origin/TRUNK's head with the releaser unless a review of that head is already recorded. The promotion PR opens with the release notes and the review's findings and verdict. When land only updates an open promotion PR's list, no review runs and an older review is marked out of date"
  spec_refs:
    - "docs/plans/release-review.md#the-promotion-pr"
    - "factory/promote.py"
    - "factory/cli.py"
    - "factory/prbody.py"
    - "tests/test_promote.py"
    - "tests/test_dev_lifecycle.py"
  depends_on: [release-review-t03]
  non_goals:
    - "Commit statuses (release-review-t05)"
    - "Changing when factory land promotes (release-review-t01) or which PRs it merges"
    - "Merging the promotion PR, starting the live smoke, or changing the PR's title"
    - "Showing release reviews in factory status, factory top, factory stats or the web page"
  acceptance:
    - "With something to promote, `factory promote` runs one release review of origin/TRUNK's head before writing the PR, unless the board already records a review of that head with outcome `promote` or `hold`. Then it reuses that review and runs no agent. `--no-review` writes the PR without a review, and `--model SPEC` sets the releaser's model. `--dry-run` runs no agent and prints the body it would write, using whatever review is recorded for the head. With nothing to promote it runs no review, as before"
    - "When factory land promotes because a plan has fully landed, it reviews the head the same way, with the configured release model, and logs `release review: PROMOTE|HOLD at SHA` with a 12-character sha. When land promotes only to update an open promotion PR's list, it runs no review. A failed review is logged and doesn't stop the pass or --watch"
    - "The body has these sections in order: the release-has-commits warning when there is one; `## Release notes` with the review's notes; `## Release review` with `**PROMOTE**` or `**HOLD**`, the head's 12-character sha, the model, the cost, and the report's Findings section, capped like other PR blocks with the pointer `factory promote --show`; then the plan sections, `## Other commits` and `## Merge with history`, unchanged"
    - "When the newest review is of an older head, the body has no Release notes section, and its Release review section reads `Not reviewed at NEW: the last review was of OLD. Run factory promote to review this head.`, with 12-character shas. With no review at all it reads `Not reviewed yet: run factory promote.`"
    - "A review by hand that ends with outcome `no_verdict` or `error` still writes the PR, with `Release review failed at HEAD: REASON` in its Release review section. promote prints `release review failed: REASON` to stderr and exits 1. `factory promote --show` prints the newest release review in full: head, outcome, model and cost, then the report. With none it prints `no release review yet`"
    - "The existing tests in tests/test_promote.py and tests/test_dev_lifecycle.py that run `factory promote`, or a factory land that promotes, gain `--no-review` or a scripted releaser, and change nowhere else"
  verification:
    - "uv run pytest -q tests/test_promote.py::test_promote_by_hand_reviews_the_head_once_and_opens_the_pr_with_it tests/test_promote.py::test_land_reviews_when_a_plan_has_landed_and_not_on_updates tests/test_promote.py::test_an_older_review_is_marked_out_of_date tests/test_promote.py::test_a_failed_release_review_still_writes_the_pr_and_exits_1"
    - "uv run pytest -q tests/test_promote.py tests/test_releaser.py tests/test_land.py tests/test_dev_lifecycle.py"
  risk: medium

- id: release-review-t05
  goal: "Promotion sets a commit status named `release review` on the trunk head: success on PROMOTE, failure on HOLD, error when the review failed, and pending when the PR was written without a review of that head. So main's branch protection can require it. factory land ignores that status when it judges whether the trunk is green. A new end-to-end test goes from a plan that lands and is held, through a fix plan that lands, to a PROMOTE"
  spec_refs:
    - "docs/plans/release-review.md#the-release-review-check"
    - "factory/promote.py"
    - "factory/land.py"
    - "tests/conftest.py"
    - "tests/fake_model.py"
    - "tests/test_dev_lifecycle.py"
    - "tests/test_land.py"
  depends_on: [release-review-t04]
  non_goals:
    - "Setting branch protection, or merging into the release branch"
    - "Statuses on factory PRs, or any change to how factory land judges a PR's own checks"
    - "Starting the live smoke"
  acceptance:
    - "promote posts the status through `gh api -X POST repos/{owner}/{repo}/statuses/SHA` with context `release review`, target_url the promotion PR's URL, and these states and descriptions: PROMOTE `success`, `PROMOTE: no blocking findings`; HOLD `failure`, `HOLD: N blocking findings, see the promotion PR`, with N the number of blocker and major findings; no verdict or error `error`, `release review failed: run factory promote again`. A PR written without a review of its head (`--no-review`, or land updating an open PR's list) gets `pending`, `not reviewed: run factory promote`. A reused review posts its status again. `--dry-run` posts nothing"
    - "A status that can't be posted is printed as `couldn't set the release review status: REASON`. factory promote then exits 1, and factory land logs it and goes on"
    - "land.trunk_state ignores every commit status whose context is `release review`. A trunk head whose check runs have all passed is green even when its release review status is failure or pending"
    - "The fake gh in tests/conftest.py handles `api -X POST repos/{owner}/{repo}/statuses/SHA` by adding the status first in commits[SHA].statuses in its state file, as GitHub lists the newest first, so `/commits/SHA/status` returns it. tests/fake_model.py recognises the releaser by `You are the RELEASER` in its system prompt"
    - "New tests/test_release_review.py::test_a_release_review_holds_then_promotes uses a real git repository whose bare origin has main and dev, a config with `trunk: dev` and a land: block, the fake gh, and scripted models for every role including the lander and the releaser. It goes only through `factory sync`, `factory run PLAN`, `factory land`, `factory promote` and `factory status`. Plan one has two tasks: no promotion PR exists after the first lands, and after the second lands factory land opens one. The releaser says HOLD with one major finding, so the body shows HOLD and the finding and dev's head has a failure status. Plan two has one task, which factory land still lands while the release is held. That completes plan two, so land promotes and reviews the new head: PROMOTE, a success status, and release notes in the body. A `factory promote` at the same head then runs no releaser, and the releaser runs exactly twice in the test"
  verification:
    - "uv run pytest -q tests/test_promote.py::test_promote_sets_the_release_review_status_on_the_head tests/test_land.py::test_a_release_review_status_does_not_make_the_trunk_red tests/test_release_review.py::test_a_release_review_holds_then_promotes"
    - "uv run pytest -q tests/test_promote.py tests/test_land.py tests/test_releaser.py tests/test_dev_lifecycle.py tests/test_release_review.py"
  risk: medium

- id: release-review-t06
  goal: "The docs describe the release review: that factory land promotes when a plan has fully landed, the releaser role, when it runs, what it puts in the promotion PR, the `release review` check and why landing ignores it, and how to require the check on main. NEXT.md marks item 26 done"
  spec_refs:
    - "docs/plans/release-review.md"
    - "docs/architecture.md#landing-on-the-trunk"
    - "docs/reference.md"
    - "README.md"
    - ".claude/skills/factory-ops/SKILL.md"
    - "NEXT.md"
    - "tests/test_templates.py"
  depends_on: [release-review-t05]
  non_goals:
    - "Any code change"
    - "AGENTS.md, factory/templates/agents-section.md, or the specification chapters under docs/spec/"
    - "Setting the branch protection itself"
  acceptance:
    - "docs/architecture.md's `Watching and promotion` subsection of `Landing on the trunk` covers the following. Land promotes when a plan has fully landed (merged or abandoned tasks, a merged task not on the release branch yet) and otherwise only updates an open promotion PR. The release review covers what the releaser reads and writes, that it runs at each such promotion and at `factory promote` once per trunk head, and the out-of-date line. The `release review` status has four states, and factory land ignores it, so a HOLD doesn't pause landing. The Roles table has a releaser row, and the Policy says the release review is advice and a check, while a human still merges into the release branch"
    - "docs/reference.md lists `factory promote [--dry-run] [--no-review] [--model SPEC] [--show]` with what each flag does, `release` among the roles for models and max_steps, and when `factory land` promotes. It has troubleshooting rows for `release review failed: …`, `Not reviewed at …`, a promotion PR blocked by a failing `release review` check, and no promotion PR because a plan hasn't fully landed"
    - "README.md's `Protect the two branches` adds `release review` to main's required contexts. `Promote to the release branch` says factory land opens the promotion PR when a plan has fully landed. It also says the releaser reviews it, which needs OPENROUTER_API_KEY and spends one review per trunk head, and that you read the Release review section before merging"
    - ".claude/skills/factory-ops/SKILL.md and factory/templates/skills/factory-ops/SKILL.md, which stay identical, have request rows for a HOLD release review (`factory promote --show`, then fix on the trunk and promote again) and for a missing promotion PR (a plan hasn't fully landed; `factory promote` opens one by hand)"
    - "NEXT.md's item 26 is marked done with a link to the architecture section"
  verification:
    - "uv run pytest -q tests/test_templates.py::test_the_docs_describe_the_release_review"
    - "uv run pytest -q tests/test_templates.py"
  risk: low
```

Planned test additions:
- **`release-review-t01`:** `test_land_promotes_once_a_plan_has_fully_landed`, `test_land_opens_no_promotion_pr_mid_plan` and `test_land_updates_an_open_promotion_pr_after_any_landing` in `tests/test_promote.py`.
- **`release-review-t02`:** a new `tests/test_releaser.py` with `test_releaser_prompt_matches_the_release_verdict_parser`, `test_the_release_role_can_be_configured_overridden_and_printed`, `test_a_release_step_reads_the_diff_without_a_task_contract` and `test_a_missing_release_verdict_is_asked_for_once`.
- **`release-review-t03`:** `test_the_release_brief_lists_the_tasks_commits_and_earlier_findings`, `test_a_release_review_is_recorded_on_its_head` and `test_a_failed_release_review_is_recorded_and_leaves_no_worktree` in `tests/test_releaser.py`.
- **`release-review-t04`:** `test_promote_by_hand_reviews_the_head_once_and_opens_the_pr_with_it`, `test_land_reviews_when_a_plan_has_landed_and_not_on_updates`, `test_an_older_review_is_marked_out_of_date` and `test_a_failed_release_review_still_writes_the_pr_and_exits_1` in `tests/test_promote.py`.
- **`release-review-t05`:**
  - `tests/test_promote.py::test_promote_sets_the_release_review_status_on_the_head`;
  - `tests/test_land.py::test_a_release_review_status_does_not_make_the_trunk_red`;
  - the new end-to-end `tests/test_release_review.py::test_a_release_review_holds_then_promotes`.
- **`release-review-t06`:** `tests/test_templates.py::test_the_docs_describe_the_release_review`.

Every task runs under the repository's `strict` flow. Each one's first verification command names only new tests, which fail before the change, and no task adds more than four. land-t07 failed for days with seven tests in three files, so this limit matters. Every task also adds its own session log entry under `docs/sessions/`.

Prerequisite for `release-review-t05`: the `gh` login that runs `factory land` and `factory promote` needs permission to create commit statuses on the repository. The maintainer's own login has it. A separate factory identity given through `GH_TOKEN` needs `statuses: write`.

By hand after `release-review-t02` merges: pin the releaser's model and step limit in this repository's `.factory/config.yaml` (`models.release`, `max_steps.release`), as every other role is pinned. The lander never lands `.factory/` changes, so this is a short PR you merge yourself.

### Risks

1. **A plan never fully lands.** A held, high-risk or hand-done task can keep a plan open, and then no promotion PR appears. **Action:**
   - Abandoned tasks count as done.
   - A human merge of the last task completes the plan on the next pass, even one that merges nothing.
   - `factory promote` by hand opens the PR at any time.
   - The docs and the factory-ops skill name both cases.
2. **Another plan's half-finished work goes along.** The PR's head is `dev`, so tasks that other plans have already landed are promoted with the completed plan. **Action:** the PR body groups tasks by plan, and the releaser's brief says for each task whether its plan has fully landed, so the notes and findings can name partial work. Holding back landed commits would mean cherry-picking, which is out of scope.
3. **A review of a large release is expensive or runs out of steps.** **Action:**
   - One review per trunk head, at a plan's completion or by hand, reused for that head.
   - The step limit is 60 by default and configurable.
   - Cost is shown in the PR.
   - A review that runs out of calls is asked for its verdict without tools.
4. **A HOLD pauses all landing.** `factory land` counts every status on `dev`'s head, so a failing `release review` status would turn `dev` red and stop the very fixes it asks for. **Action:** t05 makes `trunk_state` ignore that context, and the end-to-end test lands a task while the release is held.
5. **A required check blocks a release between reviews.** If `main` requires `release review`, a head that land only updated has no passing status. **Action:** it gets pending with `not reviewed: run factory promote`, and the PR body says the same. The README explains it next to the protection command.
6. **The releaser's judgment is wrong.** A false HOLD wastes a release, and a false PROMOTE gives false comfort. **Action:**
   - Findings must be `file:line` with a severity, and HOLD needs a blocker or major finding.
   - The full report is one command away (`factory promote --show`).
   - The check advises your merge rather than replacing it, and an admin can still merge over it.
7. **Changes to shared files collide.** t01, t03, t04 and t05 change `factory/promote.py`, and other plans change `factory/agents.py`, `factory/db.py` and `factory/cli.py`. **Action:** those tasks are serialized; t01 and t02 share no file. Conflicts with other plans go through the factory's usual conflict resolution.

---

## Background and Evidence

- `factory land` calls `promote.run(root, cfg, db)` after every pass that merged anything (`factory/cli.py:676-684`), so the promotion PR exists from the first landing and moves with each one.
- `factory promote` (`factory/promote.py:97-153`) has no model call. It lists `origin/RELEASE..origin/TRUNK`, matches merge commits to board tasks, and writes the body in `_body` (`factory/promote.py:62-95`): the warning, one section per plan, other commits, and the merge-commit instruction. It always edits an open PR, changed or not.
- The lander (`factory/lander.py`) is the template for a read-only judge. It gets read tools and `git_diff` against a merge base (`factory/agents.py:797-799`), a brief built from evidence the caller supplies, a verdict parser with a reask (`factory/agents.py:98-101`, `674-699`), and one recorded run per head.
- Each lander review is of one task, and each task was reviewed earlier by the build reviewer. Nothing reads the release as a whole. Per-task review also lets things through. In the land plan, the build reviewer found four statements in land-t09's docs (PR #127) that contradicted code from earlier tasks. Its verdict still came out as `APPROVE (unproven)`, and they were fixed by hand before the merge. A release review reads the docs and the code they describe in one diff.
- Every agent step's system prompt includes `contract_block(ctx.task)` (`factory/agents.py:576-582`), and every `runs` row needs a `task_id` (`factory/db.py:39-41`). A promotion is not a task, so the releaser needs a step without a contract and its own board table.
- `land.trunk_state` (`factory/land.py:349-393`) counts every commit status on the trunk head: failure or error makes it red, and anything other than success makes it running. Without an exception, a `release review` status would stop landing.

## Design

### When land promotes

```text
end of each factory land pass (one-shot or --watch)
  │
  ├─ for each selected plan: every task merged|abandoned, ≥1 merged,
  │  and a merged task's merge commit not on origin/RELEASE?
  │      yes ─► "PLAN has landed: promoting TRUNK to RELEASE"
  │             promote + release review of the head (t04; reused per head)
  │
  ├─ else, merged something this pass and a promotion PR is open?
  │      yes ─► promote: update the task list, no review
  │             (Release review: "Not reviewed at NEW …", status pending, t05)
  │
  └─ else ─► no promote
```

A completed plan stays "landed, not promoted" until you merge the promotion PR. Each pass under `--watch` checks it again, but promote edits the PR only when its title or body would change. The review is reused for the same head, so repeated passes cost nothing.

### The releaser

```text
promote with a review (a plan has landed, or by hand)
  │
  ├─ fetch TRUNK and RELEASE · select tasks and other commits (as today)
  ├─ a review of origin/TRUNK's head on the board? ── yes ─► reuse it
  │      no ─► worktree at head · base = merge-base(RELEASE, TRUNK)
  │            release step (read tools + git_diff, no contract) ─► report
  │            record release_reviews row ─► remove worktree
  ├─ write or update the promotion PR (notes, review, task list)
  └─ POST statuses/HEAD  context "release review"   (t05)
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
- every task: its id, plan, goal, risk, non-goals and PR URL; whether it was landed or merged and edited; whether its plan has fully landed;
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

When land only updates the list for a new head, both review sections are replaced by:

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
| `factory/cli.py` | When land promotes (t01); `factory promote --no-review --model --show`, and land's review at a plan's completion (t04) |
| `factory/promote.py` | Plan completion and no-op edits (t01); shared selection (t03); review and body sections (t04); statuses (t05) |
| `factory/prompts/releaser.md` | New: the releaser's prompt (t02) |
| `factory/agents.py` | `release` role, its tools, no contract block, verdict and notes parsing, reask (t02) |
| `factory/config.py`, `factory/flows.py` | `release` in the roles and the reserved names (t02) |
| `factory/releaser.py` | New: the brief and one recorded review (t03) |
| `factory/db.py` | The `release_reviews` table (t03) |
| `factory/land.py` | `trunk_state` skips the `release review` status (t05) |
| `tests/test_promote.py` | New tests (t01, t04, t05); updated promotion expectations (t01) and `--no-review` (t04) |
| `tests/test_dev_lifecycle.py` | Promotion by hand after the last landing (t01); `--no-review` (t04) |
| `tests/test_releaser.py` | New (t02, t03) |
| `tests/test_land.py` | One test (t05) |
| `tests/conftest.py`, `tests/fake_model.py` | Status POSTs in the fake gh; the releaser in the scripted model (t05) |
| `tests/test_release_review.py` | New end-to-end test (t05) |
| `docs/architecture.md`, `docs/reference.md`, `README.md`, both factory-ops skills, `NEXT.md` | Docs (t06) |
| `tests/test_templates.py` | Docs test (t06) |

## Test Plan

### Unit tests

- `tests/test_promote.py`:
  - t01: land promotes once a plan has fully landed; no promotion PR mid-plan; an open promotion PR is updated after any landing;
  - t04: one review per head, opening the PR; land reviews at a plan's completion but not on updates; the out-of-date line; a failed review still writes the PR and exits 1;
  - t05: the status for each outcome.
- `tests/test_releaser.py` (t02, t03):
  - the prompt's verdict line matches the parser;
  - the role is configurable and printable;
  - a release step gets read and diff tools and no contract;
  - a missing verdict is asked for once;
  - the brief's sections;
  - a review recorded on its head;
  - a failed review recorded, with no worktree left.
- `tests/test_land.py` (t05): a failing or pending `release review` status leaves the trunk green.

### End-to-end tests

- `tests/test_release_review.py::test_a_release_review_holds_then_promotes` (t05). Through the real entry points with the scripted models and the fake `gh`, it covers:
  - no promotion mid-plan;
  - the promotion and a HOLD when the plan lands;
  - a landing while held;
  - the promotion and a PROMOTE when a second plan lands;
  - reuse at the same head.

## Verification

- Every task's verification commands, and `uv run pytest -q`.
- By hand after t05 merges:
  1. Run `factory land --watch` while a plan's last task lands, and check that the promotion PR opens with Release notes and Release review sections.
  2. Check that the PR shows a `release review` status.
  3. Run `factory land --dry-run` and check that `dev` still reads green.

## Cross-Workstream Coordination

- **Depends on:** [land](land.md) (done): `factory land`, `factory promote`, the lander pattern, `trunk_state` and the promotion PR.
- **Required by:** none.
- **Related:**
  - [security-review](security-review.md): a security reviewer of one task. The releaser could later look for security problems across a release, but this plan doesn't.
  - [factory-spec](factory-spec.md): owns `docs/spec/`, which this plan doesn't update.
- **Overlaps, with no ordering:** `devbox-t01`, `devbox-t02`, `steer-t01` and `security-review-t06` change `factory/cli.py`; `steer-t01` and `devbox-t02` change `factory/db.py`; flow-tuning and security-review tasks change `factory/agents.py`. The factory's conflict resolution handles these.

## Notes / Out of Scope

- **Merging into `main` automatically.** The release approval stays a human merge.
- **Promoting one plan without the others.** The PR's head is `dev`, so everything landed goes together. Holding back another plan's commits would need cherry-picks or a branch per plan.
- **Acting on findings.** No rework, revert or follow-up contracts come from a HOLD. You fix or plan the work.
- **Release notes outside the PR.** No CHANGELOG file, tags or GitHub releases.
- **Reviewing again at the same head.** A recorded PROMOTE or HOLD is reused. To review again, change `dev`, or delete the row by hand.
- **Transcripts and stats.** Release runs record cost and outcome but no transcript, as for the lander. `factory stats`, `factory show` and the web page don't show them.
- **Including the live smoke's result in the review.** The smoke is still started by hand after the PR opens, so its result can't be in the review.
- **A CI check that the shipped wheel contains `releaser.md`.** The package job checks the lander's prompt; adding the releaser to it changes `.github/`, which is left to a hand PR.
