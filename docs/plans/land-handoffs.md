# Plan: Tell the user when land needs them

**Status:** Planned (2026-12-14). Workstream scoped; awaiting kickoff. Roadmap: [NEXT.md item 32](../../NEXT.md#32-land-doesnt-say-what-it-needs-from-you).

## Plan at a Glance

**Problem:** When `factory land` can't merge a pull request without you, it prints one short line, such as `evals-t05: human: changes .github/workflows/ci.yml`, once, in a scrolling terminal. The line has no link and no next step, and it doesn't say that three other PRs are stuck behind it. Nothing else learns it: not `factory status`, not the web page, not another machine's land. Each land also keeps its own hold and fix counts, so two lands on two machines can each spend the full fix budget on one PR.

**Goal:** When this work is complete, every land, every machine's `factory status` and web page, and the PR itself on GitHub tell you the same thing when land can't move a PR without you: which PR, why it stopped, the exact thing to do, and what is waiting behind it. Land's caps count across every machine.

**In scope:** a shared record of each open factory PR and each running land, kept on GitHub; the stuck cases land reports as plain waiting today; land's terminal; `factory status`, `factory show` and the web page; the docs.

**Out of scope:** changing what land merges or when; email, @-mentions or desktop alerts; new web buttons; `factory top`.

**Approach:**
1. Give each stuck case fixed wording: why it stopped, and what you do.
2. Keep each PR's record, its hold and fix counts, and each land's state on GitHub, where every machine reads them.
3. Have land write the records each pass, mark the PR on GitHub, and print a "needs you" block.
4. Show the records in `factory status`, `factory show` and the web page.

**First task:** `land-handoffs-t01`. It sets the wording of every case, which every later task reuses.

> **Reading guide:** Start here for the purpose and scope. Read **Execution Plan** for sequencing and review boundaries, **Task Contracts** for factory-executable work, and **Design** plus the remaining sections for implementation detail.

---

## Execution Plan

### Locked Decisions

| Decision | Choice |
|---|---|
| Where the records live | **On GitHub.** Each board is local to one machine, and every land instance needs to know what the others concluded. Each land instance keeps its own state in the git ref `refs/factory/land/boards/<board id>`. Each open factory PR's record, with its shared counts, is in `refs/factory/land/tasks/<task id>`. Both refs are commits holding one JSON file. Any board reads every record with one `git fetch`, and each board caches what it last fetched for `factory status` and the web page |
| How people see it on GitHub | **One land comment per PR, plus a label.** The first time a PR needs you, land posts one comment. It holds a hidden `<!-- factory-land {...} -->` block and the readable why, what to do and what it blocks, and land edits it in place from then on. The `factory: needs you` label is on the PR exactly while a person must act |
| Several land instances | **They run at once and share their counts.** Every land reads every record. Lander holds, land-started fixes, verdict-less reviews and refused merges are counted in the PR's shared record, updated with a leased push (the compare-and-swap the claim commits use). The caps hold across every machine, and a fresh build resets them everywhere |
| What counts as "needs you" | **Anything that stays stuck until a person acts:**<ul><li>today's six human cases: risk high, a protected path, someone else's push, another base, the hold cap, the fix cap</li><li>a reviewer's change request</li><li>no lander verdict twice</li><li>GitHub refusing a merge twice</li><li>CI that never appears</li><li>a failed or vanished run on a PR task</li><li>a red trunk</li><li>a land that crashed</li><li>no land running while factory PRs are open</li></ul>PRs stacked on one that needs you are shown as blocked by it |
| Where land tells you | **Land's terminal, the PR's land comment and label, `factory status`, `factory show` and the web page.** No @-mentions, email or desktop notifications |
| What the web page may do | **Explain each case with the buttons it already has.** It shows why, what to do, what the PR blocks, and links. The buttons stay Run again, Put on hold, Open pull request and Check GitHub, and you merge on GitHub |
| Land's decisions | **Unchanged, apart from the caps counting across machines.** Land reviews, merges, holds, replays, fixes and retries by today's rules |

### Milestones

| # | Outcome | Exit criteria | Parallelizable with |
|---|---|---|---|
| **M1** | Every stuck case has fixed wording | `tests/test_handoff.py` passes | — |
| **M2** | Records and counts can be read and written on GitHub by any number of lands without losing an update, and cached on each board | `tests/test_landstate.py` passes | — |
| **M3** | Land shares its state every pass, marks PRs that need you on GitHub, and prints a "needs you" block | `tests/test_land_handoff.py` passes and the existing land tests still pass | M5 |
| **M4** | Hold and fix caps hold across every land instance | `tests/test_land_shared_counts.py` passes | M5 |
| **M5** | The web page's Needs you shows only what needs you, with why and what to do | `tests/test_web_land.py` passes and `tests/test_web.py` still passes | M3, M4, M6 |
| **M6** | Land reports every stuck case, including the ones it calls waiting today | `tests/test_land_stuck.py` passes | M5 |
| **M7** | `factory status` and `factory show` lead with what needs you, on every board | `tests/test_status_land.py` passes | — |
| **M8** | The docs describe the records, the cases and where they appear | `tests/test_templates.py::test_docs_describe_land_handoffs` passes | — |
| **M9** | Two lands on two boards share one repository's records on GitHub | The t09 session entry records the run | — |

**Sequence:** `M1 → M2 → (M3 → M4 → M6 → M7) ∥ M5 → M8 → M9` (`∥` parallel, `→` sequential).

### Task Contracts

| Milestone | Task IDs | Coverage |
|---|---|---|
| **M1** | `land-handoffs-t01` | New `factory/handoff.py`: the catalogue of cases and their wording, the `Handoff`, `Counts` and `Instance` records, the board-level cases, the terminal block. New `tests/test_handoff.py` |
| **M2** | `land-handoffs-t02` | New `factory/landstate.py`: fetching and leased writes of the land refs, the PR's land comment and label, and the board's cache tables in `factory/db.py`. Comment edits and labels in `tests/conftest.py`'s fake `gh`. New `tests/test_landstate.py` |
| **M3** | `land-handoffs-t03` | `factory/land.py` and land in `factory/cli.py`: shared records and instance state each pass, the comment and label, needs-you blocks, the reminder, the one-shot summary, the dry run's next steps. New `tests/test_land_handoff.py` |
| **M4** | `land-handoffs-t04` | Holds and fixes counted in the shared record; a fresh build resets it. New `tests/test_land_shared_counts.py` |
| **M5** | `land-handoffs-t05` | `factory/web/views.py`: Needs you from the cached records, a Landing section, a land and trunk banner, the task page's next step. New `tests/test_web_land.py` |
| **M6** | `land-handoffs-t06` | The stuck cases land calls waiting today, the red trunk's failed check links and the commit that turned it red, the promotion PR. New `tests/test_land_stuck.py` |
| **M7** | `land-handoffs-t07` | The refresh caches the records. `factory status`, `factory show` and `--json` read them. New `tests/test_status_land.py` |
| **M8** | `land-handoffs-t08` | README, docs/architecture.md, docs/reference.md, docs/spec/07-spec.txt, both factory-ops skill copies, NEXT.md item 32. New docs test |
| **M9** | `land-handoffs-t09` | By hand: two lands on two boards against this repository, recorded in a session entry |

```yaml
- id: land-handoffs-t01
  goal: "A new module factory/handoff.py names every case in which factory land stops for a person or waits, gives each a fixed one-sentence reason and, for the needs-you cases, the exact next step, and defines the records that later tasks share on GitHub: a PR's Handoff with its Counts, and a land instance's Instance"
  spec_refs:
    - "docs/plans/land-handoffs.md#design"
    - "docs/architecture.md#readiness-and-human-only-prs"
    - "docs/architecture.md#fixes"
    - "factory/land.py"
  depends_on: []
  non_goals:
    - "Storing or sending records anywhere: the module works only on values it is given, with no git, gh or database call"
    - "Calling the module from factory land, factory status, factory show or the web page"
    - "Changing land.readiness or what land merges"
    - "Adding a dependency to pyproject.toml"
  acceptance:
    - "factory/handoff.py defines CASES, a mapping from each code in the Design section's catalogue to its state. The `you` codes are risk_high, protected_path, pushed, other_base, hold_cap, fix_cap, review, no_verdict, refused, no_checks, failed and gone. The other codes are blocked, fixing, waits and ready. BOARD_CASES lists trunk_red, trunk_no_checks, land_stopped and land_not_running"
    - "`handoff.describe(code, **facts)` returns a pair (reason, next_step). The reason is one sentence in the catalogue's wording, filled from facts such as task_id, pr_url, head, path, base, trunk, count, limit, blocker, logins, message, minutes, pid, note, checks and commit. The next step is a sentence for every `you` code and every board case, and None otherwise. When a pr_url is given, the next step names the PR by its number (`#158`). Where the catalogue's next step names a command, it contains that command with the task id, for example `factory run evals-t05 --force` or `factory show evals-t05 --role land --step review`"
    - "`handoff.Counts` is a dataclass holding holds (a tuple of held head shas), fixes (an int), no_verdict (a dict from head sha to an int) and refused (a dict with head, passes and message, or None). `handoff.Handoff` is a dataclass with task_id, head, state, code, reason, next_step, link, blocks (a tuple of task ids), blocked_by, since, board, checked_at and counts. `handoff.Instance` is a dataclass with board, host, pid, watching, poll, started_at, checked_at, stopped_at, stop_reason, trunk, trunk_sha, trunk_state, trunk_failed (a tuple of (check name, link) pairs), trunk_since, trunk_commit, promotion_url and promotion_tasks"
    - "`handoff.to_json(record)` and `handoff.from_json(text)` round-trip each of the three records exactly, and from_json ignores keys it doesn't know, so an older land can read a newer record"
    - "`handoff.carry(old, new)` returns new with old's since when both are for the same task, head and code, and new's own since otherwise. It never lowers a count: holds are the union of both, and fixes, no_verdict and refused passes are the larger of the two"
    - "`handoff.running(instance, now)` is true when instance has no stop_reason and its checked_at is within max(3 × poll, 600) seconds of now. `handoff.board_cases(instances, open_prs, now)` returns the board-level needs-you cases as (code, reason, next_step) triples:<ul><li>trunk_red, when the newest running instance's trunk_state is red;</li><li>trunk_no_checks, when that trunk_state is none and its trunk_since is 10 or more minutes before now;</li><li>land_stopped, for each instance whose stop_reason holds an error rather than `stopped`, within 24 hours of now;</li><li>land_not_running, when no instance is running and open_prs is above zero.</li></ul>It returns an empty list when none applies"
    - "`handoff.stack_above(prs, task_id)` takes a mapping from task id to the task id its PR is stacked on (or None). It returns every task whose stacked_on chain reaches task_id, in sorted order"
    - "`handoff.render(record, pr_url)` returns terminal lines. The first is `NEEDS YOU TASK_ID PR_URL`, followed by indented `why:` and `do:` lines and, when blocks is not empty, a `blocks:` line listing the blocked task ids separated by commas. `handoff.comment_body(record, pr_url)` returns the PR comment: its first line is `<!-- factory-land ` followed by the record's JSON and ` -->`, then a heading `factory land: needs you` or `factory land: no longer needs you`, the why, the next step and the blocked PRs"
    - "New tests/test_handoff.py holds the six tests named in the verification command"
    - "docs/sessions/ has this task's session log entry, as the project rules require"
  verification:
    - "uv run pytest -q tests/test_handoff.py::test_every_case_says_why_and_what_you_do tests/test_handoff.py::test_records_round_trip_and_ignore_unknown_keys tests/test_handoff.py::test_carry_keeps_since_and_never_lowers_a_count tests/test_handoff.py::test_board_cases_follow_the_running_instances tests/test_handoff.py::test_stack_above_lists_every_pr_stacked_on_a_task tests/test_handoff.py::test_the_block_and_the_comment_name_why_do_and_blocks"
    - "uv run pytest -q tests/test_land.py tests/test_observe.py"
  risk: low

- id: land-handoffs-t02
  goal: "A new module factory/landstate.py keeps land's shared records on GitHub and caches them on the board. It fetches every refs/factory/land ref in one git call, writes a PR's record with a leased push that no concurrent writer can overwrite, writes an instance's own ref, posts or edits the PR's one land comment, and adds or removes the `factory: needs you` label"
  spec_refs:
    - "docs/plans/land-handoffs.md#design"
    - "factory/claims.py"
    - "factory/handoff.py"
    - "factory/db.py"
    - "tests/conftest.py"
  depends_on:
    - land-handoffs-t01
  non_goals:
    - "Calling the module from factory land, the refresh, factory status or the web page"
    - "Any other git ref, branch or PR body, and the claim refs and claim blocks"
    - "Removing the board's land_holds and land_fixes columns"
  acceptance:
    - "`landstate.fetch(root, remote='origin')` runs one `git fetch` of `+refs/factory/land/*:refs/factory/land/*` (pruning deleted refs) and returns a Snapshot with tasks (task id to Handoff) and instances (board id to Instance), read from each ref's commit's `record.json`. A ref whose file does not parse is skipped with a warning on stderr"
    - "`landstate.write_task(root, task_id, update, remote='origin')` calls update with the task's current record (or None) and pushes the result as a new commit with no parent, holding `record.json`, to `refs/factory/land/tasks/TASK_ID` with `--force-with-lease` on the value it read. When the lease is lost it fetches and calls update again, up to 3 tries, then raises LandStateError. It writes nothing when update returns a record equal to the current one, apart from checked_at. Two writers racing on one ref both succeed in turn, and neither's counts are lost"
    - "`landstate.delete_task(root, task_id, remote='origin')` deletes that ref with a lease on the value it read, and does nothing when the ref doesn't exist. `landstate.write_board(root, instance, remote='origin')` force-pushes the instance's commit to `refs/factory/land/boards/BOARD_ID`"
    - "Every git call uses github.git_options(os.environ), as claims.py does, and none touches a branch, the working tree or the index"
    - "`landstate.sync_comment(root, pr_url, record)` finds the PR's issue comment whose body starts with `<!-- factory-land `. When the record is `you` and there is no such comment, it posts handoff.comment_body. When there is one, it edits it with `gh api -X PATCH repos/{owner}/{repo}/issues/comments/ID` only when its text differs, and otherwise makes no write. It adds the `factory: needs you` label when the record is `you` and removes it otherwise, creating the label in the repository on first use and accepting GitHub's `already_exists` answer. A PR with no land comment whose record isn't `you` gets no comment"
    - "factory/db.py's schema has two cache tables, land_tasks (one row per task: the Handoff as JSON, its state, code and checked_at) and land_instances (one row per board: the Instance as JSON and checked_at), created with CREATE TABLE IF NOT EXISTS. `landstate.cache(db, snapshot, fetched_at)` replaces both tables' rows with the snapshot's and records fetched_at. `landstate.cached(db)` returns the Snapshot and fetched_at through a read-only connection too, or an empty Snapshot and None before any cache"
    - "`landstate.current(db, snapshot)` returns the records that still apply: the task exists on the board, its candidate_sha equals the record's head, and its status is pr_open, conflict, ci_failed, changes_requested, failed or an active status"
    - "tests/conftest.py's fake gh also answers listing a PR's issue comments with their ids, editing one by id with PATCH, and adding, removing and creating labels, keeping its state in its JSON state file. Its existing answers are unchanged"
    - "New tests/test_landstate.py holds the seven tests named in the verification command. They use a local bare repository as origin and the fake gh"
    - "docs/sessions/ has this task's session log entry, as the project rules require"
  verification:
    - "uv run pytest -q tests/test_landstate.py::test_one_fetch_reads_every_task_and_instance_record tests/test_landstate.py::test_a_leased_write_retries_and_keeps_both_writers_counts tests/test_landstate.py::test_an_unchanged_record_is_not_pushed tests/test_landstate.py::test_deleting_a_task_record_is_leased tests/test_landstate.py::test_the_land_comment_is_posted_once_and_edited_in_place tests/test_landstate.py::test_the_label_marks_exactly_the_prs_that_need_you tests/test_landstate.py::test_the_cache_reads_back_through_a_read_only_board"
    - "uv run pytest -q tests/test_handoff.py tests/test_claims.py tests/test_land.py tests/test_github.py"
  risk: medium

- id: land-handoffs-t03
  goal: "Every factory land pass fetches the shared records, writes a record for each open factory PR it judged and its own instance record through factory/landstate.py, keeps the PRs' land comments and labels in step, caches the snapshot on its board, and prints a needs-you block when a PR starts needing a person, a line when it stops, a reminder at most every 30 minutes, a summary after a one-shot pass, and the next step in --dry-run"
  spec_refs:
    - "docs/plans/land-handoffs.md#design"
    - "docs/architecture.md#watching-and-promotion"
    - "factory/land.py"
    - "factory/cli.py"
    - "factory/landstate.py"
  depends_on:
    - land-handoffs-t02
  non_goals:
    - "Changing which PRs land reviews, gates, merges, holds, replays or fixes, its existing PR comments, its readiness verdicts or the order it judges PRs in"
    - "Moving the hold and fix counts into the shared record (land-handoffs-t04)"
    - "The stuck cases that land-handoffs-t06 adds: review, no_verdict, refused, no_checks, failed, gone, the trunk's check links and the commit that turned it red, and the promotion PR"
    - "Reading the records in factory status, factory show or the web page"
    - "Writing to GitHub or to the board during factory land --dry-run"
  acceptance:
    - "Each live pass starts with landstate.fetch. After judging, it writes one record with landstate.write_task for every open factory PR of the selected plans that it saw, at the task's candidate head, merged with the fetched record through handoff.carry. Readiness verdicts map onto codes as the Design section's mapping table says:<ul><li>`human` verdicts become risk_high, protected_path, pushed, other_base, hold_cap or fix_cap;</li><li>a PR whose stack below it holds a `you` record becomes blocked, with blocked_by naming that task;</li><li>a running fix becomes fixing;</li><li>`ready` stays ready;</li><li>every other wait becomes waits, with readiness's reason as a sentence.</li></ul>Each record's blocks are handoff.stack_above over the open PRs. Records of tasks in plans that --plan left out are not written"
    - "risk_high and protected_path become `you` only after a lander MERGE at that head. Until then, the PR waits with the reason that the lander reviews it first and a person merges it"
    - "When a PR has merged or closed, its task record is deleted with landstate.delete_task by the pass that sees it"
    - "After writing, the pass calls landstate.sync_comment for each record whose state or reason changed, so the land comment and the `factory: needs you` label follow the record. The pass then caches the fetched-and-written snapshot with landstate.cache"
    - "Each pass writes its instance record with landstate.write_board. The record holds the board id (claims.board_id), host, pid, whether it watches, its poll, start time, the pass's end time, and the trunk's name, head sha and state, with its failed checks as (name, link) pairs (empty links until land-handoffs-t06). Ctrl-C or SIGTERM sets stop_reason to `stopped`. An exception sets it to the exception's type and message, the same text land prints in its `factory land failed:` line, and the record is written before land exits"
    - "A pass on a trunk that is red, running or without checks still writes every open PR's record and its instance record before it returns"
    - "A GitHub or git failure while writing records is printed as one event and never stops the pass or a merge"
    - "With --watch, a needs-you block is printed with the lines handoff.render returns: the first time a task's fetched-or-written record is `you`, whoever wrote it, and again when its code or reason changes. The first line carries the usual timestamp, and the rest are indented beneath it. When a task's record stops being `you`, land prints one line: `TASK_ID: no longer needs you (` followed by its new state, or `merged`, and `)`"
    - "With --watch, while any record is `you`, land prints one reminder line at most every 30 minutes: `still needs you:`, each such task id with how long it has needed you, and then `factory status lists them`"
    - "A one-shot factory land (no --watch) ends with the needs-you blocks of every `you` record of the selected plans, or the line `nothing needs you`"
    - "factory land --dry-run fetches the records but writes nothing. For a PR land would leave to a person, it prints the PR's line with `needs you:` and the reason, then an indented `do:` line with the next step. A PR stacked above one that needs you prints `blocked by TASK_ID`"
    - "New tests/test_land_handoff.py holds the eight tests named in the verification command, built on the fake gh and the live_land fixtures of tests/test_land.py with a local bare origin. The existing land, land-fix, land-rework and lifecycle tests pass, with only assertions on the dry run's human lines changed"
    - "docs/sessions/ has this task's session log entry, as the project rules require"
  verification:
    - "uv run pytest -q tests/test_land_handoff.py::test_a_pass_shares_every_open_pr_and_its_instance tests/test_land_handoff.py::test_a_pass_on_a_red_trunk_still_shares_each_pr tests/test_land_handoff.py::test_a_pr_that_needs_you_gets_one_comment_and_the_label tests/test_land_handoff.py::test_watch_prints_a_block_for_a_record_another_land_wrote tests/test_land_handoff.py::test_prs_stacked_above_one_that_needs_you_are_blocked tests/test_land_handoff.py::test_a_one_shot_pass_ends_with_what_needs_you tests/test_land_handoff.py::test_dry_run_says_what_you_do_and_writes_nothing tests/test_land_handoff.py::test_land_shares_how_it_stopped"
    - "uv run pytest -q tests/test_land.py tests/test_land_fix.py tests/test_land_rework.py tests/test_landstate.py tests/test_dev_lifecycle.py"
  risk: medium

- id: land-handoffs-t04
  goal: "Land's hold and fix caps count across every land instance. The lander's holds and land-started fixes are recorded in the PR's shared record with a leased write before land acts on them. Every land judges caps from the shared counts. A fresh build of the task resets them on GitHub as it resets the board's counts today"
  spec_refs:
    - "docs/plans/land-handoffs.md#design"
    - "docs/architecture.md#fixes"
    - "factory/land.py"
    - "factory/cli.py"
    - "factory/landstate.py"
  depends_on:
    - land-handoffs-t03
  non_goals:
    - "Changing land.max_holds, land.max_fixes, land.fix_parallel or land.fix_max_cost, or what a hold or a fix does"
    - "Stopping two lands from reviewing the same head at the same time; claims already keep two fixes from building one PR"
    - "Counting verdict-less reviews and refused merges (land-handoffs-t06)"
  acceptance:
    - "Before judging, each pass copies each fetched record's counts onto the task's board row: land_holds becomes the number of held heads, and land_fixes becomes the fix count, each the larger of the board's and the record's. land.readiness and Fixes.start read the counts as today"
    - "A lander HOLD adds its head to the record's holds through landstate.write_task before land posts the hold comment or marks the task. A second land's HOLD at the same head doesn't count twice"
    - "Before Fixes.start launches a fix, it adds 1 to the record's fixes through landstate.write_task, inside the update, only while the count read there is below land.max_fixes. When the count read is already at the cap, it starts nothing and the task follows today's fix_cap path. When the write fails, it starts nothing that pass"
    - "A fresh build of the task (the `factory run` path that sets land_holds and land_fixes to 0 today, including --force) deletes the task's shared record with landstate.delete_task before its first agent runs. A failure to delete is printed as a warning and doesn't stop the run"
    - "A task with board counts but no shared record (a PR from before this change) gets a record holding the board's counts on the first pass that sees it"
    - "New tests/test_land_shared_counts.py holds the five tests named in the verification command. They run two land passes with two FACTORY_HOMEs (two boards) against one local bare origin and the fake gh"
    - "docs/sessions/ has this task's session log entry, as the project rules require"
  verification:
    - "uv run pytest -q tests/test_land_shared_counts.py::test_two_boards_share_one_fix_cap tests/test_land_shared_counts.py::test_two_boards_share_one_hold_cap tests/test_land_shared_counts.py::test_a_hold_at_one_head_counts_once tests/test_land_shared_counts.py::test_a_fresh_build_resets_the_shared_counts tests/test_land_shared_counts.py::test_board_counts_seed_a_missing_shared_record"
    - "uv run pytest -q tests/test_land.py tests/test_land_fix.py tests/test_land_rework.py tests/test_land_handoff.py tests/test_claims.py tests/test_dev_lifecycle.py"
  risk: high

- id: land-handoffs-t05
  goal: "With land: configured, the web page reads the board's cache of the shared records. Needs you lists the board-level cases and the PRs whose record is `you`, each with why, the next step, what it blocks and links. PRs land is handling move to a new Landing section. A banner shows each land instance and the trunk. A PR task's page takes its next step from its record"
  spec_refs:
    - "docs/plans/land-handoffs.md#design"
    - "docs/architecture.md#the-web-page"
    - "factory/web/views.py"
    - "factory/landstate.py"
  depends_on:
    - land-handoffs-t02
    - compact-status-t03
  non_goals:
    - "New buttons, actions or POST routes. A Merge button and a Start land button are out of scope"
    - "Calling git or gh from the web server, or writing to the board"
    - "Any change to the page for a project without land: configured. Its Needs you, task pages and tally stay exactly as today"
    - "Changing factory/land.py, factory/cli.py, factory/handoff.py or factory/landstate.py"
  acceptance:
    - "With land: configured, Needs you lists two kinds of rows, in this order:<ul><li>one row per handoff.board_cases entry over the cached instances, with its reason and next step, plus a link to each failed check for trunk_red;</li><li>one row per task whose record in landstate.current is `you`, with its next step, its reason, how long it has needed you, `Blocks` with the blocked task ids when there are any, and an Open pull request link.</li></ul>Tasks that are failed or gone without an open PR keep today's rows"
    - "A task row in Needs you keeps the buttons today's rows have for its status: Run again for failed, conflict, ci_failed and changes_requested, and Put on hold for failed. It also gets Run again when its next step names `factory run TASK_ID`, and no other new button"
    - "Open-PR tasks whose record is not `you` are listed in a new Landing section below Running, each with its record's reason and its PR link. A blocked task reads `Blocked by TASK_ID`, linked to that task's page. A PR task with no current record reads `factory land hasn't judged this head yet`"
    - "A banner under the page heading has:<ul><li>one line per cached instance, giving its host, whether it is running (handoff.running) with how long ago its last pass was, or when it stopped and why;</li><li>the trunk's state at its short sha;</li><li>a line linking the promotion PR, with the number of landed tasks it carries, when an instance records one;</li><li>how long ago the board last fetched the records.</li></ul>Before any fetch, the banner says that no land has shared its state with this board yet"
    - "The heading sentence and the tally's `need you` count the rows in Needs you"
    - "A PR task's page shows the record's reason in its next-step section. For a `you` record, the heading is its next step. The section also lists `Blocks` with linked task ids and links the PR. Without a current record, the page falls back to today's next step"
    - "Every value from a record is HTML-escaped, and only http and https links are rendered as links"
    - "New tests/test_web_land.py holds the six tests named in the verification command, built like tests/test_web.py's boards, with snapshots cached through landstate.cache. tests/test_web.py passes unchanged"
    - "docs/sessions/ has this task's session log entry, as the project rules require"
  verification:
    - "uv run pytest -q tests/test_web_land.py::test_needs_you_lists_the_prs_that_need_you_with_next_step_and_blocks tests/test_web_land.py::test_board_level_cases_come_first_in_needs_you tests/test_web_land.py::test_prs_land_is_handling_are_listed_under_landing tests/test_web_land.py::test_the_banner_shows_each_land_and_the_trunk tests/test_web_land.py::test_a_pr_tasks_page_takes_its_next_step_from_its_record tests/test_web_land.py::test_a_board_without_land_is_unchanged"
    - "uv run pytest -q tests/test_web.py tests/test_landstate.py"
  risk: medium

- id: land-handoffs-t06
  goal: "factory land reports as needs-you the stuck cases it calls waiting today: a reviewer's change request; no lander verdict twice at a head; GitHub refusing a head's merge on two passes in a row; no CI checks for 10 minutes on a PR head or the trunk's head; a failed or vanished run on a PR task. Verdict-less reviews and refusals are counted in the shared record, so every land agrees. A red trunk's record links each failed check and names the commit that turned it red, and each instance records the open promotion PR"
  spec_refs:
    - "docs/plans/land-handoffs.md#design"
    - "docs/architecture.md#readiness-and-human-only-prs"
    - "factory/land.py"
    - "factory/cli.py"
    - "factory/landstate.py"
  depends_on:
    - land-handoffs-t04
  non_goals:
    - "Changing what land does in any of these cases. It keeps retrying a refused merge each pass, keeps waiting for checks, never starts a fix for a reviewer's request, and never reviews a head again after two verdict-less reviews"
    - "Re-running CI, dismissing reviews or posting PR comments beyond the land comment"
    - "Opening, updating or merging the promotion PR outside the factory promote call land already makes after a merge"
  acceptance:
    - "A PR whose task is changes_requested because a reviewer asked for changes (no lander hold) is recorded as review, with the reviewers' logins in the reason and `factory run TASK_ID` in the next step"
    - "Each verdict-less lander review adds 1 to the record's no_verdict for its head through landstate.write_task. A head with 2 there is recorded as no_verdict, and no land reviews that head again, whichever land made the reviews"
    - "A refused merge sets the record's refused to its head, GitHub's message and passes. passes counts the passes in a row that refused that head, whichever land ran them. At 1 the record is waits with the message, and at 2 it is refused. A successful merge or a new head clears it. Land still retries the merge every pass"
    - "A PR head with no CI checks while land.require_checks is on is recorded as waits until its record's since is 10 or more minutes old, then as no_checks. A trunk head with no checks becomes trunk_no_checks in handoff.board_cases on the same rule, from the instance record's trunk_since"
    - "A PR task whose status is failed is recorded as failed, with the first line of its note. A PR task in an active status whose process is gone is recorded as gone, with the pid. Neither starts a fix"
    - "On a red trunk, the instance record's trunk_failed holds each failed check's name and link, taken from the check run's html_url or the status's target_url. trunk_commit says `HEAD is #N (TASK), landed by factory land` when the head commit's subject ends with `(#N)` and the board has a task with that PR number and a land merge run; it says `merged by a person` for a task without one, and otherwise holds the head's short sha and subject. trunk_since is when the trunk first turned red at that head"
    - "Each pass records the open PR from the trunk into land.release, if any, in its instance record as promotion_url, with the number of landed tasks it lists as promotion_tasks. This takes one gh call, and when the call fails the previous values are kept"
    - "New tests/test_land_stuck.py holds the eight tests named in the verification command, built on the fake gh and the land fixtures of tests/test_land.py. The existing land tests pass"
    - "docs/sessions/ has this task's session log entry, as the project rules require"
  verification:
    - "uv run pytest -q tests/test_land_stuck.py::test_a_reviewers_change_request_needs_you tests/test_land_stuck.py::test_no_verdict_twice_needs_you_on_every_board tests/test_land_stuck.py::test_a_merge_refused_twice_needs_you_and_land_keeps_retrying tests/test_land_stuck.py::test_missing_checks_need_you_after_ten_minutes tests/test_land_stuck.py::test_a_failed_or_gone_pr_task_needs_you tests/test_land_stuck.py::test_a_red_trunk_links_its_failed_checks tests/test_land_stuck.py::test_a_red_trunk_names_the_commit_that_turned_it_red tests/test_land_stuck.py::test_land_records_the_open_promotion_pr"
    - "uv run pytest -q tests/test_land.py tests/test_land_fix.py tests/test_land_rework.py tests/test_land_handoff.py tests/test_land_shared_counts.py tests/test_dev_lifecycle.py"
  risk: medium

- id: land-handoffs-t07
  goal: "Every board knows what every land concluded. `factory status --refresh` and the worker's refresh fetch the shared records into the board's cache. With land: configured, factory status starts with a line per land instance and a needs-you section, an open-PR task's line ends with its record's state, factory show prints a task's record, and factory status --json adds each task's record"
  spec_refs:
    - "docs/plans/land-handoffs.md#design"
    - "docs/plans/compact-status.md#design"
    - "factory/cli.py"
    - "factory/observe.py"
    - "factory/landstate.py"
  depends_on:
    - land-handoffs-t06
    - compact-status-t01
  non_goals:
    - "Calling git or gh from factory status without --refresh, or from factory show"
    - "Changing factory top, the web page, or compact-status's rule for which task lines plain factory status lists"
    - "Any change to factory status, show or --json output for a project without land: configured"
  acceptance:
    - "With land: configured, the refresh that factory status --refresh and the worker run calls landstate.fetch once and landstate.cache, after its other reconciliation. A failed fetch is printed as a warning and leaves the cache as it was"
    - "With land: configured, factory status prints after the worker's line (when there is one) one line per cached instance that ran in the last 24 hours. Each reads `land on HOST: watching, last pass Xs ago`, `land on HOST: one pass Xm ago` or `land on HOST: stopped TIME: REASON`, followed by ` · TRUNK STATE at SHA` and ` · fetched Xm ago`. With no cached instance it prints `land: no land has shared its state with this board`"
    - "When anything needs you, the land lines are followed by `needs you:`. Under it comes the lines handoff.render returns for each handoff.board_cases entry, then for each task whose record in landstate.current is `you`, in plan order. Nothing extra is printed when nothing needs you"
    - "A pr_open, conflict, ci_failed or changes_requested task's line ends with its PR URL, ` · ` and its record's state: `needs you: REASON`, `blocked by TASK_ID`, `land: fixing …`, `land: ready` or `land: REASON`. Without a current record, the line is as today"
    - "factory show TASK_ID prints a `## land` section after the task's fields and before its runs when the task has a current record. The section gives the record's state, reason, next step, since, blocks, counts, the board that wrote it and checked_at"
    - "factory status --json adds a `land` object holding the record's fields to each row that has a current record. Rows without one have no `land` key"
    - "New tests/test_status_land.py holds the seven tests named in the verification command, each through main([\"status\", …]) or main([\"show\", …]) on a board whose cache was filled through landstate.cache or by a refresh against a local bare origin"
    - "docs/sessions/ has this task's session log entry, as the project rules require"
  verification:
    - "uv run pytest -q tests/test_status_land.py::test_refresh_caches_every_lands_records tests/test_status_land.py::test_status_starts_with_a_line_per_land tests/test_status_land.py::test_status_lists_what_needs_you_before_the_plans tests/test_status_land.py::test_pr_task_lines_show_their_record tests/test_status_land.py::test_show_prints_the_land_record tests/test_status_land.py::test_json_rows_carry_the_land_record tests/test_status_land.py::test_status_without_land_is_unchanged"
    - "uv run pytest -q tests/test_status.py tests/test_observe.py tests/test_worker_status.py tests/test_pipeline.py tests/test_dev_lifecycle.py"
  risk: low

- id: land-handoffs-t08
  goal: "The docs describe land's shared records: the refs, the land comment and label, each needs-you case with its next step, how every land and board reads them, the shared caps, where the record appears, and how fresh it is. NEXT.md item 32 is marked done"
  spec_refs:
    - "docs/plans/land-handoffs.md#design"
    - "docs/architecture.md#landing-on-the-trunk"
    - "docs/reference.md"
  depends_on:
    - land-handoffs-t05
    - land-handoffs-t07
  non_goals:
    - "Code changes"
    - "Rewriting doc sections that this workstream did not change"
  acceptance:
    - "docs/architecture.md's landing sections describe the following. Readiness and human-only PRs gets a table with one row per needs-you case from the Design catalogue, naming its code and its next step, and says that stacked PRs above one show as blocked by it. A new subsection, Shared land state, covers the refs, their JSON, the leased writes, the land comment and the `factory: needs you` label, and how several lands share the hold and fix caps. Watching and promotion covers the needs-you block, the no-longer line, the 30-minute reminder and the one-shot summary. The web page covers Needs you, Landing and the banner with land: configured"
    - "docs/reference.md's factory land, factory status and factory show rows mention the shared records, the land lines and the `## land` section. Its troubleshooting table has rows for `land on HOST: stopped`, for a PR labelled `factory: needs you`, and for a git host that refuses refs/factory refs"
    - "docs/spec/07-spec.txt's section on board reads and refresh says that the refresh caches land's shared records and that status and the web page read only the cache"
    - "README.md's land section says where to look when land needs you, and that several machines can run factory land against one repository"
    - "The factory-ops skill in .claude/skills/factory-ops/SKILL.md and factory/templates/skills/factory-ops/SKILL.md (kept identical) answers `what does land need from me?` with factory status's needs-you section, the web page's Needs you and the `factory: needs you` label"
    - "NEXT.md's item 32 is marked done with a link to the architecture section, in the style of the other done items"
    - "New test tests/test_templates.py::test_docs_describe_land_handoffs checks that docs/architecture.md names every needs-you and board case code from the catalogue and `refs/factory/land`. It also checks that both skill copies are identical and mention `needs you`, and that NEXT.md's item 32 is marked done"
    - "docs/sessions/ has this task's session log entry, as the project rules require"
  verification:
    - "uv run pytest -q tests/test_templates.py::test_docs_describe_land_handoffs"
    - "uv run pytest -q tests/test_templates.py tests/test_spec_t04.py"
  risk: low

- id: land-handoffs-t09
  goal: "Two factory land instances on two boards share one repository's records on GitHub for at least one day, and a session entry records what each showed"
  spec_refs:
    - "docs/plans/land-handoffs.md#verification"
  depends_on:
    - land-handoffs-t08
  non_goals:
    - "Code changes, except a fix the run shows is needed, which goes through its own task"
  acceptance:
    - "Two boards (two FACTORY_HOMEs, on one machine or two) run factory land --watch against this repository for at least one day"
    - "GitHub accepts the refs/factory/land pushes, and `git ls-remote origin 'refs/factory/land/*'` lists one board ref per instance and one task ref per open factory PR"
    - "A PR that needs a person shows the same reason and next step in both lands' terminals, in factory status on both boards, in factory web, in its land comment and with the `factory: needs human in loop` label. The label is gone within one pass after the PR stops needing a person"
    - "Neither board started more than land.max_fixes fixes for one PR in that time, counted from factory show on both boards"
    - "docs/sessions/ has an entry for land-handoffs-t09 recording the boards, the dates, each needs-you case seen with its PR, the counts on each board, and anything that disagreed"
  verification:
    - "ls docs/sessions | grep -q 'land-handoffs-t09'"
  risk: low
```

Planned test additions:

| Task | New tests |
|---|---|
| t01 | `tests/test_handoff.py`, 6 tests |
| t02 | `tests/test_landstate.py`, 7 tests |
| t03 | `tests/test_land_handoff.py`, 8 tests |
| t04 | `tests/test_land_shared_counts.py`, 5 tests |
| t05 | `tests/test_web_land.py`, 6 tests |
| t06 | `tests/test_land_stuck.py`, 8 tests |
| t07 | `tests/test_status_land.py`, 7 tests |
| t08 | `tests/test_templates.py::test_docs_describe_land_handoffs` |

Each verification command names its new tests, so a filter that selects nothing fails.

Prerequisite for `land-handoffs-t05` — `compact-status-t03` must be merged or have an open PR. Both change the board in `factory/web/views.py`. Keep the collapsed plan cards and search link when adding the land sections.

Prerequisite for `land-handoffs-t07` — `compact-status-t01` must be merged or have an open PR. Both tasks change `cmd_status` and its tests, so t07 builds on top of it.

`land-handoffs-t09` is done by hand. It runs two live land instances against GitHub, which needs network access and real money.

### Risks

1. **GitHub refuses refs outside `refs/heads` and `refs/tags`.** The design needs pushes to `refs/factory/land/*`. **Action:** t02 tests against a local bare origin, and t09 checks GitHub. If a host refuses them, land prints that as one event and keeps landing, and t08 documents it under troubleshooting.
2. **Two lands lose an update to a shared count.** **Action:** every count changes inside `landstate.write_task`'s leased push. A lost lease refetches and reapplies the update, `handoff.carry` never lowers a count, and t02 and t04 race two writers in their tests.
3. **The cache goes stale.** A board only knows what it last fetched. **Action:**
   - Every reader shows when the board last fetched, and each instance's last pass.
   - An instance silent for 3 polls or 10 minutes counts as not running, and `land_not_running` and `land_stopped` are needs-you cases.
   - Records for an old head or a finished task are never shown.
4. **Reporting breaks landing.** t03, t04 and t06 add code to the pass that merges PRs. **Action:** a failed record write is an event, never a stopped pass. The existing land, land-fix, land-rework and lifecycle tests run in each contract's verification. t04 changes when fixes start, so it is `risk: high`, and a person merges it.
5. **Comment noise.** **Action:** a PR gets a land comment only once it needs you, and land edits that comment afterwards, so GitHub sends one notification per PR. The label tracks the state without new comments.
6. **Clashes with compact-status.** Both plans change the web board and `cmd_status`. **Action** — t05 builds on the closed cards in `compact-status-t03` and t07 keeps the row rule in `compact-status-t01`.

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

`evals-t05` blocks three PRs, and only a person can merge it. Only one watch event says so, plus a dry run you'd have to think of running. `factory status` shows `pr_open` with no note, and `factory show evals-t05` prints `note: None`. The web page lists all five open PRs under Needs you, each with "Review and merge pull request #N. Every gate passed. Merging is your approval." Land would merge four of them itself.

Where the information is lost:

- **The human verdicts are terse.** `land.readiness` (`factory/land.py:38-90`) returns `human` with a short fragment: `risk: high`, `changes PATH`, `someone else pushed to it`, `targets BASE, not the trunk TRUNK`, `held N times by the lander` or `fixed N times by factory land`. `_reason` (`factory/land.py:108-115`) prints `TASK: human: FRAGMENT` once, when it changes, with no PR link, next step or stack.
- **Some cases need a person but read as waiting:**
  - A reviewer's change request is reported as `waits: changes_requested: …` (`factory/land.py:47-48`), and land starts no fix for it (`fix_blocker`, `factory/land.py:19-29`).
  - After two verdict-less lander runs at one head, land never reviews that head again and logs a wait (`factory/land.py:593-596`).
  - A refused merge is logged and retried every pass, and nothing says it keeps failing (`factory/land.py:633-638`).
  - A PR head without checks waits forever while `require_checks` is on (`factory/land.py:78-79`).
  - A red trunk names its failed checks, but gives no links and doesn't say which commit broke it (`factory/land.py:520-535`).
- **Nothing is shared.**
  - Land's verdicts live in its process (`reasons` in `_land_live`, `factory/cli.py:718-789`).
  - Its counts are columns on one machine's board: `land_holds` and `land_fixes` (`factory/db.py:60-62`), reset by a fresh build (`factory/cli.py:303`).
  - `_claim_land` (`factory/cli.py:692-715`) allows one land per board, but nothing stops a second board's land. So two machines each start up to `land.max_fixes` fixes for one PR, and each gets its own `land.max_holds`.
  - When land crashed on 2026-12-12 (`factory land failed: PipelineError: git worktree add … already exists`, fixed by #169), its terminal had the only trace.
- **Claims already share state through GitHub.** The [devbox](devbox.md) claims (`factory/claims.py`) put a leased push of a claim commit on the task branch, and a JSON block in the PR body that every board reads in its refresh. This plan uses the same two tools: leased pushes for anything that must not lose an update, and a hidden JSON block in what people read.
- **Readers can't see land.** `factory status` prints a PR task's URL and stack only (`observe.detail`, `factory/observe.py:80-81`). The web page's Needs you doesn't know about land (`_needs_next`, `factory/web/views.py:162-181`) and tells you to merge every `pr_open` task.

## Design

### Terms

- **Needs you:** land can't move the PR, or landing as a whole, until a person acts.
- **Record:** what land last concluded about one open factory PR (a `Handoff`, with its `Counts`), or a land instance's own state (an `Instance`).
- **Blocked:** a PR stacked above one that needs you. It needs nothing itself, but it can't land first.
- **Instance:** one `factory land` process on one board. Several may run against one repository.

### Where things live

```
                         GitHub (origin)
  refs/factory/land/boards/<board>   one per land instance: record.json = Instance   (force-push by its owner)
  refs/factory/land/tasks/<task>     one per open factory PR: record.json = Handoff + Counts  (leased push)
  PR #N: one land comment (hidden <!-- factory-land {...} --> + readable text), label "factory: needs you"
        ▲  write: land passes                         │ read: one git fetch of refs/factory/land/*
        │                                             ▼
  land on box A ── pass ──► judge ──► write_task / write_board / sync_comment ──► cache ──► terminal
  land on box B ── pass ──► (same; leases keep both writers' counts)
  factory status --refresh, the worker's refresh ──► fetch ──► cache (land_tasks, land_instances)
                                                                   │
                                   factory status, factory show, factory web read only the cache
```

A record ref points to a commit with no parent and one file, `record.json`. The commit is made with `git hash-object`, `git mktree` and `git commit-tree`, so no branch, working tree or index is touched. GitHub does not show these refs in its interface, and they are hidden from branch lists and branch protection.

### Leased writes

```
write_task(task, update):
  old_sha, old = fetched ref and record (or none)
  new = carry(old, update(old))          # counts never go down; since kept for the same case
  if new == old (ignoring checked_at): return old
  push --force-with-lease=refs/factory/land/tasks/<task>:<old_sha or empty> <commit(new)>:<ref>
  on a lost lease: fetch, retry (3 tries), then LandStateError
```

Counts change only inside `update`, so two lands holding or fixing one PR at once both count. The fix cap check is inside `update` too, so a fix starts only when its increment wins the lease.

### Catalogue

`#N` is the PR number and `HEAD` the first 12 characters of a sha. The wording is the contract: t01 encodes it, and the others reuse it.

| Code | State | When | Reason | Next step |
|---|---|---|---|---|
| `risk_high` | you | readiness `human` (`risk: high`) and a lander MERGE at this head | Its contract is risk: high, so land never merges it. The lander passed HEAD. | Review #N and merge it on GitHub, or close it. |
| `protected_path` | you | readiness `human` (`changes PATH`) and a lander MERGE at this head | It changes PATH, and land never merges changes to .factory/, .github/ or guidance files. The lander passed HEAD. | Review #N and merge it on GitHub, or close it. |
| `pushed` | you | readiness `human` (`someone else pushed to it`) | Its head HEAD isn't the factory's candidate: someone pushed to it, and land merges only heads it reviewed. | Merge or close #N yourself, or `factory run TASK --force` to rebuild it (that replaces the pushed commits). |
| `other_base` | you | readiness `human` (`targets BASE …`) | It targets BASE, not TRUNK. | Change #N's base to TRUNK on GitHub, or merge it yourself. |
| `hold_cap` | you | readiness `human` (`held N times …`) | The lander held it COUNT times (land.max_holds is LIMIT). | Read the last hold with `factory show TASK --role land --step review`, then merge or close #N, or `factory run TASK --force`. |
| `fix_cap` | you | readiness `human` (`fixed N times …`) | Land started COUNT fixes for BLOCKER (land.max_fixes is LIMIT), and it is still blocked. | Fix it on factory/TASK by hand, run `factory run TASK`, or rebuild with `factory run TASK --force`. |
| `review` | you | `changes_requested` with no lander hold (t06) | LOGINS requested changes. | Run `factory run TASK` to address the review, or answer it on #N. |
| `no_verdict` | you | two verdict-less lander reviews at this head, on any board (t06) | The lander gave no verdict twice at HEAD, so land won't review this head again. | Read `factory show TASK --role land --step review`, then merge #N yourself or `factory run TASK --force` for a new head. |
| `refused` | you | GitHub refused this head's merge on two passes in a row (t06) | GitHub refused to merge HEAD twice: MESSAGE | Check #N and TRUNK's branch protection on GitHub, and merge it yourself once GitHub allows it. |
| `no_checks` | you | no checks on the head for 10 minutes, `require_checks` on (t06) | No CI checks have appeared on HEAD in MINUTES minutes, and land.require_checks is on. | Make CI run on pull requests into TRUNK, or re-run CI on #N. |
| `failed` | you | an open-PR task whose status is `failed` (t06) | Its last factory run failed: NOTE | Read `factory show TASK`, then run `factory run TASK`. |
| `gone` | you | an open-PR task in an active status whose pid is dead (t06) | Its factory run (pid PID) is gone. | Run `factory status --refresh`, then `factory run TASK`. |
| `blocked` | blocked | a PR below it in its stack has a `you` record | Stacked on BLOCKER, which needs you. | — |
| `fixing` | fixing | a land-started fix is running (its claim is on the PR) | Land is fixing BLOCKER (fix COUNT of LIMIT). | — |
| `waits` | waits | any other wait, including the first refusal and checks missing for under 10 minutes | Readiness's reason as a sentence, such as "CI is running (2 of 5 checks pending)." | — |
| `ready` | ready | readiness `ready` | Ready: land reviews and merges it on its next pass while TRUNK is green. | — |

Board-level cases, from `handoff.board_cases` over every instance's record:

| Code | When | Reason | Next step |
|---|---|---|---|
| `trunk_red` | the newest running instance saw the trunk red | TRUNK is red at HEAD: CHECKS failed. COMMIT | Fix TRUNK, or re-run the failed checks if they are flaky. Land merges nothing until TRUNK is green. |
| `trunk_no_checks` | no checks on the trunk's head for 10 minutes | TRUNK's head HEAD has had no checks for MINUTES minutes. | Make CI run on pushes to TRUNK. |
| `land_stopped` | an instance stopped on an error in the last 24 hours | factory land on HOST stopped at TIME: ERROR | Start it again with `factory land --watch` on HOST. |
| `land_not_running` | no instance is running, and factory PRs are open | No factory land is running, and COUNT factory PRs are open. | Start `factory land --watch`. |

For a red trunk, COMMIT is one of `HEAD is #N (TASK), landed by factory land`, `HEAD is #N (TASK), merged by a person` or `HEAD is "SUBJECT"`.

### The terminal block and the PR comment

```
2026-12-14T12:00:00 NEEDS YOU evals-t05 https://github.com/PaddyMc/software-factory/pull/158
    why:    It changes .github/workflows/ci.yml, and land never merges changes to .factory/, .github/ or guidance files. The lander passed f91eafe4dfa0.
    do:     Review #158 and merge it on GitHub, or close it.
    blocks: evals-t06, evals-t07, evals-t08
2026-12-14T12:40:00 still needs you: evals-t05 (40m): factory status lists them
2026-12-14T13:02:00 evals-t05: no longer needs you (merged)
```

The land comment on #158 has the same why, do and blocks under the heading **factory land: needs you**, after its hidden `<!-- factory-land {...} -->` first line. When the PR stops needing you, land edits the heading to **factory land: no longer needs you** and removes the label.

### The web page with `land:`

```
┌ 1 task needs you. 1 is running.                                        [tally]
│ land on devbox: watching, last pass 40s ago · land on laptop: stopped 08:59: PipelineError: …
│ dev green at 7d303ab · fetched 40s ago · Promotion PR #N (dev → main) carries 6 landed tasks
├ Needs you 2
│ ● factory land on laptop stopped at 08:59: PipelineError: …  Start it again with `factory land --watch` on laptop.
│ ● evals-t05   Review #158 and merge it on GitHub, or close it.
│               It changes .github/workflows/ci.yml, … The lander passed f91eafe4dfa0.
│               Blocks evals-t06, evals-t07, evals-t08 · needs you for 2h      [Open pull request]
├ Running 1
├ Landing 6
│ ◆ evals-t06   Blocked by evals-t05                                          [Open pull request]
│ ◆ devbox-t11  CI is running (2 of 5 checks pending).                        [Open pull request]
└ Plans …
```

## Files Changed

| File | Change |
|---|---|
| `factory/handoff.py` | New: the catalogue, `describe`, the records, `carry`, `running`, `board_cases`, `stack_above`, `render`, `comment_body` (t01) |
| `factory/landstate.py` | New: fetch, leased `write_task`, `delete_task`, `write_board`, `sync_comment` (comment and label), `cache`, `cached`, `current` (t02) |
| `factory/db.py` | The `land_tasks` and `land_instances` cache tables (t02) |
| `tests/conftest.py` | The fake gh lists comments with ids, edits them, and adds, removes and creates labels (t02) |
| `factory/land.py` | Map verdicts to codes and share them (t03), count holds and fixes in the shared record (t04), the extra stuck cases with the red trunk's links and commit (t06) |
| `factory/cli.py` | Land's instance record, blocks, reminder, summary and dry-run wording (t03); the fresh build's reset (t04); the promotion lookup (t06); the refresh's fetch, the status land lines and needs-you section, task line suffix, `show`'s `## land` and `--json` (t07) |
| `factory/observe.py` | The open-PR task line's suffix (t07) |
| `factory/web/views.py`, `factory/web/static/*` | Needs you, Landing, the banner and the task page with `land:` (t05) |
| `tests/test_handoff.py`, `tests/test_landstate.py`, `tests/test_land_handoff.py`, `tests/test_land_shared_counts.py`, `tests/test_web_land.py`, `tests/test_land_stuck.py`, `tests/test_status_land.py` | New tests (t01–t07) |
| `tests/test_land.py` | Only assertions on the dry run's human lines (t03) |
| `README.md`, `docs/architecture.md`, `docs/reference.md`, `docs/spec/07-spec.txt`, both `factory-ops` skill copies, `NEXT.md`, `tests/test_templates.py` | Docs and their test (t08) |
| `docs/sessions/*-land-handoffs-t09.md` | The two-instance run (t09) |

## Test Plan

### Unit tests

- `test_handoff.py` (t01): each code's wording and next-step commands; JSON round trips; `carry`; `board_cases` over running, stale and stopped instances; `stack_above`; the block and the comment.
- `test_landstate.py` (t02): one fetch reads every record; two racing writers both keep their counts; an unchanged record isn't pushed; a leased delete; one comment edited in place; the label follows the state; the cache through a read-only board.
- `test_web_land.py` (t05): Needs you and Landing from a cached snapshot, board-level rows first, the banner, a PR task's page, and an unchanged page without `land:`.
- `test_status_land.py` (t07): the refresh's fetch and cache, the land lines, the needs-you section, task line suffixes, `show`'s `## land`, `--json`, and unchanged output without `land:`.

### End-to-end tests

- `test_land_handoff.py` (t03) runs `factory land` through `main` with a local bare origin, the fake gh and a scripted lander, as `tests/test_land.py` does. It covers:
  - shared records and the instance record, including on a red trunk;
  - one comment and the label for a PR that needs you;
  - a block printed for a record another land wrote;
  - blocked stacks;
  - the one-shot summary;
  - the dry run's `do:` line with no writes;
  - how land stopped.
- `test_land_shared_counts.py` (t04) runs two boards (two `FACTORY_HOME`s) against one origin. Their fix and hold caps are shared, one head's hold counts once, a fresh build resets the counts, and board counts seed a missing record.
- `test_land_stuck.py` (t06) covers a reviewer's request, verdict-less reviews counted across boards, a merge refused twice while land retries, missing checks past 10 minutes, a failed or gone PR task, a red trunk's links and its commit, and the promotion PR.
- `tests/test_dev_lifecycle.py` keeps passing through t03, t04 and t06. Its human-only PR (`demo-t04`, risk high) exercises `risk_high` end to end.

## Verification

- Each contract's commands, then `uv run pytest -q` for the whole suite.
- After t06 merges, on this repository, `factory land --watch` prints a needs-you block for a human-only PR such as `evals-t05`, and for nothing land can move itself. The PR gets one land comment and the `factory: needs you` label.
- After t05 and t07 merge, `factory status --refresh` and `factory web` on a second board show the same cases as the board running land.
- t09 runs two land instances for a day and records the results.

## Cross-Workstream Coordination

- **Depends on:**
  - [land](land.md) and [land-fix](land-fix.md) (shipped): readiness, the lander, holds, fixes and their caps.
  - [devbox](devbox.md) (shipped): `claims.board_id`, the leased-push pattern of `factory/claims.py`, and the refresh the worker runs.
  - [compact-status](compact-status.md) supplies the board layout for `land-handoffs-t05` through `compact-status-t03` and the terminal row rule for `land-handoffs-t07` through `compact-status-t01`.
- **Required by:** [polish](polish.md) (planned 2026-12-29), which shows this plan's records in one Needs you list for the terminal and the web page, and replaces the land banner with a light. [tag-gate](tag-gate.md) can read `landstate` to say why a gate run got stuck, but doesn't need it.
- **Shares files with:** [devbox](devbox.md)'s later tasks and [steer](steer.md) `steer-t01` also change `factory/cli.py`, in other functions. The factory's conflict rework handles a clash.

## Notes / Out of Scope

- **New channels:** @-mentions, email and desktop notifications stay out (locked decision). The shared records are where another channel would read from.
- **New web actions:** a Merge button (the click as approval) and a Start land button are left out. Merging stays on GitHub.
- **Two lands reviewing one head:** two instances can both review the same head and both pay for it. Claims already stop two fixes from building one PR. Sharing "reviewing now" through the task record would stop the double review, and is a follow-up.
- **`factory top`:** it keeps its view. Showing the needs-you section there is a small follow-up that can reuse `handoff.render`.
- **Retired boards:** a board ref whose instance stopped more than 24 hours ago is ignored by readers but stays on GitHub. Deleting old ones is a follow-up.
