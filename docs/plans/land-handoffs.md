# Plan: Tell the user when land needs them

**Status:** Planned (2026-12-14). Workstream scoped; awaiting kickoff. Roadmap: [NEXT.md item 32](../../NEXT.md#32-land-doesnt-say-what-it-needs-from-you).

## Plan at a Glance

**Problem:** When `factory land` can't merge a pull request without you, it prints one short line, such as `evals-t05: human: changes .github/workflows/ci.yml`, once, in a scrolling terminal. The line has no link and no next step, and doesn't say that three other PRs are stuck behind it. `factory status` and the web page never see it, and the web page asks you to merge every open PR, even the ones land will merge itself.

**Goal:** When this work is complete, every time land can't move a PR without you, you get the same answer in land's terminal, `factory status`, `factory show` and the web page: which PR, why it stopped, the exact thing to do, and what is waiting behind it.

**In scope:** what land records and prints for each open factory PR and for the trunk; the stuck cases land reports as plain waiting today; how `factory status`, `factory show` and the web page read that record; the docs.

**Out of scope:** changing what land merges, holds, replays or fixes; new notification channels (email, @-mentions, desktop alerts); new web buttons; `factory top`.

**Approach:**
1. Give each stuck case a fixed wording: why it stopped and what you do.
2. Have every land pass save each open PR's state on the board and print a clear "needs you" block when one appears.
3. Catch the cases land treats as plain waiting today: a reviewer's change request, a lander that gives no verdict, GitHub refusing a merge, missing CI, a red trunk.
4. Show the saved record in `factory status`, `factory show` and the web page.

**First task:** `land-handoffs-t01`. It adds the wording and the board storage. Every later task reads them.

> **Reading guide:** Start here for the purpose and scope. Read **Execution Plan** for sequencing and review boundaries, **Task Contracts** for factory-executable work, and **Design** plus the remaining sections for implementation detail.

---

## Execution Plan

### Locked Decisions

| Decision | Choice |
|---|---|
| Where the "needs you" record lives | On the board. Each land pass saves every open factory PR's state, plus the trunk's state and land's own state. Land, `factory status`, `factory show` and the web page all read that record and never ask GitHub themselves. It is as fresh as the last pass, so readers show its age and whether land is still running |
| What counts as "needs you" | Anything that stays stuck until a person acts. That covers today's six human cases (risk high, a protected path, someone else's push, another base, the hold cap, the fix cap), plus a reviewer's change request, no lander verdict twice, GitHub refusing a merge twice, CI that never appears, a failed or vanished run on a PR task, a red trunk, and land crashing. PRs stacked on one that needs you are shown as blocked by it |
| Where land tells you | Land's terminal, `factory status`, `factory show` and the web page, plus the PR comments land already posts. No new comments, @-mentions, email or desktop notifications |
| What the web page may do | Explain each case: why, what to do, what it blocks, and links to the PR and the evidence. It keeps the buttons it already has (Run again, Put on hold, Open pull request, Check GitHub). You still merge on GitHub |
| Land's decisions | Unchanged. This work only reports. Land merges, holds, replays, fixes and retries exactly as it does today |

### Milestones

| # | Outcome | Exit criteria | Parallelizable with |
|---|---|---|---|
| **M1** | Every stuck case has fixed wording, and the board can store one record per PR plus one for land | `tests/test_handoff.py` passes | — |
| **M2** | Land saves each PR's state every pass and prints a "needs you" block when one appears | `tests/test_land_handoff.py` passes and the existing land tests still pass | M4 |
| **M3** | Land reports every stuck case, including the ones it calls waiting today | `tests/test_land_stuck.py` passes | M4 |
| **M4** | The web page's "Needs you" shows only what needs you, with land's why and next step | `tests/test_web_land.py` passes and `tests/test_web.py` still passes | M2, M3 |
| **M5** | `factory status` and `factory show` lead with what needs you | `tests/test_status_land.py` passes | — |
| **M6** | The docs describe the record, the cases and where they appear | `tests/test_templates.py::test_docs_describe_land_handoffs` passes | — |

**Sequence:** `M1 → (M2 → M3 → M5) ∥ M4 → M6` (`∥` parallel, `→` sequential).

### Task Contracts

| Milestone | Task IDs | Coverage |
|---|---|---|
| **M1** | `land-handoffs-t01` | New `factory/handoff.py`: the catalogue of cases with their wording, the `Handoff` and `LandBoard` records, saving and loading them on the board, stack blocking, the terminal block. Two new tables in `factory/db.py`. New `tests/test_handoff.py` |
| **M2** | `land-handoffs-t02` | `factory/land.py` and the land command in `factory/cli.py` save every judged PR, the trunk and land's own state each pass. They print "needs you" blocks, a reminder, a closing summary for a one-shot pass, and the dry run's next steps. New `tests/test_land_handoff.py` |
| **M3** | `land-handoffs-t03` | Land detects the stuck cases it reports as plain waiting today, names the failed trunk checks and the commit that turned the trunk red, and records the open promotion PR. New `tests/test_land_stuck.py` |
| **M4** | `land-handoffs-t04` | `factory/web/views.py`: "Needs you" from land's record, a "Landing" section, a land and trunk banner, the task page's next step. New `tests/test_web_land.py` |
| **M5** | `land-handoffs-t05` | `factory status`, `factory show` and `factory status --json` read land's record. New `tests/test_status_land.py` |
| **M6** | `land-handoffs-t06` | README, docs/architecture.md, docs/reference.md, docs/spec/07-spec.txt, both factory-ops skill copies, NEXT.md item 32. New docs test |

