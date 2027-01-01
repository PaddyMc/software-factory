# Plan: A finished look for the terminal and the web page

**Status:** Planned (2026-12-29). Workstream scoped; awaiting kickoff.

## Plan at a Glance

**Problem:** `factory status` and `factory web` hold the right facts and are hard to read. One stopped landing fills half the terminal with a raw git error, twice. The web page repeats the same numbers in several places, and the two disagree about what needs you.

**Goal:** When this workstream is complete, you can glance at the terminal or the web page and know what needs you, why, and the command that fixes it. Both show the same list, in the same order.

**In scope:** `factory status`, `factory top`, every page of `factory web`, and the docs that describe them.

**Out of scope:** what the factory does, what `factory status --json` prints, the pull request comments, a light theme, and any new page or chart.

**Approach:**
1. Work out what needs you in one place, for both the terminal and the web.
2. Give `factory status` and `factory top` one calm layout.
3. Redraw the web pages one at a time from finished mockups, cutting what repeats.
4. Remove the old look and update the docs.

**First task:** `polish-t01`: the shared answer to "what needs you, what is running, what is next". Everything else displays it.

> **Reading guide:** Start here for the purpose and scope. Open the [mockups](../design/webui/README.md) to see the result. Read **Execution Plan** for sequencing and review boundaries, **Task Contracts** for factory-executable work, and **Design** plus the remaining sections for implementation detail.

---

## Execution Plan

### Locked Decisions

| Decision | Choice |
|---|---|
| Look | **Refine the dark look.** Same palette and typefaces as today, one serif sentence per page, softer dividers. An error is one sentence, with its full text one click away. No light theme. |
| What goes | **Two pages in the navigation, Board and Plans.** The counts row, the land banner and the worker line become three small lights in the header. Activity becomes "Commands you ran" in the `•••` menu, without the merged log. The Board lists open plans only. A task page starts with its contract and log folded. |
| Terminal | **`factory status` and `factory top` share one view and one renderer.** What needs you comes first, with the command to run, then running, landing, next and one line per open plan. `factory top` is the same view, live, plus what each agent is doing. |

### Milestones

