# Compact status and searchable plans

**Status** · Planned (2026-12-14) · [Roadmap item 30](../../NEXT.md#30-compact-status-and-searchable-plans)

## Plan at a Glance

On this project's board, 18 tasks were running, ready to start or waiting for review. `factory status` printed all 167. The web board repeats active tasks under their plans, and the Plans page mixes finished projects with work you can still pick up.

The goal is to see what needs attention quickly and find a plan even if you only remember a task ID.

1. Keep a summary for each unfinished plan in the terminal. Use `factory status -v` for the full list.
2. Search Plans by name, title, file path or task ID. Keep drafts and unfinished work in view. Group finished plans under one heading. Search shows matching finished plans immediately.
3. Start each plan card on the board closed. Keep progress, cost and actions visible. Open it once to see every task.

The live terminal dashboard, individual plan pages and rules for running work stay the same. Search skips long descriptions and examples.

**First task** — `compact-status-t01` delivers the shorter terminal listing while the web changes are reviewed.

> **Reading guide** — [Execution Plan](#execution-plan) covers the order of work. [Task Contracts](#task-contracts) gives the checks for each change. [Design](#design) shows what the operator sees.

## Execution Plan

### Locked Decisions

| Decision | Choice |
|---|---|
| Terminal default | Show work in progress, claims, problems and ready tasks. Keep full counts and a single line of finished plan names. |
| Full output | `-v` or `--verbose` lists everything. A named plan and `--json` still include every selected task. |
| Web board | Start every plan card closed. One click reveals all its tasks. Needs you and Running stay visible as today. |
| Search | Match plan names, titles, relative paths and task IDs defined in the checkout. Submit one search on the Plans page. |
| Finished work | Fold finished plans together when browsing. Show all matches directly when searching. Keep drafts and changed plans visible. |

### Milestones

| # | Outcome | Exit criteria | Parallelizable with |
|---|---|---|---|
| M1 | Scan the terminal board | Mixed, all-finished and waiting-only boards have correct counts. Verbose output matches the original and claims remain visible. | — |
| M2 | Find a plan on the web | A task ID finds a finished plan directly. Clearing restores the list, including drafts. | — |
| M3 | Scan the web board | Every card starts closed with its actions visible. Opening it reveals the full task list and stays open across refresh. | — |

**Sequence** — M1 → M2 → M3. The first two tasks update the command reference. The web tasks share the stylesheet and web tests. Each change includes its own documentation and tests.

### Task Contracts

| Milestone | Task ID | Coverage |
|---|---|---|
| M1 | `compact-status-t01` | Terminal output, help, status regressions, operator docs and spec |
| M2 | `compact-status-t02` | Plans search, finished group, narrow layout, request tests, mockup and reference |
| M3 | `compact-status-t03` | Closed board cards, link to search, board tests, mockup and operator docs |

```yaml
- id: compact-status-t01
  goal: "Make plain factory status show unfinished plans and the tasks that need attention. Keep a full listing with -v, --verbose or a plan name."
  spec_refs:
    - "docs/plans/compact-status.md#terminal-output"
    - "docs/spec/07-spec.txt"
    - "factory/cli.py"
    - "factory/observe.py"
    - "factory/db.py"
  depends_on: []
  non_goals:
    - "Changes to factory top, the web, JSON fields, readiness, scheduling, claim handling or what --refresh reconciles"
    - "New formatting of existing worker, plan or task lines, clearing notes, paging, colour or new dependencies"
  acceptance:
    - "Add -v/--verbose to status in factory/cli.py. With either flag, print the previous full listing including the worker line when present, every plan summary and every task, with no done or hidden line. A plan name or path always gets that full listing for the selected plan, even when finished."
    - "For plain status, keep the worker line first when present. In name order print each unfinished plan's unchanged summary over all its tasks, even if none of its task lines qualify. Keep the existing dependency order and task line format."
    - "Use one rule in factory/observe.py to list DEAD rows, all factory.db.ACTIVE states, pr_open, conflict, ci_failed, changes_requested, failed, and queued rows with a recorded claim or db.ready(id). Keep live and silent claim details even with unmet dependencies. Never let a readiness check expose a merged or abandoned row."
    - "Group plans containing only merged or abandoned tasks into one trailing done line in name order. Count every omitted task once, including finished plans, in the final hidden line. Use the exact wording, singulars and omission rules in Terminal output."
    - "Preserve the empty board and unknown plan messages. With or without -v, --json returns the same complete selected rows with no text lines. --refresh still reconciles the whole board before display filtering."
    - "Add the four named CLI tests in tests/test_status.py. Change only the two calls that need hidden rows to use -v in tests/test_pipeline.py::test_sync_loads_backlog_with_readiness and tests/test_dev_lifecycle.py::test_a_plan_reaches_the_release_branch_through_dev. Keep their assertions."
    - "Document the compact default, claims, -v/--verbose and full named plans in README.md, docs/reference.md, docs/spec/07-spec.txt (command table and section 4) and the identical .claude/skills/factory-ops/SKILL.md and factory/templates/skills/factory-ops/SKILL.md copies."
    - "Add docs/sessions/YYYY-MM-DD-compact-status-t01.md using the execution date."
  verification:
    - "uv run pytest -q tests/test_status.py::test_plain_status_lists_only_tasks_that_need_attention tests/test_status.py::test_finished_plans_share_one_done_line tests/test_status.py::test_verbose_status_lists_every_task tests/test_status.py::test_a_named_plan_and_json_list_every_task"
    - "uv run pytest -q tests/test_pipeline.py::test_sync_loads_backlog_with_readiness tests/test_dev_lifecycle.py::test_a_plan_reaches_the_release_branch_through_dev tests/test_claims_refresh.py::test_readiness_names_the_board_holding_a_claim"
    - "uv run pytest -q tests/test_observe.py tests/test_worker_status.py tests/test_templates.py tests/test_spec_t04.py"
  risk: low

- id: compact-status-t02
  goal: "Make /plans searchable by name, title, relative path or task ID. Fold finished plans while browsing and reveal every match while searching."
  spec_refs:
    - "docs/plans/compact-status.md#finding-a-plan"
    - "docs/spec/07-spec.txt"
    - "factory/web/server.py"
    - "factory/web/plans.py"
    - "factory/web/static/app.js"
    - "docs/design/webui/plans.html"
  depends_on: [compact-status-t01]
  non_goals:
    - "Searching goals, plan prose, YAML text or the board's old contracts. No ranking, filters, search index, new dependencies or JavaScript changes."
    - "Changing the board, individual plans, ambiguous-name handling, discovery rules, sync behaviour, database or action routes"
  acceptance:
    - "Use the existing /plans route in factory/web/server.py and plans_page in factory/web/plans.py. Provide a visible Search plans label, search input named q, field hint and submit button in a GET form that works without JavaScript. Show Clear linking to /plans for an active query."
    - "Trim the first q value. Match a nonempty query as a case-insensitive literal substring of a discovered document's file stem, title, repository-relative path or any parsed task ID it defines. Render each matching document once, ordered by name then path, with no collapsed results. An ID-only hit shows the first matching ID in file order as a link to that task's existing anchor in the plan."
    - "For absent or blank q, show the ordinary list in name then path order followed by one closed, counted Finished group with a stable details ID, omitted when empty. Only fold a valid plan with contracts and matching, nonempty board rows all merged or abandoned. Keep waiting-only, unloaded, changed, invalid and prose-only documents visible. Match board rows by relative path."
    - "Keep the whole-checkout totals, status strips with text alternatives, counts, costs, paths, plan links and Load plans. For a query, give the number of matching documents out of the total. Show No matching plans and Clear for zero hits on a nonempty checkout. Preserve No plans yet and the configured globs when no documents exist."
    - "Use the cached checkout documents and group the read-only board rows once per request. Escape query and result text, URL-encode link components and keep the submitted query in the input, live refresh URL and Load plans return path. Search itself starts no job. Keep existing two-second refresh and focus protection."
    - "Tighten row spacing and let paths, titles, counts and search controls wrap without clipping or sideways scrolling at 360 and 1280 CSS pixels. Scope changes in factory/web/static/app.css to the Plans page. Update docs/design/webui/plans.html and the /plans row in docs/reference.md."
    - "Add the four named request tests in tests/test_web.py using App.handle. Keep the existing plan page, cache, readiness and escaping tests passing."
    - "Add docs/sessions/YYYY-MM-DD-compact-status-t02.md using the execution date."
  verification:
    - "uv run pytest -q tests/test_web.py::test_plans_search_matches_metadata_and_defined_task_ids tests/test_web.py::test_plans_fold_only_finished_synced_documents tests/test_web.py::test_plans_search_reveals_finished_matches_and_clears tests/test_web.py::test_plans_search_escapes_and_keeps_the_query"
    - "uv run pytest -q tests/test_web.py tests/test_web_markdown.py tests/test_templates.py::test_the_docs_describe_the_plan_pages"
  risk: medium

- id: compact-status-t03
  goal: "Start every plan card on the web board closed, with progress and actions visible. Open one card to inspect all its tasks or follow Search plans to /plans."
  spec_refs:
    - "docs/plans/compact-status.md#board-cards"
    - "docs/spec/07-spec.txt"
    - "factory/web/views.py"
    - "factory/web/static/app.js"
    - "docs/design/webui/board.html"
  depends_on: [compact-status-t02]
  non_goals:
    - "Changes to Needs you, Running, worker information, landing decisions, tally, ordering, task eligibility, individual pages or terminal output"
    - "Filtering task rows, adding a second search box, new actions, settings, storage, JavaScript changes or new dependencies"
  acceptance:
    - "In factory/web/views.py render every plan on / as a closed native details element on first load, including plans with running, PR or failed tasks. Keep live plans first, the existing finished group and stable plan and group IDs. Add a Search plans link to /plans in the Plans heading."
    - "The summary keeps the plan name, one square per task, accessible counts, cost, Read the plan when available and Run plan only when already eligible. A single toggle exposes every task in dependency order with its existing details and task link. Preserve the existing live refresh restoration of open and closed cards."
    - "In factory/web/static/app.css give board summaries a visible open or closed indicator and keyboard focus. Let counts and actions wrap at narrow widths. At 360 and 1280 CSS pixels no summary text or action overlaps or clips. Match docs/design/webui/board.html to the new defaults and link."
    - "In tests/test_web.py add the two named request tests and update only the open-state expectation and matching selector in test_plans_show_one_square_per_task_and_finished_plans_collapse. Retain all checks of order, status, counts, cost, actions and finished grouping."
    - "Document the board toggle and search link in docs/reference.md and both web views in docs/architecture.md. Update the factory web line in .claude/skills/factory-ops/SKILL.md and factory/templates/skills/factory-ops/SKILL.md identically. Mark NEXT.md item 30 done with a link to the web and status reference."
    - "Add docs/sessions/YYYY-MM-DD-compact-status-t03.md using the execution date."
  verification:
    - "uv run pytest -q tests/test_web.py::test_board_starts_every_plan_closed_with_all_task_links tests/test_web.py::test_board_keeps_plan_actions_and_links_to_search"
    - "uv run pytest -q tests/test_web.py tests/test_worker_status.py tests/test_templates.py"
  risk: low
```

Each task's first verification command names its new tests. The [Test Plan](#test-plan) maps all ten planned additions to their tasks. Zero matches fail verification.

### Risks

1. **Important work disappears.** **Action** — Test a claimed task with an unmet dependency, a dead process and a plan with only waiting tasks. Compare summary counts with the full listing.
2. **A draft looks finished.** **Action** — Compare the checkout's contracts with the board before folding. A changed or invalid document stays visible even if every old task merged.
3. **Live refresh undoes a choice.** **Action** — Keep the query in the URL and preserve stable IDs on native disclosures. Check focus while typing and the open state after two polls.
4. **Compact rows hide actions.** **Action** — Wrap counts and controls on a narrow screen. Check keyboard navigation and long paths against the updated mockups.

## Background and Evidence

A read-only snapshot of this project's board on 2026-12-14 had 31 plans and 167 tasks. Fourteen finished plans accounted for 81 tasks. The rule below would reduce the listing from 198 lines to 37 before terminal wrapping, with 17 summaries, 18 task lines and two closing lines. Tests use small fixtures.

- `factory/cli.py:978-996` prints every row after plan selection. `factory/observe.py:37-41,66-107` supplies liveness, claim details and totals. `DB.ready` checks dependencies alone (`factory/db.py:147-149`), so a merged task can pass that check.
- `factory/web/plans.py:30-61,306-348` already caches titles and parsed contracts, then lists every document. On these 31 plans, the word `status` matched one plan by the chosen fields and 30 by full text. On a 390-pixel viewport, five rows truncated their status counts.
- `factory/web/views.py:276-297,611-650` renders running and attention rows and opens the corresponding plans. The board already has all the tasks inside each card. `factory/web/static/app.js:114-164` saves disclosures by ID, skips refresh during editing and fetches the current URL.

## Design

### Terminal output

Keep the existing worker, summary and task formats. A plan with any work left always gets a summary, even if its only task is waiting. The summary and the glyph for each task still describe the entire plan.

| Row | Plain status | Verbose or named plan |
|---|---|---|
| Dead process, active run, open PR, conflict, failed CI, requested changes or failure | Listed | Listed |
| Queued and claimed by another board, including a silent claim | Listed with the claim detail | Listed |
| Queued and ready, including work that can build on an open PR | Listed | Listed |
| Other queued tasks, merged tasks and tasks on hold (`abandoned`) | Counted only | Listed |

Only check readiness for queued tasks. Use `observe.liveness` before dropping a waiting row. Keep the existing selection by name or path and the early JSON return in `cmd_status`.

For example, one waiting task and two finished plans with three tasks between them give this ending.

```text
wiki  ·  0/1 merged · 1 waiting
done: bench, webui (2 plans)
4 tasks hidden (merged, held or waiting): factory status -v lists every task
```

Omit the `done:` line if there are no finished plans. Omit the last line if all tasks were listed. Use `(1 plan)` and `1 task hidden` for singular counts. Finished plans have no separate summary in this view.

### Finding a plan

Use the existing GET route and query helpers in `factory/web/server.py:92-99,339-349`. A submitted search such as `/plans?q=devbox-t10` works from a bookmark, with the Back button and with scripts disabled.

```text
Search plans   [ devbox-t10                  ] [ Search ]  Clear
Name, title, path or task ID
1 of 31 plans
devbox         …  Matching task devbox-t10      11 of 11 merged
```

- **Browse.** Keep the total and work-left counts for all documents. Group board rows by repository-relative path once per request. Put a document in the closed finished group only when it has parsed tasks, has board rows, has no differences according to `_drift` (`factory/web/plans.py:116-123`) and every row is merged or held. Use the existing status or unloaded text for other rows. A plan file stays discoverable even when its contracts cannot load.
- **Search.** Compare the trimmed, case-folded query with each field separately. Use the parsed task IDs from the file, so a dependency mentioned by another plan does not pull that plan into the results. List each document once, breaking name ties by path. If only IDs matched, link the first matching ID to `/plans/NAME#task-ID`, which also works before sync. No matches still leaves the query editable and Clear available.
- **Refresh.** Use the current URL for polling. Build the Load plans return path from the fixed local `/plans` route and the encoded query alone. Leave the existing form token, job handling and local return-path checks intact. Clear returns to `/plans`.
- **Layout.** Keep the plan name prominent and the path secondary. Reduce the current row padding and let counts take a separate line on small screens. Keep the full label, progress and spend readable without hovering.

### Board cards

The board answers “what is happening?” and the Plans page answers “where is that plan?” Put one **Search plans** link beside the board's Plans heading. Keep the native summary controls, a visible disclosure indicator, the `plan-NAME` targets and the outer `finished` group. A closed card still exposes **Read the plan** and **Run plan** when available. Opening it reveals the full list, including dependency and claim details. Retain the current order within each group.

## Files Changed

| Task | Files and purpose |
|---|---|
| t01 | `factory/cli.py` and `factory/observe.py` for output. New `tests/test_status.py` plus `tests/test_pipeline.py` and `tests/test_dev_lifecycle.py` for full listings. `README.md`, `docs/spec/07-spec.txt`, the reference and both factory-ops copies for instructions. |
| t02 | `factory/web/server.py` and `factory/web/plans.py` for search and grouping. `docs/design/webui/plans.html` for the mockup. |
| t03 | `factory/web/views.py` and `docs/design/webui/board.html` for the board. `docs/architecture.md`, both factory-ops copies and `NEXT.md` for the shipped behaviour. |
| t02 and t03 | `factory/web/static/app.css` and `tests/test_web.py` for the respective page's layout and requests. |
| Each task | Its own section of `docs/reference.md` and a dated entry under `docs/sessions/`. |

## Test Plan

### Unit tests

Use small boards from `tests/conftest.py` and `tests/test_web.py`. Use a task whose ID differs from the plan name so the search test can prove what matched.

| Task | Planned test | Assertion |
|---|---|---|
| t01 | `test_plain_status_lists_only_tasks_that_need_attention` | Compare full counts and selected lines across active, dead, PR, failed, ready, claimed but blocked, waiting, merged and held rows. Include a merged task with a merged dependency. |
| t01 | `test_finished_plans_share_one_done_line` | Exercise mixed, all-finished and waiting-only boards, hidden totals, singulars and no omissions. |
| t01 | `test_verbose_status_lists_every_task` | Both flag spellings reproduce the previous full listing, with no footer. |
| t01 | `test_a_named_plan_and_json_list_every_task` | Name, path, finished plans, empty and missing cases, JSON parity and refresh before filtering. |
| t02 | `test_plans_search_matches_metadata_and_defined_task_ids` | Distinguish each field, case, whitespace, literal punctuation, repeated hits, goal-only text and cross-references. Follow the ID link. |
| t02 | `test_plans_fold_only_finished_synced_documents` | Include merged and held work, a changed finished file, waiting work, an unloaded draft, a parse error and prose. Check order, count and the absent empty fold. |
| t02 | `test_plans_search_reveals_finished_matches_and_clears` | Find a finished match directly, show result counts, clear, and distinguish zero matches from zero files. |
| t02 | `test_plans_search_escapes_and_keeps_the_query` | Submit quotes, markup and URL punctuation. Verify escaped output, repeat the GET and check the sync return URL with the recording launcher. Only the explicit POST starts a job. |
| t03 | `test_board_starts_every_plan_closed_with_all_task_links` | Check live, idle and finished cards, order, stable IDs, task links and unchanged Needs you and Running sections. |
| t03 | `test_board_keeps_plan_actions_and_links_to_search` | Check summary counts, cost, eligible and ineligible actions, missing plan files and the link to Plans. |

### End-to-end tests

All new checks go through `main(["status", ...])` or `App.handle` with checkout files and a local test board. The existing scripted lifecycle and claim tests exercise real CLI paths. This project has no separate end-to-end gate.

## Verification

Run the contract commands offline, then the configured `uv run pytest -q` gate. The strict flow writes the named tests before the build. Include the changes to existing assertions in that test step so the builder can leave the tests intact.

For a browser check, use a mixed board at 360 and 1280 pixels. Find a finished plan by task ID, follow the link, go back and clear. Try an unmatched query. Type through two refreshes, then submit and check the results after two more. Use Tab and Enter to open a live card and the finished group, wait for refresh and check that both stay open. Check that long names, counts and actions fit. Repeat a search and open a card with JavaScript disabled.

## Cross-Workstream Coordination

- **Depends on shipped work.** [devbox](devbox.md) `devbox-t10` supplies claim details. [plan-pages](plan-pages.md) `plan-pages-t02` and `plan-pages-t03` supply the index, plan links and task anchors. [webui](webui.md) `webui-t03`, `webui-t06` and `webui-t07` supply the cards, live refresh and actions. No unshipped work blocks t01.
- **Required by [land-handoffs](land-handoffs.md).** `land-handoffs-t07` builds on `compact-status-t01` for `cmd_status`. `land-handoffs-t05` builds on `compact-status-t03` in the same board renderer. That plan owns the Needs you and Landing sections.
- **Required by [polish](polish.md).** `polish-t03` and `polish-t04` replace the terminal listing from `compact-status-t01`, `polish-t07` the board cards from `compact-status-t03`, and `polish-t09` restyles the search from `compact-status-t02`.

## Notes / Out of Scope

Leave `factory top`, refresh semantics, the JSON format, the plan reader and the rules for starting work alone. Defer full-text search, saved views, status filters and editing from the browser. The existing checkout cache and native controls are enough for this list.