```yaml
- id: land-handoffs-t01
  goal: "A new module factory/handoff.py names every case in which factory land stops for a person or waits, gives each a fixed one-sentence reason and, for the needs-you cases, the exact next step, and saves and loads one record per open factory PR plus one record for land itself on the board"
  spec_refs:
    - "docs/plans/land-handoffs.md#design"
    - "docs/architecture.md#readiness-and-human-only-prs"
    - "docs/architecture.md#fixes"
    - "factory/land.py"
    - "factory/db.py"
  depends_on: []
  non_goals:
    - "Calling the new module from factory land, factory status, factory show or the web page; later tasks do that"
    - "Changing land.readiness, what land merges, or any existing board column"
    - "Calling gh or git: the module works only on values it is given and on the board"
    - "Adding a dependency to pyproject.toml"
  acceptance:
    - "factory/handoff.py defines CASES, a mapping from each case code in the Design section's catalogue (risk_high, protected_path, pushed, other_base, hold_cap, fix_cap, review, no_verdict, refused, no_checks, failed, gone, blocked, fixing, waits, ready, trunk_red, trunk_no_checks, land_stopped, land_not_running) to its state: `you` for the needs-you cases, and `blocked`, `fixing`, `waits` or `ready` for the others"
    - "`handoff.describe(code, **facts)` returns a pair (reason, next_step). The reason is one sentence in the catalogue's wording, filled from facts such as task_id, pr_url, head, path, base, trunk, count, limit, blocker, logins, message, minutes and checks. The next step is a sentence for every `you` code and None for every other code. When a pr_url is given, the next step names the PR by its number (`#158`). Where the catalogue's next step names a command, it contains that exact command with the task id, for example `factory run evals-t05 --force` or `factory show evals-t05 --role land --step review`"
    - "`handoff.Handoff` is a dataclass with task_id, head, state, code, reason, next_step, link, blocks (a tuple of task ids), blocked_by, since and checked_at. `handoff.save(db, handoffs, checked_at, task_ids)` replaces the saved records of exactly the given task_ids with the given handoffs and leaves other tasks' records alone. A saved record keeps the earlier record's `since` when the task, head and code are unchanged, and otherwise takes checked_at as its `since`"
    - "`handoff.load(db)` returns a dict from task id to Handoff, holding only records whose head equals the task's current candidate_sha and whose task is pr_open, conflict, ci_failed, changes_requested, failed or in an active status. A record for an old head, or for a merged, abandoned or queued task, is not returned"
    - "`handoff.LandBoard` is a dataclass with pid, watching, started_at, checked_at, stopped_at, stop_reason, trunk, trunk_sha, trunk_state, trunk_failed (a tuple of (check name, url) pairs), trunk_since, trunk_commit, promotion_url and promotion_tasks. `handoff.save_board(db, board)` stores one such row, and `handoff.load_board(db, home)` returns it, or None before land has ever saved one, with a `running` attribute that is true only when home/land.pid names a live process"
    - "`handoff.board_cases(board, open_prs, now)` returns the board-level needs-you cases as (code, reason, next_step) triples: trunk_red when trunk_state is red, trunk_no_checks when it is none and trunk_since is 10 or more minutes before now, land_stopped when stop_reason holds an error rather than a normal stop, and land_not_running when the board is not running and open_prs is above zero. It returns an empty list when none applies"
    - "`handoff.stack_above(db, task_id)` returns, in board order, every task with an open PR whose stacked_on chain reaches task_id, so the tasks blocked by it are known"
    - "`handoff.render(handoff, pr_url)` returns terminal lines: the first is `NEEDS YOU TASK_ID PR_URL`, followed by indented `why:`, `do:` and, when blocks is not empty, `blocks:` lines listing the blocked task ids separated by commas"
    - "factory/db.py creates the two tables the records live in (Design, Storage) in its schema, so a new board has them, and an older board gets them the next time it is opened for writing. A read-only DB connection can load both records"
    - "New tests/test_handoff.py holds the six tests named in the verification commands and builds its boards with factory.db.open_db in a temporary directory"
    - "docs/sessions/ has this task's session log entry, as the project rules require"
  verification:
    - "uv run pytest -q tests/test_handoff.py::test_every_case_says_why_and_what_you_do tests/test_handoff.py::test_saving_keeps_since_while_the_case_and_head_stay_the_same tests/test_handoff.py::test_records_for_an_old_head_or_a_finished_task_are_not_current tests/test_handoff.py::test_stack_above_lists_every_pr_stacked_on_a_task tests/test_handoff.py::test_the_land_board_record_round_trips_and_reads_read_only tests/test_handoff.py::test_a_needs_you_block_names_the_pr_why_do_and_blocks"
    - "uv run pytest -q tests/test_land.py tests/test_observe.py"
  risk: low