| # | Outcome | Exit criteria | Parallelizable with |
|---|---|---|---|
| **M1** | One answer to "what needs you" | `tests/test_board.py` passes: a stopped landing is one entry, and a failed task without a pull request is on the list | — |
| **M2** | `factory status` and `factory top` in the new layout | `tests/test_terminal.py`, `tests/test_status_view.py`, `tests/test_status_plan_view.py` and `tests/test_top_view.py` pass, and the samples in [Terminal](#terminal) are printed exactly | M3 |
| **M3** | Every web page matches its mockup | `tests/test_web_look.py` passes for all pages, and each page's new tests pass | M2 |
| **M4** | One look, documented | The old stylesheet is gone and `tests/test_templates.py` finds the new behaviour in the docs | — |

**Sequence:** `M1 → (M2 ∥ M3) → M4`.

### Task Contracts

| Milestone | Task IDs | Coverage |
|---|---|---|
| **M1** | `polish-t01` | The board model, with its tests |
| **M2** | `polish-t02`, `polish-t03`, `polish-t04`, `polish-t05` | The renderer; plain `factory status`; one plan and `-v`; `factory top` and the log order fix. Each updates its own docs |
| **M3** | `polish-t06`, `polish-t07`, `polish-t08`, `polish-t09`, `polish-t10`, `polish-t11` | The page frame and small pages; the Board; the task page; Plans; transcripts and thoughts; the run page |
| **M4** | `polish-t12` | Removing the old look; web docs; roadmap |

```yaml
- id: polish-t01
  goal: "factory/board.py answers, from the stored board alone, what needs you, what is running, what is landing, what is next and how far each plan is, so the terminal and the web page can show the same list"
  spec_refs:
    - "docs/plans/polish.md#the-board-model"
    - "factory/observe.py"
    - "factory/handoff.py"
    - "factory/web/views.py"
  depends_on: []
  non_goals:
    - "No change to any command's output or to any web page: nothing imports factory/board.py yet except its tests"
    - "No change to the shared land records, to handoff.board_cases or to the text factory land prints"
    - "No git or GitHub call, and no write to the database"
  acceptance:
    - "board.load(db, home, land, now) returns a Board with the fields in the plan's board model table, reading only the database and worker.json"
    - "A land instance that stopped with an error while no land is running gives exactly one entry in needs, keyed landing, whose command is factory land --watch, whose reason is one sentence without the exception class and whose full text is the recorded stop reason"
    - "A failed task without a pull request, a task whose process is gone, and a pull request whose current record has state you are all in needs; a pull request land is fixing or waiting on is in landing instead"
    - "needs lists the trunk first, then landing, then tasks with the longest waiting first, and a failed task's age comes from the end of its last run rather than from tasks.updated_at"
    - "A running task's words follow the step it is on: Writing tests during a test step although its status is building, Running the gates during gates; its used and limit steps are integers, or None when its progress has none"
    - "sentence, activity and outcome turn the recorded texts in the plan's three wording tables into the listed words"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_board.py"
  risk: medium

- id: polish-t02
  goal: "factory/terminal.py renders a Board as the plan's terminal layout, fitted to the terminal's width, with colour and links only where the terminal can show them"
  spec_refs:
    - "docs/plans/polish.md#terminal"
  depends_on: [polish-t01]
  non_goals:
    - "No change to factory status or factory top yet: cli.py doesn't import the module"
    - "No new dependency: the standard library writes the escape codes"
  acceptance:
    - "status_view, top_view and plan_view return the plan's status, quiet, narrow, top and plan samples character for character for Boards built with the values those samples show"
    - "Style.detect turns colour and links off when the stream is not a terminal, when NO_COLOR is set and not empty, when TERM is dumb, or when no_color is passed; without colour the output has no escape byte"
    - "On a terminal no line is wider than its columns, capped at 110, for every width from 40 to 200; when the stream is not a terminal the layout is 100 wide and no reason, command or address is cut"
    - "A pull request number is an OSC 8 link on a terminal and is followed by its full address otherwise"
    - "Every state has its own glyph, so the output reads the same without colour"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_terminal.py"
  risk: low

- id: polish-t03
  goal: "Plain factory status prints the new view: what needs you with its command, then running, landing, next and one line per open plan"
  spec_refs:
    - "docs/plans/polish.md#terminal"
    - "docs/plans/polish.md#tests-that-pin-todays-output"
    - "docs/reference.md#commands"
  depends_on: [polish-t02]
  non_goals:
    - "factory status --json keeps its rows and fields, including detail and land"
    - "factory top, factory status PLAN and factory status -v are unchanged in this task"
    - "No change to what --refresh does, to its messages on stderr, or to factory show"
    - "Existing tests keep their setups and their checks on the board, git and GitHub; only their assertions on printed text change"
  acceptance:
    - "Plain factory status prints terminal.status_view of the board, whether or not land is configured"
    - "One stopped landing appears once, as one entry of two lines, however many lines its recorded error has"
    - "A failed task without a pull request appears under Needs you with factory run and its id"
    - "factory status --no-color and NO_COLOR=1 print no escape byte; output that is not a terminal has none either"
    - "An empty board says No tasks yet. and names factory sync"
    - "The reference, the README, section 4 of docs/spec/07-spec.txt, the troubleshooting rows and both copies of the factory-ops skill describe the new plain output, and none describes the done: or hidden lines"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_status_view.py"
    - "uv run pytest -q tests/test_status.py tests/test_status_land.py tests/test_worker_status.py tests/test_observe.py tests/test_claims_refresh.py"
    - "uv run pytest -q tests/test_templates.py"
  risk: medium

- id: polish-t04
  goal: "factory status PLAN and factory status -v list every task in the new plan layout, with a legend for the marks and every recorded error in full"
  spec_refs:
    - "docs/plans/polish.md#one-plan-and-every-task"
    - "docs/plans/polish.md#tests-that-pin-todays-output"
  depends_on: [polish-t03]
  non_goals:
    - "Plain factory status, factory top and factory status --json are unchanged"
    - "Existing tests keep their setups and their checks on the board, git and GitHub; only their assertions on printed text change"
  acceptance:
    - "factory status PLAN prints terminal.plan_view of that plan, by name or path, also when the plan is finished, and an unknown plan still prints no tasks in PLAN"
    - "factory status -v prints the needs-you section with each recorded text in full, then every plan in the same layout, then the legend once"
    - "A waiting task says what it waits for, a claimed one names the board that holds it, and a pull request shows its number and what it lands after"
    - "The reference, the README, section 4 of docs/spec/07-spec.txt and both copies of the factory-ops skill describe the plan layout and -v"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_status_plan_view.py"
    - "uv run pytest -q tests/test_status.py tests/test_observe.py tests/test_templates.py"
  risk: low

- id: polish-t05
  goal: "factory top is the same view, live and without flicker, with a line under each running task saying what its agent is doing, and merged log lines are ordered by the day they were written"
  spec_refs:
    - "docs/plans/polish.md#factory-top"
    - "docs/plans/polish.md#log-lines-without-a-date"
    - "docs/plans/polish.md#tests-that-pin-todays-output"
  depends_on: [polish-t04, thought-timeline-t03]
  non_goals:
    - "No keyboard control: Ctrl-C leaves, as today"
    - "No change to the format of log files"
    - "No change to factory logs beyond the order of merged lines"
  acceptance:
    - "factory top --once prints terminal.top_view of the board, and factory top PLAN limits every section to that plan"
    - "Live, it draws on the terminal's alternate screen, overwrites lines in place instead of clearing the screen, hides the cursor, and restores both when it ends with Ctrl-C or an error"
    - "A view taller than the terminal is cut to fit and ends with how many lines are not shown"
    - "Under each running task is what its agent is doing, and how long it has been quiet once that is 2 minutes or more"
    - "--events N prints the last N log lines of the listed tasks below the view; its default is 0"
    - "observe.recent_lines puts yesterday's 23:59:00 before today's 00:01:00 and drops lines that don't start with a time"
    - "The reference, the README, the terminal spec and both copies of the factory-ops skill describe factory top's new view"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_top_view.py"
    - "uv run pytest -q tests/test_observe.py tests/test_worker_status.py tests/test_claims_refresh.py"
    - "uv run pytest -q tests/test_templates.py"
  risk: medium

- id: polish-t06
  goal: "factory web serves the new stylesheet and page frame, first on its small pages: Commands you ran, Stop and Remove worktree, and errors"
  spec_refs:
    - "docs/plans/polish.md#web"
    - "docs/plans/polish.md#moving-one-page-at-a-time"
    - "docs/design/webui/activity.html"
    - "docs/design/webui/confirm.html"
    - "docs/design/webui/README.md"
  depends_on: [polish-t01, thought-timeline-t03]
  non_goals:
    - "The Board, task, plan, transcript, thoughts and run pages keep their current markup and app.css"
    - "No change to which actions exist, to their commands, or to the host, origin and token checks"
    - "No style attribute and no inline script: the content security policy stays as it is"
  acceptance:
    - "/static/style.css is served, and /activity, /confirm and error pages link it instead of app.css and use the mockups' structure and classes"
    - "Their header has Board and Plans, a light each for the worker and, with land configured, landing, today's spend, and a menu with Load plans, Check GitHub, Commands you ran and, when one is open, the promotion pull request; Load plans and Check GitHub return to the page they were pressed on"
    - "A light's words say its state (Worker running, Worker off, Worker stopped working, Landing on, Landing off, Landing stopped), so it doesn't depend on colour"
    - "/activity lists commands newest first with their outcome and output, keeps its job anchors, and no longer has the merged log"
    - "Stopping a task returns to that task's page with a notice, and stopping a plan returns to the Board"
    - "app.js also refreshes the header's lights and the page title, closes an open menu on Escape or a click outside it, and works on pages with either stylesheet"
    - "tests/test_web_look.py checks every page moved so far: it links style.css, every class it uses is defined there, and it has no style attribute"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_web_look.py"
    - "uv run pytest -q tests/test_web.py tests/test_web_land.py"
  risk: medium

- id: polish-t07
  goal: "The Board page matches its mockup and lists exactly what factory status lists"
  spec_refs:
    - "docs/plans/polish.md#web"
    - "docs/plans/polish.md#the-board-page"
    - "docs/design/webui/board.html"
    - "docs/design/webui/board-quiet.html"
  depends_on: [polish-t06]
  non_goals:
    - "Other pages are unchanged"
    - "No action is removed: Run again, Put on hold, Stop, Check GitHub, Run and the pull request link stay reachable from the Board"
  acceptance:
    - "The page renders the Board from board.load, and a test on a board with a stopped landing, a failed task without a pull request, a record that needs you and an open pull request finds the entries of board.load's needs, running, landing and next in the same order"
    - "Its heading and title say how many things need you, or Nothing needs you., and one line below says what is running and landing"
    - "An error shows as one sentence, with the recorded text behind Show the error only when it says more"
    - "Each plan line has one mark per task with the task's id and state as its title, links to its tasks when opened, and only open plans are listed, with a link to the finished ones on Plans"
    - "The counts row, the land banner, the worker line, the Search plans link and the finished group are gone, and an empty board says how to load plans"
    - "Text from tasks, agents and records is escaped"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_web_board.py tests/test_web_look.py"
    - "uv run pytest -q tests/test_web.py tests/test_web_land.py tests/test_worker_status.py"
  risk: medium

- id: polish-t08
  goal: "A task page matches its mockups: what happened to the task, what to do about it, then each build's runs, with the contract and log folded"
  spec_refs:
    - "docs/plans/polish.md#web"
    - "docs/plans/polish.md#the-task-page"
    - "docs/design/webui/task.html"
    - "docs/design/webui/task-running.html"
  depends_on: [polish-t07]
  non_goals:
    - "Other pages are unchanged"
    - "No change to factory say, to who receives a message, or to the actions a task offers"
  acceptance:
    - "The heading names the task and its state in words for every state in the plan's task page table, and the title starts with the same words"
    - "The panel under it has the next step, the main action and the recorded reason, or, while the task runs, its progress, the message box and what became of this run's messages"
    - "Runs are grouped by build, newest build first and in the order they ran inside it, each with its outcome in words, model, time and cost; a run opens to its report and transcript link, and only the newest failed run starts open"
    - "A run with no report and no transcript has nothing to open"
    - "Contract, Waits for, Needed by and Log are folded with a one-line summary, their open state survives a refresh, and text in backticks is shown as code"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_web_task.py tests/test_web_look.py"
    - "uv run pytest -q tests/test_web.py tests/test_web_land.py"
  risk: medium

- id: polish-t09
  goal: "Plans and a plan's page match their mockups, with a plan's title as its heading and its contracts as task lines"
  spec_refs:
    - "docs/plans/polish.md#web"
    - "docs/plans/polish.md#plans-and-a-plan"
    - "docs/design/webui/plans.html"
    - "docs/design/webui/plan.html"
  depends_on: [polish-t08]
  non_goals:
    - "No change to which files count as plans, to how Markdown is parsed, or to what search matches"
    - "A plan page still doesn't refresh itself"
  acceptance:
    - "Plans lists open plans with title, one mark per task, merged count and cost, then the finished ones in one folded group; a search shows every match unfolded, as today"
    - "Plans that are invalid, changed, not loaded or without contracts stay visible among the open ones and say so"
    - "A plan's page has its title as the heading, its marks, merged count, cost and file as facts, Run plan when a run would start something, and the notice with Load plans when the plan and the board disagree"
    - "Contracts are task lines that keep their task anchors, link their dependencies, and offer the contracts as written behind one link"
    - "Raw HTML in a plan is still shown as text"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_web_plans.py tests/test_web_look.py"
    - "uv run pytest -q tests/test_web.py tests/test_claims_refresh.py"
  risk: medium

- id: polish-t10
  goal: "The transcript and thoughts pages match their mockups"
  spec_refs:
    - "docs/plans/polish.md#web"
    - "docs/plans/polish.md#transcripts-and-thoughts"
    - "docs/design/webui/transcript.html"
    - "docs/design/webui/thoughts.html"
  depends_on: [polish-t09]
  non_goals:
    - "No change to what a transcript records or to what the thoughts page filters by"
    - "Other pages are unchanged"
  acceptance:
    - "A transcript step shows its number, time and cost, then its thought, what it said and its calls in words, with long results folded and refused calls marked; its tokens are in the step's title and the run's totals stay in the facts"
    - "The thoughts page uses the same step layout, and each entry links to its step in the transcript"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_web_transcript.py tests/test_web_look.py"
    - "uv run pytest -q tests/test_web.py"
  risk: medium

- id: polish-t11
  goal: "The run page matches its mockup, and starting a run returns to the page where you can watch it"
  spec_refs:
    - "docs/plans/polish.md#web"
    - "docs/plans/polish.md#the-run-page"
    - "docs/design/webui/run.html"
  depends_on: [polish-t10]
  non_goals:
    - "No change to the run form's limits, checks or command, or to how a run is launched"
    - "Other pages are unchanged"
  acceptance:
    - "The run page keeps its fields, their errors, the live command preview, the cost sentence and the missing-key message in the new layout"
    - "Starting a task's run returns to that task's page and starting a plan's run returns to the Board, each with a notice that links to the command"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_web_run_page.py tests/test_web_look.py"
    - "uv run pytest -q tests/test_web.py"
  risk: low

- id: polish-t12
  goal: "The old look is gone and the docs describe the web page as it is"
  spec_refs:
    - "docs/plans/polish.md#moving-one-page-at-a-time"
    - "docs/architecture.md#the-web-page"
    - "docs/reference.md#the-web-page"
    - "docs/design/webui/README.md"
  depends_on: [polish-t05, polish-t11]
  non_goals:
    - "No change to any page's look or behaviour"
    - "No edit to the history in docs/plans or docs/sessions"
  acceptance:
    - "app.css, the old page frame and the view helpers only it used are deleted; no page and no test refers to them"
    - "observe.py no longer has the functions only the old terminal output used"
    - "tests/test_web_look.py covers every page the server has, and also fails when style.css has a class no page and no mockup uses"
    - "The web page sections of the architecture and the reference, the web chapter of the spec and both copies of the factory-ops skill describe the lights, the menu, Commands you ran, the open plans on the Board and the folded task page, and no longer describe a banner, a counts row or an Activity page"
    - "NEXT.md marks item 33 done and links the architecture's web page section"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_templates.py -k test_docs_describe_the_finished_look"
    - "uv run pytest -q tests/test_web_look.py tests/test_templates.py"
  risk: low
```

Planned test additions, each new and failing before its task:

| Task | New test file | What it asserts |
|---|---|---|
| `polish-t01` | `tests/test_board.py` | One landing entry for a crashed land; failed without a pull request is listed; order and ages; step words; the three wording tables; the lights |
| `polish-t02` | `tests/test_terminal.py` | The five samples in [Terminal](#terminal) exactly; widths 40 to 200; colour and link rules |
| `polish-t03` | `tests/test_status_view.py` | Plain `factory status` through `cli.main`: one landing entry, no escape bytes when piped, the empty board, `--json` unchanged |
| `polish-t04` | `tests/test_status_plan_view.py` | `factory status PLAN` and `-v` through `cli.main`: every task, the full errors, the legend |
| `polish-t05` | `tests/test_top_view.py` | One frame; the live screen's escape codes and their restoration; a short terminal; log lines across midnight |
| `polish-t06` | `tests/test_web_look.py` | Every moved page links `style.css`, uses only classes it defines, and has no `style=`; the header's lights and menu; Commands you ran; Stop's return |
| `polish-t07` | `tests/test_web_board.py` | The Board's entries against `board.load`; headings; errors; plan lines; the quiet and the empty board |
| `polish-t08` | `tests/test_web_task.py` | A heading per state; the panel; runs per build; folds |
| `polish-t09` | `tests/test_web_plans.py` | Open and finished groups; plan notes; the plan page's heading, facts and task lines |
| `polish-t10` | `tests/test_web_transcript.py` | Steps, thoughts, calls in words, refused calls, your messages |
| `polish-t11` | `tests/test_web_run_page.py` | Fields and errors; where Start run returns |
| `polish-t12` | `test_docs_describe_the_finished_look` in `tests/test_templates.py` | The docs' new wording; no mention of the removed parts; NEXT.md |

Each verification filter must select the intended tests; zero matching tests is not a pass.

Prerequisite for `polish-t05` and `polish-t06`: `thought-timeline-t03` (pull request #248) adds the thoughts page and edits `observe.py`, `views.py`, `server.py`, `app.js` and `tests/test_web.py`. Both tasks wait for it through `depends_on`.

### Risks

1. **A page drifts from its mockup.** The agents can't see pixels. **Action:** the finished stylesheet and all eleven mockups are in this plan's PR, so a task writes markup, not design. `tests/test_web_look.py` fails on a class the stylesheet doesn't define, which is how today's land banner shipped with no styling at all. The reviewer of each web PR opens the page beside its mockup.
2. **Updating old assertions uses up the test step.** The current output is pinned by 23 tests for the terminal and 74 for the web. Comparable tasks passed under `strict`, but several test steps ended near the 110-step limit. **Action:** twelve small tasks, one surface each, with [the tests each one changes](#tests-that-pin-todays-output) listed.
3. **The web page has two looks while the work lands.** **Action:** the new look has its own stylesheet and page frame, so every page is complete in one look or the other after each merge ([Moving one page at a time](#moving-one-page-at-a-time)).
4. **A shorter reason hides something you need.** **Action:** the full recorded text is always one step away: `factory status -v`, `factory show TASK`, or **Show the error**.
5. **Someone's script reads the plain text.** **Action:** `--json` is unchanged and the reference says to use it in scripts. Piped output keeps full commands and addresses.
6. **The two halves run in parallel and share a few files.** Both edit `tests/test_claims_refresh.py`, and `polish-t12` removes code both used. **Action:** `polish-t12` waits for both, and the factory's conflict rework handles the shared test.
7. **Other open work edits the same files.** `security-review-t05` and `t06` change `views.py` and `cli.py`, `tag-gate-t03` and `web-tools` change `cli.py`. **Action:** they change other functions, and most are already in open pull requests that will land first.

---

## Background and Evidence

### What the review found

On 2026-12-28 the board had 31 plans, 3 running tasks and a landing that had crashed. These are the problems seen in `factory status` and on each page of `factory web`:

| # | Where | Problem | Cause |
|---|---|---|---|
| 1 | Both | One crashed landing takes 17 terminal lines and two web blocks, each with the full git error | `cli._print_land_status` and `views._land_banner` print `stop_reason` raw, and `handoff.board_cases` returns `land_stopped` and `land_not_running` for the same problem |
| 2 | Both | They disagree. `tag-gate-t02` failed without a pull request: the web lists it under Needs you, the terminal doesn't | Two separate implementations: `cli._print_land_status` reads only shared records, `views.board` also reads statuses |
| 3 | Web | "4 tasks need you" counts two landing conditions as tasks | `needs` adds `len(cases)` in `views.board` |
| 4 | Web | The land banner and the worker line are unstyled, and the board-level rows squeeze their text into a 150-pixel column | `app.css` has no rule for `.land-banner`, `.land-*` or `.worker`; `_land_case_row` leaves out two grid columns |
| 5 | Web, `factory top` | "Latest from every task" shows lines from weeks ago as the newest | `observe.recent_lines` sorts by `HH:MM:SS` without a date, and reads any line's first eight characters as a time |
| 6 | Web | All 31 plans are listed on both the Board and Plans, and a seven-number row repeats the section counts | `views.board`, `views._tally` |
| 7 | Web | A task page opens with four lines of large serif text, the id twice, and backticks shown as characters. Its contract sits beside a flat list of 28 runs, many with an empty report | `views.task`, `views._runs_block` |
| 8 | Both | A task that is writing tests says "building" | `tasks.status` has four active values; the step is only in the run |
| 9 | Terminal | `builds=0`, process ids, exception class names and UTC timestamps, with the longest text wrapping | `cli.cmd_status` prints stored fields |

### Where the solutions come from

| Source | What it says | Used for |
|---|---|---|
| [Command Line Interface Guidelines](https://clig.dev/) | "Make it easy to see the current state of the system"; suggest the command to run next; colour with intention; no developer-only details by default; the most important information goes where people look | What needs you first, each with its command; internals only with `-v` |
| [NO_COLOR](https://no-color.org/) | No colour when the variable is set and not empty | `Style.detect` |
| [Terminal hyperlinks (OSC 8)](https://gist.github.com/egmontkob/eb114294efbcd5adb1944c9f3cb5feda) | Terminals that don't know the code ignore it; support can't be detected | Pull request numbers are links; addresses are printed when piped |
| [Linear's design refresh](https://linear.app/now/behind-the-latest-design-refresh) | "Not every element of the interface should carry equal visual weight"; structure should be felt, not seen | Faint dividers, quiet header, one heading per page |
| Buildkite's [build header](https://buildkite.com/blog/build-header-redesign) and [build page](https://buildkite.com/resources/changelog/290-the-next-phase-of-the-build-page-experience) | Most visits are to understand what went wrong; shape and colour together, never colour alone | The failed run starts open; marks differ in shape |
| [Claude Code's agent view](https://code.claude.com/docs/en/agent-view) | Sessions grouped by state, with the ones that need you on top | The order of the sections |
| [Parallel agents need a dashboard](https://dev.to/tl77/parallel-agents-need-a-dashboard-not-chat-4ic3) | Track how long each agent has been waiting on you | The longest waiting comes first, with its age |
| [Nielsen Norman Group on progressive disclosure](https://www.nngroup.com/articles/progressive-disclosure/) | Show the few things most people need, and the rest on request | One-sentence errors, folded contract and log |

---

## Design

### The board model

`factory/board.py` holds frozen dataclasses and one loader. It calls no git or GitHub and prints nothing.

```python
def load(db: DB, home: Path, land: bool, now: dt.datetime) -> Board: ...
```

| `Board` field | Contents |
|---|---|
| `worker` | A `Light`: `state` (`on`, `off`, `bad`), `words`, `detail`, `since`. Words: Worker running, Worker off (no `worker.json`), Worker stopped working (its process is gone). `detail` is the worker's own state and detail |
| `landing_light` | The same for landing, or `None` without `land:`. Landing on, Landing off, Landing stopped. `detail` names the host, the last pass and, when known, the trunk's state |
| `spent`, `budget` | Today's spend, and the worker's budget or `None` |
| `needs` | `Need` entries, in the order below |
| `running` | `Running`: `id`, `goal`, `words`, `used`, `limit`, `started`, `quiet` seconds, `cost`, `activity`, `where` (another board's host, or `None`) |
| `landing` | `Landing`: `id`, `url`, `number`, `after` (the task it lands after, or `None`), `reason` |
| `next` | Ids of queued tasks a run could start now, in plan order |
| `plans` | `Plan` for each open plan, by name: `name`, `path`, `cells` (task id and state), `merged`, `cost` |
| `finished` | Names of plans whose tasks are all merged or on hold |

**`Need`** has `key` (`trunk`, `landing` or a task id), `state`, `title`, `reason` (one sentence), `full` (the recorded text when it says more, else empty), `next_step` (a sentence, or empty), `command` (or empty), `since`, `url` and `blocks`.

**What is in `needs`,** in order:

1. **The trunk,** when `handoff.board_cases` gives `trunk_red` or `trunk_no_checks`. Its failed checks keep their links.
2. **Landing,** at most once, when no land instance is running and either one stopped with an error in the last 24 hours or a pull request is waiting. The newest stop gives the reason. The command is `factory land --watch`. An instance that stopped while another one lands is only in the light's detail: nothing is stuck.
3. **Tasks,** the longest waiting first, then by id:
   - whose process is gone, or whose status is `failed`, `conflict`, `ci_failed` or `changes_requested`, unless land's current record says it is `fixing` them;
   - with an open pull request whose current record has state `you`. The reason and next step are the record's;
   - without `land:`, every open pull request, since merging is yours. The next step is to review and merge it, after the task it is stacked on.

A task's `since` is its record's `since`, else the end of its last run, else `None` (sorted last). `tasks.updated_at` is not used: a refresh touches it.

**`running`** has every task in an active status whose process lives, and queued tasks another board has a live claim on, with `where` set. A silent claim doesn't count: a run takes it over, so the task is in `next` when its dependencies allow.

**Words for a step** come from the task's unfinished run (`runs.step`, else `runs.role`), else from its status:

| Step | Words | Step | Words |
|---|---|---|---|
| `plan` | Planning | `gates` | Running the gates |
| `test` | Writing tests | `security` | Checking security |
| `build` | Building | `verify` | Verifying |
| `fixer`, `fix` | Fixing | `pr` | Opening the pull request |
| `resolve` | Resolving conflicts | role `land` | Reviewing to land |
| `review` | Reviewing | `fix-review` | Reviewing the fix |

A step with another name is that name with its dashes as spaces and its first letter capital.

**`sentence(text)`** turns a recorded error or note into `(reason, full)`:

| Recorded text | Reason |
|---|---|
| Any | Its first line that isn't blank, without a leading `error: ` and without exception names such as `PipelineError: ` |
| `git push -q ORIGIN …: fatal: Unable to read …` | `git push failed: Unable to read …`: the program, its first word, and what follows the last `fatal: ` or `error: ` on that line |
| Ends with a colon | The colon goes |
| Starts with a plain lower-case word | Its first letter becomes a capital. `git`, `gh`, `factory`, `uv` and anything with `_`, `/` or `.` stay as they are |
| Longer than 200 characters | Cut at a word, with an ellipsis |
| Empty | "No reason was recorded." |

`full` is the recorded text when the reason leaves anything out except the prefixes, else empty. A task in `conflict` always reads "Conflicts with BASE", and a gone one "Its process ended without a result", with the command `factory status --refresh`.

**`activity(text)`** turns `tasks.activity` into words: `→ read_file(path=X)` is "Reading X", `list_dir` "Listing X", `grep` "Searching for X", `git_diff` "Reading the diff", `write_file` and `edit_file` "Editing X", `run(command=X)` "Running X". Another tool is its name with underscores as spaces. A line starting with `←` is a result the model is now reading: "Thinking". A `[stage]` line gives nothing.

**`outcome(run)`** turns a run's outcome into words. Text in brackets follows after a comma, so `APPROVE (step limit)` is "Approved, at its step limit":

| Outcome | Words | Outcome | Words |
|---|---|---|---|
| test `committed` | Wrote the tests | `APPROVE` | Approved |
| build, resolve `committed` | Committed | `CHANGES` | Asked for changes |
| `no-changes` | Changed nothing | `pass` | Passed |
| `not-red` | The tests already passed | gates `fail` | The first failed gate, then "failed" |
| `fixture-check-failed` | A fixture check failed | `report` | Wrote the summary |
| `out-of-scope` | Wrote outside the tests | pr `opened` | Opened #N |
| `unfinished` | Ran out of steps | land `merge`, `hold` | Cleared to land, Held |
| `stopped` | Stopped | `error` | The reason from its report |

Any other outcome is its text with dashes and underscores as spaces and a capital first letter.

### Terminal

The samples below are exact. Columns are two spaces, the mark, a space, the id in 22 columns, then the text. Ages and costs align at the right edge.

```text
software-factory                               worker ● up 7m   land ✗ stopped   $9.42 of $100 today

Needs you  3
  ✗ landing               git push failed: Unable to read current working directory: No such f…  45m
                          run factory land --watch
  ✗ tag-gate-t02          Can't read the claim PR on factory/tag-gate-t02                         5h
                          run factory run tag-gate-t02
  ≠ evals-t09             Conflicts with dev                                                      6m
                          run factory run evals-t09

Running  2
  ▶ external-evals-t05    Writing tests       ━━━━━━━━━━━━━━━─────   82 of 110           7m    $0.30
  ▶ security-review-t05   Building            ━───────────────────    6 of 170           7m    $6.14

Landing  1
  ◆ security-review-t06   #242  after security-review-t05

Next  1
    agent-loop-perf-t05

Plans  6 open, 25 finished
    agent-loop-perf   ■■■■□        4 of 5                                                      $9.07
    evals             ■■■■■■■■≠    8 of 9                                                     $41.34
    external-evals    ■■■■▶·––––   4 of 10                                                    $17.76
    security-review   ■■■■▶◆·      4 of 7                                                     $11.38
    tag-gate          ■✗····       1 of 6                                                      $5.03
    wiki              ·······      0 of 7

factory status PLAN shows one plan, -v every task.
```

With nothing to do:

```text
software-factory                                   worker ● up 3h   land ● on   $41.10 of $100 today

Nothing needs you.

Running  1
  ▶ evals-t09             Reviewing           ━━━━━━──────────────   31 of 110          52m    $1.90

Plans  1 open, 30 finished
    evals             ■■■■■■■■▶    8 of 9                                                     $41.34

factory status PLAN shows one plan, -v every task.
```

At 64 columns, the lights move to their own line and the bars go:

```text
software-factory
worker ● up 7m   land ✗ stopped   $9.42 of $100 today

Needs you  3
  ✗ landing               git push failed: Unable to read…   45m
                          run factory land --watch
  ✗ tag-gate-t02          Can't read the claim PR on factor…  5h
                          run factory run tag-gate-t02
  ≠ evals-t09             Conflicts with dev                  6m
                          run factory run evals-t09

Running  2
  ▶ external-evals-t05    Writing tests        82 of 110    7m    $0.30
  ▶ security-review-t05   Building              6 of 170    7m    $6.14

Landing  1
  ◆ security-review-t06   #242  after security-review-t05

Next  1
    agent-loop-perf-t05

Plans  6 open, 25 finished
    agent-loop-perf   ■■■■□        4 of 5                  $9.07
    evals             ■■■■■■■■≠    8 of 9                 $41.34
    external-evals    ■■■■▶·––––   4 of 10                $17.76
    security-review   ■■■■▶◆·      4 of 7                 $11.38
    tag-gate          ■✗····       1 of 6                  $5.03
    wiki              ·······      0 of 7
```

Rules:

- **Width.** On a terminal, its columns up to 110, and 40 at least. Bars are drawn from 80 columns. Text is cut with an ellipsis; an id, a command and a cost never are.
- **Not a terminal.** 100 columns, no colour, nothing cut, and the address after each `#242`.
- **A section with nothing in it isn't printed,** except Needs you, which becomes "Nothing needs you."
- **Next** lists ids on at most two lines, then "and 12 more".
- **A next step that isn't one command** (a pull request that needs a person) is printed as its sentence, wrapped under the reason. What it holds up follows as "Holds up: IDS".
- **The last line** says how to see more.

| State | Mark | Colour |
|---|---|---|
| Merged | `■` | green |
| Running | `▶` | cyan |
| PR open | `◆` | yellow |
| Conflict, CI failing, changes requested | `≠` `!` `↺` | yellow |
| Failed, or its process is gone | `✗` | red |
| Ready | `□` | default |
| Waiting, on hold | `·` `–` | dim |

Headings are bold, and Needs you is also yellow. Commands are bold. Ages, costs, counts, the word `run` and the last line are dim. The lights are a green `●`, a dim `○` or a red `✗`. Only the 16 standard colours are used, so the terminal's own theme decides how they look.

### One plan and every task

`factory status PLAN`:

```text
security-review  4 of 7 merged                                                                $11.38
docs/plans/security-review.md

  ■ security-review-t01   merged                                                    1 build    $1.20
  ■ security-review-t02   merged                                                    1 build    $1.60
  ■ security-review-t03   merged                                                   2 builds    $1.05
  ■ security-review-t04   merged                                                    1 build    $0.44
  ▶ security-review-t05   building, 6 of 170 steps                                 2 builds    $6.14
  ◆ security-review-t06   PR open  #242  after security-review-t05                  1 build    $0.61
  · security-review-t07   waits for security-review-t06                                        $0.34

■ merged  ▶ running  ◆ PR open  ≠ conflict  ! CI failing  ↺ changes requested
✗ failed  □ ready  · waiting  – on hold
```

`-v` prints the lights and Needs you as in plain status, with each entry's full recorded text indented under it, then every plan in this layout, open ones first, and the legend once.

### factory top

`factory top` prints the same view with one more line under each running task, and says when it last updated:

```text
Running  2
  ▶ external-evals-t05    Writing tests       ━━━━━━━━━━━━━━━─────   82 of 110           7m    $0.30
                          Running uv run pytest -q tests/test_external.py
  ▶ security-review-t05   Building            ━───────────────────    6 of 170           7m    $6.14
                          Thinking, quiet for 4m

Updated 21:44:03, every 2s. Ctrl-C to leave.
```

Live, it enters the alternate screen (`ESC[?1049h`), hides the cursor (`ESC[?25l`), and for each frame moves home and writes each line followed by `ESC[K`, then `ESC[J`. A `finally` block shows the cursor and leaves the alternate screen. A frame has at most the terminal's rows; what doesn't fit is replaced by "… 8 more lines. factory status prints them all."

### Log lines without a date

Log lines start with `HH:MM:SS` only. `observe.recent_lines` gives each a day from its file: the last line was written on the file's modification day, and going up the file, a time later than the one below it means the day before. Lines that don't start with a time are left out. `factory logs --all` uses the same function.

### Web

The [mockups](../design/webui/README.md) are the design: structure, classes, wording and spacing. `factory/web/static/style.css` ships with this plan and isn't served until `polish-t06`. A task copies its mockup's markup and fills it from the board.

**Every page**

- The header has the project's name, Board, Plans, the lights and the `•••` menu. A light's title has its detail: "Up 7 minutes, process 2603186".
- The page has one heading, a sentence that says what is going on. The browser title is the same without the full stop, then the project's name. On the Board it is "3 need you" or "Nothing needs you".
- Every button and link that runs something has the command as its title.
- Times are "7m" in columns and "5 hours ago" in text, in `time` elements with the exact time.
- Mono type is for text a machine wrote or will run. Numbers, ids and states use the text face.
- Every page works without JavaScript. Every control has a visible focus ring and a name.
- A notice from the last action comes first in `main`: what happened in words, then "Show the command", which links to its entry in Commands you ran.

**What goes, and where it went**

| Removed | Where it is now |
|---|---|
| The counts row | The heading, the section counts and the plan lines |
| The land banner | The landing light; a problem is in Needs you; the promotion pull request is a link in the `•••` menu when one is open |
| The worker line | The worker light and today's spend |
| Load plans and Check GitHub in the header | The `•••` menu |
| Activity in the navigation, and its merged log | Commands you ran in the `•••` menu; `factory logs --all` for the logs |
| Finished plans on the Board | Plans |
| "Live, updated 21:44:03" | Nothing while it works; a banner when the page can't be reached |
| The port and host in the footer | The address bar |

### The Board page

Mockups: [board.html](../design/webui/board.html), [board-quiet.html](../design/webui/board-quiet.html).

Sections are Needs you (without a heading: the page's heading says it), Running, Landing, Next and Plans. An empty section is left out. A `Need` is a row with its mark, title and age, its reason, and its action:

| Entry | Action | In its `•••` menu |
|---|---|---|
| Landing | `factory land --watch` with Copy, since the page doesn't start land | — |
| Trunk | Links to the failed checks | — |
| Failed, conflict, CI failing, changes requested | Run again | Open pull request, Put on hold (failed only) |
| Process gone | Check GitHub | — |
| Pull request that needs a person | Open #N | Run again, when the next step names it |

With no tasks at all, the heading is "No tasks yet." and the page has one button, Load plans.

### The task page

Mockups: [task.html](../design/webui/task.html), [task-running.html](../design/webui/task-running.html).

| State | Heading | Main action |
|---|---|---|
| Queued and ready | ID is ready to run. | Run |
| Queued | ID is waiting for DEPENDENCY. | — |
| Claimed by another board | ID is running on HOST. | — |
| Running | ID is building. (the step's words) | Send, Stop |
| Process gone | ID stopped working. | Check GitHub |
| Failed | ID failed. | Run again |
| Conflict, CI failing, changes requested | ID has conflicts. ID fails CI. ID has a review to address. | Run again |
| PR open | ID is waiting to land. / ID needs you. / ID needs your review. | Open #N |
| Merged | ID is merged. | — |
| On hold | ID is on hold. | Take off hold |

The goal is plain text under the heading. The facts are cost, risk, pull request, branch and what it was built on, leaving out what isn't known. Put on hold and Remove worktree are in the `•••` menu. A merged or waiting task has no panel.

Runs are in groups. A new group starts when the attempt number changes, and after a run that opened or merged a pull request. Its heading is "Build N" and when it started, or "Moved onto a newer BASE" for a group without a build.

### Plans and a plan

Mockups: [plans.html](../design/webui/plans.html), [plan.html](../design/webui/plan.html).

The heading counts the open plans; with a search it is "4 plans match WORD." A plan that is invalid, changed since it was loaded, not loaded, or without contracts says so in place of its count. A plan's page takes its heading from the document's title, without a leading "Plan: ". Task anchors (`#task-ID`), section anchors and `#finished` keep working.

### Transcripts and thoughts

Mockups: [transcript.html](../design/webui/transcript.html), [thoughts.html](../design/webui/thoughts.html).

A step has a narrow column with its number, time and cost, and a wide one with what happened: the thought in the softer colour, what the model said in the brightest, then its calls. Call words are `activity`'s in the past tense ("Read", "Searched", "Edited", "Ran"). `#turn-N` anchors keep working. A model that doesn't share its thoughts says so once.

### The run page

Mockup: [run.html](../design/webui/run.html). A field's error takes the place of its hint. `polish-t11` changes `server._post_run` to return to `/tasks/ID?job=N` for a task and `/?job=N` for a plan.

### Moving one page at a time

`views._page` and `app.css` stay as they are while pages move. `polish-t06` adds the new frame, `views.shell`, which links `style.css`. Each web task switches its pages from one to the other. The new header needs the board for its lights, so `server.App` loads it once per request and passes it on. `polish-t12` deletes `_page`, `app.css` and what only they used.

`app.js` serves both frames. On each refresh it now also replaces `.lights` and the document's title from the fetched page, and it keeps open the menus and folds that have an `id`.

### Tests that pin today's output

Measured on `6e6198b` with `thought-timeline-t03`, by replacing each surface and running the tests that touch it. These tests fail when the surface changes; their setups stay, and their assertions on text or markup move to the new form.

| Task | Tests to update |
|---|---|
| `polish-t03` | `test_status.py` (`plain_status_lists_only…`, `finished_plans_share…`); all of `test_status_land.py` except the `show` and `--json` tests; `test_worker_status.py` (both `status` halves); `test_observe.py::test_dead_run_is_flagged…`; `test_claims_refresh.py::test_readiness_names…`; `test_pipeline.py`: `conflicting_pr_is_resolved…`, `failing_ci_is_fixed…`, `a_review_requesting_changes…`, `a_stacked_pr_merged_into…`; the `factory status` assertions of `test_templates.py::test_docs_describe_land_handoffs` |
| `polish-t04` | `test_status.py` (`verbose_status…`, `a_named_plan_and_json…`); `test_observe.py::test_top_and_status_group…` (its `status` half); `test_pipeline.py::test_sync_loads_backlog…`; one pattern each in `test_dev_lifecycle.py` and `test_release_review.py` |
| `polish-t05` | `test_observe.py`: `top_shows_running_task…`, `top_and_status_group…`; `test_worker_status.py` (both `top` halves); `test_claims_refresh.py::test_readiness_names…`; `test_pipeline.py::test_a_review_requesting_changes…` (its `top` part); `test_web.py::test_board_sentence_and_counts_match_factory_top`, which compares the Board with `board.load` instead |
| `polish-t06` | `test_web.py`: the `activity_*`, `a_job_records…`, `stop_and_remove_worktree…`, `actions_are_refused…`, `unknown_task_is_a_404…`, `quick_actions_return…` and `every_page_has_plans…` tests |
| `polish-t07` | `test_web_land.py`: the board tests; `test_web.py`: the `board_*`, `needs_you_*`, `running_tasks_*`, `empty_board_*`, `plans_show_one_square…` and `the_board_shows_the_worker` tests |
| `polish-t08` | `test_web.py`: the `task_page_*`, `a_running_task_page…`, `the_message_box…` and `breadcrumbs…` tests; `test_web_land.py::test_a_pr_tasks_page…` |
| `polish-t09` | `test_web.py`: the `plan_page_*`, `plan_pages_*`, `plans_page_*`, `plans_search_*` and `plans_fold…` tests; `test_claims_refresh.py::test_readiness_names…` |
| `polish-t10` | `test_web.py`: the `transcript_page_*`, `thought_*`, `long_*` and `the_transcript_shows…` tests |
| `polish-t11` | `test_web.py`: the `run_form_*`, `a_run_*`, `starting_a_run…` and `missing_provider_keys…` tests |
| `polish-t12` | `test_web.py::test_pages_and_static_files…`; the banner and web page assertions of `test_templates.py::test_docs_describe_land_handoffs` |

In the terminal tests most changes are one line: `"1 conflict"` becomes the task's "Conflicts with main" line, and `^\s+ID\s+merged` gains the mark, `^\s+■ ID\s+merged`. The glyphs `≠`, `!` and `↺` keep their meaning.

---

## Files Changed

| File | Change |
|---|---|
| `factory/board.py` | New: the board model |
| `factory/terminal.py` | New: the terminal renderer |
| `factory/cli.py` | `cmd_status` and `cmd_top` call the renderer; `--no-color`; `_print_land_status` goes |
| `factory/observe.py` | `recent_lines` gives lines a day; `render_top` and its helpers go |
| `factory/web/views.py`, `factory/web/plans.py` | Each page's markup; the new frame |
| `factory/web/server.py` | Serves `style.css`; loads the board once per request; where actions return |
| `factory/web/static/style.css` | The new look, shipped with this plan |
| `factory/web/static/app.css` | Deleted by `polish-t12` |
| `factory/web/static/app.js` | Refreshes the lights and title; closes menus |
| `docs/design/webui/` | The mockups, redrawn with this plan |
| `docs/reference.md`, `docs/architecture.md`, `docs/spec/07-spec.txt`, `README.md`, `NEXT.md` | The new output and pages |
| `.claude/skills/factory-ops/`, `factory/templates/skills/factory-ops/` | The same, in both copies |
| `tests/` | The new files above, and the tests that pin today's output |

## Test Plan

### Unit tests

The table under Task Contracts names each new file and what it asserts. `tests/test_board.py` and `tests/test_terminal.py` need no command line: they build a board with the helpers in `tests/test_status.py` and `tests/test_status_land.py`.

### End-to-end tests

This repository sets no `e2e`. The terminal tests run through `cli.main` and the web tests through `App.handle`, the entry points people use. `tests/test_dev_lifecycle.py` keeps covering a plan from sync to promotion with the new output.

## Verification

- `uv run pytest -q` passes.
- `factory status`, `factory status PLAN`, `factory status -v` and `factory top` on a real board, at 80 and 120 columns, in a light and a dark terminal theme.
- `factory status | cat` and `NO_COLOR=1 factory status` have no colour.
- `factory web` beside each mockup at 1280 and 390 pixels wide, with a mouse, with the keyboard only, and with JavaScript off.

## Cross-Workstream Coordination

- **Depends on:**
  - [thought-timeline](thought-timeline.md) `thought-timeline-t03`, which adds the thoughts page this plan redraws and edits the same files.
  - [land-handoffs](land-handoffs.md) (shipped through `t08`): the shared land records behind Needs you and Landing. This plan changes how they are shown, not what they say.
  - [compact-status](compact-status.md), [webui](webui.md), [plan-pages](plan-pages.md), [thoughts](thoughts.md) and [steer](steer.md) (shipped): the output and pages this plan redraws.
- **Required by:** [fleet](fleet.md). `fleet-t01` waits for `polish-t12`: it shows every factory in one view with this plan's board model, terminal renderer, page frame and stylesheet.
- **Shares files with:** [security-review](security-review.md) (`views.py`, `cli.py`, the docs), [tag-gate](tag-gate.md) and [web-tools](web-tools.md) (`cli.py`, the docs), and [wiki](wiki.md) (`cli.py`). They change other functions. A flow step named `security` already has its words here.

## Notes / Out of Scope

- **A light theme.** The stylesheet's colours are variables, so one can be added later.
- **Starting `factory land` or `factory start` from the web page.** Both run until they are stopped, and the page starts only commands that end.
- **Keyboard shortcuts and moving through `factory top`.** The view fits a screen; `factory status PLAN` shows the rest.
- **Charts of cost and time.** `factory stats` prints them.
- **`factory show`, `factory land` and `factory run` output.** They can use `factory/terminal.py` later.
- **Why landing crashed on 2026-12-28.** Fixed in #243.