- id: land-handoffs-t02
  goal: "Every factory land pass saves each judged open factory PR's state, the trunk's state and land's own state on the board through factory/handoff.py, and land's terminal shows a needs-you block when a PR starts needing a person, a line when it stops, a half-hourly reminder while anything needs you, a closing summary after a one-shot pass, and the next step in --dry-run"
  spec_refs:
    - "docs/plans/land-handoffs.md#design"
    - "docs/architecture.md#watching-and-promotion"
    - "factory/land.py"
    - "factory/cli.py"
    - "factory/handoff.py"
  depends_on:
    - land-handoffs-t01
  non_goals:
    - "Changing which PRs land reviews, gates, merges, holds, replays or fixes, its PR comments, its readiness verdicts or the order it judges PRs in"
    - "The stuck cases that land-handoffs-t03 adds: review, no_verdict, refused, no_checks, failed, gone, the trunk's failed check links and the commit that turned it red, and the promotion PR"
    - "Reading the record in factory status, factory show or the web page"
    - "Writing to the board during factory land --dry-run"
  acceptance:
    - "After each live pass, handoff.load returns one record for every open factory PR of the selected plans that the pass saw, each at the task's candidate head. Readiness verdicts map onto codes as the Design section's mapping table says: `human` verdicts to risk_high, protected_path, pushed, other_base, hold_cap or fix_cap; a PR whose stack below it holds a `you` record to blocked, with blocked_by naming that task; a running land-started fix to fixing; `ready` to ready; every other wait to waits, with readiness's reason as a sentence. Records of tasks in plans that --plan left out are left alone"
    - "A pass on a trunk that is red, running or without checks still saves every open PR's record before it returns, and the saved LandBoard holds the trunk's name, head sha, state and its failed checks as (name, link) pairs, with empty links until land-handoffs-t03 adds them"
    - "The saved LandBoard holds land's pid, whether it watches, when it started and when the last pass ended. When land stops on Ctrl-C or SIGTERM, stop_reason is `stopped`. When a pass raises, stop_reason is the exception's type and message, the same text land prints in its `factory land failed:` line"
    - "risk_high and protected_path records are `you` only after the lander's MERGE at that head has been posted. Before that, the PR waits with the reason that the lander reviews it first and a person merges it"
    - "With --watch, the first pass in which a task's record is `you`, and any later pass in which its code or reason changes, prints the lines handoff.render returns for it. The first line carries the usual timestamp, and the other lines are indented beneath it. A pass in which nothing changed prints no block. When a task's record stops being `you`, land prints one line `TASK_ID: no longer needs you (` followed by its new state, or `merged`, and `)`"
    - "With --watch, while any record is `you`, land prints one reminder line at most every 30 minutes, `still needs you:` followed by each such task id with how long it has needed you, and ending `factory status lists them`"
    - "A one-shot factory land (no --watch) ends with the needs-you blocks of every `you` record of the selected plans, or the line `nothing needs you`"
    - "factory land --dry-run prints, for a PR land would leave to a person, its line with `needs you:` and the reason, followed by an indented `do:` line with the next step; a PR stacked above one that needs you prints `blocked by TASK_ID`. It writes nothing to the board"
    - "New tests/test_land_handoff.py holds the seven tests named in the verification commands, built on the fake gh and the live_land fixtures of tests/test_land.py. The existing land, land-fix, land-rework and lifecycle tests pass, and tests that read land's dry-run or watch output are updated only where they read the changed human lines"
    - "docs/sessions/ has this task's session log entry, as the project rules require"
  verification:
    - "uv run pytest -q tests/test_land_handoff.py::test_a_pass_records_every_open_pr_and_the_trunk tests/test_land_handoff.py::test_a_pass_on_a_red_trunk_still_records_each_pr tests/test_land_handoff.py::test_watch_prints_a_needs_you_block_once_and_a_line_when_it_clears tests/test_land_handoff.py::test_prs_stacked_above_one_that_needs_you_are_blocked tests/test_land_handoff.py::test_a_one_shot_pass_ends_with_what_needs_you tests/test_land_handoff.py::test_dry_run_says_what_you_do_and_writes_nothing tests/test_land_handoff.py::test_land_records_how_it_stopped"
    - "uv run pytest -q tests/test_land.py tests/test_land_fix.py tests/test_land_rework.py tests/test_handoff.py tests/test_dev_lifecycle.py"
  risk: medium

- id: land-handoffs-t03
  goal: "factory land reports as needs-you the stuck cases it calls waiting today: a reviewer's change request, no lander verdict twice at a head, GitHub refusing the same head's merge on two passes in a row, CI checks missing for 10 minutes on a PR head or the trunk's head, and a failed or vanished run on a PR task. For a red trunk, it records each failed check's link and the commit that turned the trunk red, and it records the open promotion PR"
  spec_refs:
    - "docs/plans/land-handoffs.md#design"
    - "docs/architecture.md#readiness-and-human-only-prs"
    - "factory/land.py"
    - "factory/cli.py"
    - "factory/handoff.py"
  depends_on:
    - land-handoffs-t02
  non_goals:
    - "Changing what land does in any of these cases. It keeps retrying a refused merge each pass, keeps waiting for checks, never starts a fix for a reviewer's request, and never reviews a head twice without a verdict"
    - "Re-running CI, dismissing reviews or posting PR comments"
    - "Opening, updating or merging the promotion PR outside the factory promote call land already makes after a merge"
    - "Reading the record in factory status, factory show or the web page"
  acceptance:
    - "A PR whose task is changes_requested because a reviewer asked for changes (no lander hold) is recorded as review, with the reviewers' logins in the reason and `factory run TASK_ID` in the next step"
    - "A PR at a head with two lander runs that gave no verdict is recorded as no_verdict. Land still does not review that head again"
    - "The first pass in which GitHub refuses a head's merge records waits with GitHub's message. A second pass in a row refusing the same head records refused, with the message. A later successful merge or a new head clears it. Land still retries the merge on every pass, as today"
    - "A PR head with no CI checks while land.require_checks is on is recorded as waits until its saved since is 10 or more minutes old, then as no_checks. A trunk head with no checks becomes trunk_no_checks in handoff.board_cases on the same 10-minute rule"
    - "A PR task whose status is failed is recorded as failed, with the first line of its note. A PR task in an active status whose process is gone is recorded as gone, with the pid. Neither starts a fix"
    - "On a red trunk, the saved LandBoard's trunk_failed holds each failed check's name with its link, taken from the check run's html_url or the status's target_url. trunk_commit names the trunk head's PR and task when the head commit's subject ends with `(#N)` and a board task's pr_url has that number, and otherwise holds the head's sha and subject. trunk_since is when the trunk first turned red at that head"
    - "Each pass records the open PR from the trunk into land.release, if any, as promotion_url, and the number of landed tasks it carries as promotion_tasks. It uses one gh call, and a gh failure leaves the previous values in place"
    - "New tests/test_land_stuck.py holds the seven tests named in the verification commands, built on the fake gh and the land fixtures of tests/test_land.py. The existing land tests pass"
    - "docs/sessions/ has this task's session log entry, as the project rules require"
  verification:
    - "uv run pytest -q tests/test_land_stuck.py::test_a_reviewers_change_request_needs_you tests/test_land_stuck.py::test_no_verdict_twice_needs_you tests/test_land_stuck.py::test_a_merge_refused_twice_needs_you_and_land_keeps_retrying tests/test_land_stuck.py::test_missing_checks_need_you_after_ten_minutes tests/test_land_stuck.py::test_a_failed_or_gone_pr_task_needs_you tests/test_land_stuck.py::test_a_red_trunk_names_its_failed_checks_and_the_commit_that_turned_it_red tests/test_land_stuck.py::test_land_records_the_open_promotion_pr"
    - "uv run pytest -q tests/test_land.py tests/test_land_fix.py tests/test_land_rework.py tests/test_land_handoff.py tests/test_dev_lifecycle.py"
  risk: medium

- id: land-handoffs-t04
  goal: "With land: configured, the web page's Needs you lists exactly what land's saved record says needs a person, plus the board-level cases, each with why, the next step, what it blocks and links; PRs land is handling move to a new Landing section; a banner shows whether land is running and the trunk's state; and a PR task's page takes its next step from land's record"
  spec_refs:
    - "docs/plans/land-handoffs.md#design"
    - "docs/architecture.md#the-web-page"
    - "factory/web/views.py"
    - "factory/handoff.py"
  depends_on:
    - land-handoffs-t01
  non_goals:
    - "New buttons or actions. A Merge button, a land start button and any new POST route are out of scope"
    - "Calling gh or git from the web server, or writing to the board"
    - "Any change to the page for a project without land: configured. Its Needs you, task pages and tally stay exactly as today"
    - "Changing factory/land.py, factory/cli.py or factory/handoff.py"
  acceptance:
    - "With land: configured, the board's Needs you holds, first, one row per handoff.board_cases entry for the saved LandBoard: trunk_red, trunk_no_checks, land_stopped and land_not_running, each with its reason and next step. trunk_red also links each failed check. Then comes one row per task whose handoff.load record is `you`, with its next step, reason, how long it has needed you, `Blocks` and the blocked task ids when there are any, and an Open pull request link. Tasks that are failed or gone without an open PR keep today's rows"
    - "A task row in Needs you keeps the buttons today's rows have for its status: Run again for failed, conflict, ci_failed and changes_requested, and Put on hold for failed. It also gets Run again when its next step names `factory run TASK_ID`, and no other new button"
    - "Open-PR tasks whose record is not `you` are listed in a new Landing section below Running. Each shows land's reason (for blocked, `Blocked by TASK_ID`, linked to that task's page) and its PR link. A PR task with no current record shows `factory land hasn't judged this head yet`"
    - "A banner under the page heading reads the saved LandBoard and shows whether land is running (with its pid and how long ago its last pass was), or when it stopped and why. It shows the trunk's state at its short sha. With an open promotion PR, a line links it with the number of landed tasks it carries. Before land has ever saved a record, the banner says factory land hasn't run on this board"
    - "The heading sentence and the tally's `need you` count the rows in Needs you"
    - "A PR task's page shows, in its next-step section, land's reason as the paragraph, its next step as the heading for a `you` record, `Blocks` with linked task ids, and a link to its PR. Without a current record, the page falls back to today's next step"
    - "Every value from a record is HTML-escaped, and only http and https links are rendered as links"
    - "New tests/test_web_land.py holds the six tests named in the verification commands, built like tests/test_web.py's boards, with records saved through factory.handoff. tests/test_web.py passes unchanged"
    - "docs/sessions/ has this task's session log entry, as the project rules require"
  verification:
    - "uv run pytest -q tests/test_web_land.py::test_needs_you_lists_lands_handoffs_with_next_step_and_blocks tests/test_web_land.py::test_board_level_cases_come_first_in_needs_you tests/test_web_land.py::test_prs_land_is_handling_are_listed_under_landing tests/test_web_land.py::test_the_banner_shows_land_and_the_trunk tests/test_web_land.py::test_a_pr_tasks_page_takes_its_next_step_from_land tests/test_web_land.py::test_a_board_without_land_is_unchanged"
    - "uv run pytest -q tests/test_web.py tests/test_handoff.py"
  risk: medium

- id: land-handoffs-t05
  goal: "With land: configured, factory status starts with a land line and a needs-you section built from land's saved record, shows land's state on each open-PR task line, factory show prints a task's land record, and factory status --json adds each task's record"
  spec_refs:
    - "docs/plans/land-handoffs.md#design"
    - "docs/plans/compact-status.md#design"
    - "factory/cli.py"
    - "factory/observe.py"
    - "factory/handoff.py"
  depends_on:
    - land-handoffs-t03
    - compact-status-t01
  non_goals:
    - "Calling gh from factory status without --refresh, or changing what --refresh reconciles"
    - "Changing factory top, the web page or compact-status's rule for which task lines plain factory status lists"
    - "Any change to factory status, show or --json output for a project without land: configured"
  acceptance:
    - "With land: configured, factory status prints, after the worker's line when there is one, one land line. It reads `land: watching (pid N), last pass Xs ago`, `land: one pass Xm ago` or `land: stopped TIME: REASON`, followed by ` · TRUNK STATE at SHA` for the trunk. Before land has saved a record, it reads `land: hasn't run on this board`"
    - "When anything needs you, the land line is followed by `needs you:` and, for each handoff.board_cases entry and then each task whose record is `you` (in plan order), its handoff.render lines. Nothing extra is printed when nothing needs you"
    - "A pr_open, conflict, ci_failed or changes_requested task's line ends with its PR URL followed by ` · ` and land's state: `needs you: REASON`, `blocked by TASK_ID`, `land: fixing …`, `land: ready` or `land: REASON`. Without a current record, the line is as today"
    - "factory show TASK_ID prints, after the task's fields and before its runs, a `## land` section with the record's state, reason, next step, since, blocks and checked_at when the task has a current record"
    - "factory status --json adds a `land` object holding the record's fields to each row that has a current record. Rows without one have no `land` key"
    - "New tests/test_status_land.py holds the six tests named in the verification commands, each through main([\"status\", …]) or main([\"show\", …]) on a board with records saved through factory.handoff"
    - "docs/sessions/ has this task's session log entry, as the project rules require"
  verification:
    - "uv run pytest -q tests/test_status_land.py::test_status_starts_with_the_land_line tests/test_status_land.py::test_status_lists_what_needs_you_before_the_plans tests/test_status_land.py::test_pr_task_lines_show_lands_state tests/test_status_land.py::test_show_prints_the_land_record tests/test_status_land.py::test_json_rows_carry_the_land_record tests/test_status_land.py::test_status_without_land_is_unchanged"
    - "uv run pytest -q tests/test_status.py tests/test_observe.py tests/test_worker_status.py tests/test_pipeline.py tests/test_dev_lifecycle.py"
  risk: low

- id: land-handoffs-t06
  goal: "The docs describe land's saved record: each needs-you case with its next step, where it appears (land's terminal, factory status, factory show, the web page), how fresh it is, and the reminder; NEXT.md item 32 is marked done"
  spec_refs:
    - "docs/plans/land-handoffs.md#design"
    - "docs/architecture.md#landing-on-the-trunk"
    - "docs/reference.md"
  depends_on:
    - land-handoffs-t03
    - land-handoffs-t04
    - land-handoffs-t05
  non_goals:
    - "Code changes"
    - "Rewriting doc sections that this workstream did not change"
  acceptance:
    - "docs/architecture.md's Readiness and human-only PRs section has a table with one row per needs-you case from the Design catalogue, naming its code and its next step, and says that stacked PRs above one show as blocked by it. Its Watching and promotion section describes the needs-you block, the no-longer line, the 30-minute reminder and the one-shot summary. Its The web page section describes Needs you, Landing and the banner with land: configured"
    - "docs/reference.md's factory land, factory status and factory show rows mention the land record, the land line and the `## land` section, and its board storage notes name the two new tables"
    - "docs/spec/07-spec.txt's section on board reads mentions the land record and that readers never call GitHub for it"
    - "README.md's land section says where to look when land needs you"
    - "The factory-ops skill in .claude/skills/factory-ops/SKILL.md and factory/templates/skills/factory-ops/SKILL.md (kept identical) answers `what does land need from me?` with factory status's needs-you section and the web page's Needs you"
    - "NEXT.md's item 32 is marked done with a link to the architecture section, in the style of the other done items"
    - "New test tests/test_templates.py::test_docs_describe_land_handoffs checks that docs/architecture.md names every needs-you case code from the catalogue (risk_high, protected_path, pushed, other_base, hold_cap, fix_cap, review, no_verdict, refused, no_checks, failed, gone, trunk_red, trunk_no_checks, land_stopped, land_not_running), that both skill copies are identical and mention `needs you`, and that NEXT.md's item 32 is marked done"
    - "docs/sessions/ has this task's session log entry, as the project rules require"
  verification:
    - "uv run pytest -q tests/test_templates.py::test_docs_describe_land_handoffs"
    - "uv run pytest -q tests/test_templates.py tests/test_spec_t04.py"
  risk: low
```

Planned test additions: `tests/test_handoff.py` (6 tests, t01), `tests/test_land_handoff.py` (7 tests, t02), `tests/test_land_stuck.py` (7 tests, t03), `tests/test_web_land.py` (6 tests, t04), `tests/test_status_land.py` (6 tests, t05), `tests/test_templates.py::test_docs_describe_land_handoffs` (t06). Each verification command names its new tests, so a filter that selects nothing fails.

Prerequisite for `land-handoffs-t05`: `compact-status-t01` must be merged or have an open PR. Both tasks change `cmd_status` and its tests, so t05 builds on top of it.

### Risks

1. **The record goes stale.** The board says only what land's last pass saw, and land may have stopped. **Action:** every reader shows the record's age and whether `land.pid` is live. `land_not_running` and `land_stopped` are needs-you cases of their own, and records for an old head or a finished task are never shown (t01).
2. **Reporting code breaks landing.** t02 and t03 add code to the pass that merges PRs. **Action:** both contracts make land's decisions a non-goal, and the existing land, land-fix, land-rework and lifecycle tests run in their verification. Saving a record is the last step of judging a PR, so it can't change which PR merges.
3. **Too many alerts.** A PR that flaps between waiting and needing you would print a block every pass. **Action:** a block prints only when the code or reason changes. Waits for missing checks and a refused merge need 10 minutes or two passes before they become needs-you, and the reminder is at most every 30 minutes.
4. **Clashes with compact-status.** `compact-status-t01` rewrites `cmd_status` and its tests. **Action:** t05 depends on it, and builds on its row rule without changing it.
5. **The web page hides a PR you used to see.** Moving land-handled PRs out of Needs you could hide one that does need you if land's record is wrong. **Action:** they stay visible in Landing with land's reason, and a board without `land:` is unchanged (t04's last test).

---

## Background and Evidence

The board on 2026-12-14, with `factory land --watch` running:

```
$ factory land --dry-run
trunk dev at 7d303ab39b80: green
devbox-t10   waits: reviewing:  https://github.com/PaddyMc/software-factory/pull/166
devbox-t11   waits: stacked on devbox-t10 https://github.com/PaddyMc/software-factory/pull/167
evals-t05    waits for a human: changes .github/workflows/ci.yml https://github.com/PaddyMc/software-factory/pull/158
evals-t06    waits: stacked on evals-t05 https://github.com/PaddyMc/software-factory/pull/160
evals-t07    waits: stacked on evals-t06 https://github.com/PaddyMc/software-factory/pull/162
evals-t08    waits: stacked on evals-t07 https://github.com/PaddyMc/software-factory/pull/163

$ factory status | grep evals-t05
  evals-t05    pr_open    builds=1  $13.09 https://github.com/PaddyMc/software-factory/pull/158
```

`evals-t05` blocks three PRs, and only a person can merge it. That fact is in one watch event and in a dry run you have to think of running. `factory status` shows `pr_open` with no note, and `factory show evals-t05` prints `note: None`. The web page lists all five open PRs under Needs you with "Review and merge pull request #N. Every gate passed. Merging is your approval." Land would merge four of them itself.

Where the information is lost:

- `land.readiness` (`factory/land.py:38-90`) returns `human` with a short fragment (`risk: high`, `changes PATH`, `someone else pushed to it`, `targets BASE, not the trunk TRUNK`, `held N times by the lander`, `fixed N times by factory land`). `_reason` (`factory/land.py:108-115`) prints `TASK: human: FRAGMENT` once, the first time it changes, with no PR link, next step or stack.
- Some cases need a person but read as waiting:
  - A reviewer's change request is reported as `waits: changes_requested: …` (`factory/land.py:47-48`), and land starts no fix for it (`fix_blocker`, `factory/land.py:19-29`).
  - After two lander runs with no verdict at one head, land never reviews it again and logs a wait (`factory/land.py:593-596`).
  - A refused merge is logged each pass and retried, and nothing says when it keeps failing (`factory/land.py:633-638`).
  - A PR head without checks waits forever while `require_checks` is on (`factory/land.py:78-79`).
  - A red trunk prints the failed check names, but no links and not which commit broke it (`factory/land.py:520-535`).
- Nothing is saved. Land's verdicts live in the process (`reasons` in `_land_live`, `factory/cli.py:718-789`). When land crashed on 2026-12-12 (`factory land failed: PipelineError: git worktree add … already exists`, fixed by #169), the only trace was that terminal line, and nothing else showed that landing had stopped.
- `factory status` prints a PR task's URL and stack only (`observe.detail`, `factory/observe.py:80-81`).
- The web page's Needs you does not know about land (`_needs_next`, `factory/web/views.py:162-181`). It tells you to merge every `pr_open` task.

## Design

### Terms

- **Needs you:** land can't move the PR, or landing as a whole, until a person acts.
- **Record:** what the last land pass concluded about one open factory PR (a `Handoff`), or about land and the trunk (the `LandBoard`).
- **Blocked:** a PR stacked above one that needs you. It needs nothing itself, but it can't land first.

### Flow

```
 land pass ──► readiness + pass facts ──► code (case) ──► handoff.describe ──► Handoff
     │                                                                          │
     ├──► trunk_state, pid, promotion ──► LandBoard                              │
     ▼                                                                          ▼
 board (factory.db): land_tasks rows, land_board row  ◄────────── handoff.save / save_board
     │
     ├──► land's terminal   (needs-you blocks, no-longer lines, reminder, summary)
     ├──► factory status    (land line, needs you section, task line suffix, --json)
     ├──► factory show      (## land)
     └──► factory web       (Needs you, Landing, banner, task page next step)
```

### Catalogue

`#N` is the PR number and `HEAD` the first 12 characters of a sha. The wording is the contract: t01 encodes it, the others reuse it.

| Code | State | When | Reason | Next step |
|---|---|---|---|---|
| `risk_high` | you | readiness `human` (`risk: high`) and the lander's MERGE posted at this head | Its contract is risk: high, so land never merges it. The lander passed HEAD. | Review #N and merge it on GitHub, or close it. |
| `protected_path` | you | readiness `human` (`changes PATH`) and the lander's MERGE posted | It changes PATH, and land never merges changes to .factory/, .github/ or guidance files. The lander passed HEAD. | Review #N and merge it on GitHub, or close it. |
| `pushed` | you | readiness `human` (`someone else pushed to it`) | Its head HEAD isn't the factory's candidate: someone pushed to it, and land merges only heads it reviewed. | Merge or close #N yourself, or `factory run TASK --force` to rebuild it (that replaces the pushed commits). |
| `other_base` | you | readiness `human` (`targets BASE …`) | It targets BASE, not TRUNK. | Change #N's base to TRUNK on GitHub, or merge it yourself. |
| `hold_cap` | you | readiness `human` (`held N times …`) | The lander held it COUNT times (land.max_holds is LIMIT). | Read the last hold with `factory show TASK --role land --step review`, then merge or close #N, or `factory run TASK --force`. |
| `fix_cap` | you | readiness `human` (`fixed N times …`) | Land started COUNT fixes for BLOCKER (land.max_fixes is LIMIT), and it is still blocked. | Fix it on factory/TASK by hand, run `factory run TASK`, or rebuild with `factory run TASK --force`. |
| `review` | you | `changes_requested` with no lander hold (t03) | LOGINS requested changes. | Run `factory run TASK` to address the review, or answer it on #N. |
| `no_verdict` | you | two no-verdict lander runs at this head (t03) | The lander gave no verdict twice at HEAD, so land won't review this head again. | Read `factory show TASK --role land --step review`, then merge #N yourself or `factory run TASK --force` for a new head. |
| `refused` | you | GitHub refused this head's merge on two passes in a row (t03) | GitHub refused to merge HEAD twice: MESSAGE | Check #N and TRUNK's branch protection on GitHub, and merge it yourself once GitHub allows it. |
| `no_checks` | you | no checks on the head for 10 minutes, `require_checks` on (t03) | No CI checks have appeared on HEAD in MINUTES minutes, and land.require_checks is on. | Make CI run on pull requests into TRUNK, or re-run CI on #N. |
| `failed` | you | an open-PR task whose status is `failed` (t03) | Its last factory run failed: NOTE | Read `factory show TASK`, then run `factory run TASK`. |
| `gone` | you | an open-PR task in an active status whose pid is dead (t03) | Its factory run (pid PID) is gone. | Run `factory status --refresh`, then `factory run TASK`. |
| `blocked` | blocked | a PR below it in its stack has a `you` record | Stacked on BLOCKER, which needs you. | — |
| `fixing` | fixing | a land-started fix is running | Land is fixing BLOCKER (fix COUNT of LIMIT). | — |
| `waits` | waits | any other wait, including the first refusal and checks missing for under 10 minutes | Readiness's reason as a sentence, e.g. "CI is running (2 of 5 checks pending)." | — |
| `ready` | ready | readiness `ready` | Ready: land reviews and merges it on its next pass while TRUNK is green. | — |

Board-level cases, from `handoff.board_cases`:

| Code | When | Reason | Next step |
|---|---|---|---|
| `trunk_red` | `trunk_state` is red | TRUNK is red at HEAD: CHECKS failed. COMMIT | Fix TRUNK, or re-run the failed checks if they are flaky. Land merges nothing until TRUNK is green. |
| `trunk_no_checks` | no checks on the trunk's head for 10 minutes | TRUNK's head HEAD has had no checks for MINUTES minutes. | Make CI run on pushes to TRUNK. |
| `land_stopped` | `stop_reason` is an error | factory land stopped at TIME: ERROR | Start it again with `factory land --watch`. |
| `land_not_running` | `land.pid` names no live process and factory PRs are open | factory land isn't running, and COUNT factory PRs are open. | Start `factory land --watch`. |

For a red trunk, COMMIT is `HEAD is #N (TASK), landed by factory land`, `HEAD is #N (TASK), merged by a person` or `HEAD is "SUBJECT"`.

### The terminal block

```
2026-12-14T12:00:00 NEEDS YOU evals-t05 https://github.com/PaddyMc/software-factory/pull/158
    why:    It changes .github/workflows/ci.yml, and land never merges changes to .factory/, .github/ or guidance files. The lander passed f91eafe4dfa0.
    do:     Review #158 and merge it on GitHub, or close it.
    blocks: evals-t06, evals-t07, evals-t08
2026-12-14T12:40:00 still needs you: evals-t05 (40m): factory status lists them
2026-12-14T13:02:00 evals-t05: no longer needs you (merged)
```

### Storage

Two tables in `factory/db.py`'s schema (`CREATE TABLE IF NOT EXISTS`, so older boards gain them when next opened for writing):

```sql
CREATE TABLE IF NOT EXISTS land_tasks (
    task_id    TEXT PRIMARY KEY REFERENCES tasks(id),
    head       TEXT,              -- the candidate land judged
    state      TEXT NOT NULL,     -- you | blocked | fixing | waits | ready
    code       TEXT NOT NULL,     -- the catalogue code
    reason     TEXT NOT NULL,
    next_step  TEXT,
    link       TEXT,              -- the best evidence URL: the PR, a lander comment or a check
    blocks     TEXT,              -- JSON list of task ids
    blocked_by TEXT,
    since      TEXT NOT NULL,     -- when this code began at this head
    checked_at TEXT NOT NULL      -- the pass that wrote it
);
CREATE TABLE IF NOT EXISTS land_board (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    pid INTEGER, watching INTEGER, started_at TEXT, checked_at TEXT, stopped_at TEXT, stop_reason TEXT,
    trunk TEXT, trunk_sha TEXT, trunk_state TEXT, trunk_failed TEXT, trunk_since TEXT, trunk_commit TEXT,
    promotion_url TEXT, promotion_tasks INTEGER
);
```

Land writes, and every reader only reads, through `factory.handoff`. The web server keeps its read-only connection.

### The web page with `land:`

```
┌ 2 tasks need you. 1 is running.                         [tally]
│ land: watching (pid 2450273), last pass 40s ago · dev green at 7d303ab
│ Promotion PR #N (dev → main) carries 6 landed tasks
├ Needs you 2
│ ● evals-t05   Review #158 and merge it on GitHub, or close it.
│               It changes .github/workflows/ci.yml, … The lander passed f91eafe4dfa0.
│               Blocks evals-t06, evals-t07, evals-t08 · needs you for 2h      [Open pull request]
├ Running 1
├ Landing 6
│ ◆ evals-t06   Blocked by evals-t05                                          [Open pull request]
│ ◆ devbox-t11  Stacked on devbox-t10, which is being reviewed.               [Open pull request]
└ Plans …
```

## Files Changed

| File | Change |
|---|---|
| `factory/handoff.py` | New: the catalogue, `describe`, `Handoff`, `LandBoard`, save/load, `board_cases`, `stack_above`, `render` (t01) |
| `factory/db.py` | The `land_tasks` and `land_board` tables (t01) |
| `factory/land.py` | Map verdicts to codes, save records, detect the extra stuck cases, the red trunk's links and commit (t02, t03) |
| `factory/cli.py` | Land's process record, needs-you blocks, reminder, summary and dry-run wording (t02); the promotion lookup (t03); the status land line, needs-you section, task line suffix, `show`'s `## land` and `--json` (t05) |
| `factory/observe.py` | The open-PR task line's land suffix (t05) |
| `factory/web/views.py`, `factory/web/static/*` | Needs you, Landing, the banner and the task page with `land:` (t04) |
| `tests/test_handoff.py`, `tests/test_land_handoff.py`, `tests/test_land_stuck.py`, `tests/test_web_land.py`, `tests/test_status_land.py` | New tests (t01–t05) |
| `tests/test_land.py` | Only assertions that read the changed human lines of the dry run (t02) |
| `README.md`, `docs/architecture.md`, `docs/reference.md`, `docs/spec/07-spec.txt`, both `factory-ops` skill copies, `NEXT.md`, `tests/test_templates.py` | Docs and their test (t06) |

## Test Plan

### Unit tests

- `test_handoff.py` (t01):
  - every code's wording, and the commands in its next steps;
  - `since` kept while the case holds;
  - stale records dropped;
  - `stack_above`;
  - LandBoard round-trip through a read-only connection;
  - the rendered block.
- `test_web_land.py` (t04): Needs you and Landing from saved records, board-level rows first, the banner, a PR task's page, and an unchanged page without `land:`.
- `test_status_land.py` (t05): the land line, the needs-you section, task line suffixes, `show`'s `## land`, `--json`, and unchanged output without `land:`.

### End-to-end tests

- `test_land_handoff.py` (t02) runs `factory land` through `main` with the fake gh and a scripted lander, as `tests/test_land.py` does:
  - records saved for every PR and the trunk, including on a red trunk;
  - blocks printed once, and the line when one clears;
  - blocked stacks;
  - the one-shot summary;
  - the dry run's `do:` line with no writes;
  - stop and crash records.
- `test_land_stuck.py` (t03) uses the same harness: a reviewer's request, no verdict twice, a merge refused twice while land retries, missing checks past 10 minutes, a failed or gone PR task, a red trunk with links and its commit, and the promotion PR.
- `tests/test_dev_lifecycle.py` keeps passing in t02 and t03. Its human-only PR (`demo-t04`, risk high) exercises `risk_high` end to end.

## Verification

- Each contract's commands, then `uv run pytest -q` for the whole suite.
- On this repository's board after t03 merges, `factory land --watch` prints a needs-you block for a human-only PR such as `evals-t05` and for nothing land can move itself. `factory land --dry-run` prints the same next step.
- After t04 and t05 merge, `factory status` and `factory web` show the same cases while land watches. Stopping land with Ctrl-C shows `land: stopped …` in both.

## Cross-Workstream Coordination

- **Depends on:** [land](land.md) and [land-fix](land-fix.md) (shipped): readiness, the lander, holds, fixes and their caps. [compact-status](compact-status.md) `compact-status-t01`: t05 changes the same `cmd_status`, so it builds on it.
- **Required by:** none yet. [tag-gate](tag-gate.md) can read `handoff.load` to say why a gate run got stuck, but doesn't need it.
- **Shares files with:** [devbox](devbox.md)'s later tasks and [steer](steer.md) `steer-t01` also change `factory/cli.py`, in other functions. The factory's conflict rework handles a clash.

## Notes / Out of Scope

- **New channels:** PR @-mentions, email and desktop notifications stay out (locked decision). The record is the place another channel would read from.
- **New web actions:** a Merge button (with the click as approval) and a Start land button were considered and left out. Merging stays on GitHub.
- **`factory top`:** it keeps its view. Showing the needs-you section there is a small follow-up that can reuse `handoff.render`.
- **The devbox worker:** it doesn't run land today. If it does later, it writes the same records.
