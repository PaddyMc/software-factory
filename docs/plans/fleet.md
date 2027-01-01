# Plan: Every factory in one view

**Status:** Planned (2027-01-01). Workstream scoped; waits for [polish](polish.md).

## Plan at a Glance

**Problem:** A factory is one repository's board, with its agents and plans. When you run several, each has its own terminal view and web page, and nothing lists them. You have to visit each one to learn which agents are running, what needs you and what today has cost.

**Goal:** When this workstream is complete, one command and one web page show every factory you run. They cover your machine and any other machine you can reach over SSH: each running agent, everything that needs you with the command that deals with it, and today's spend.

**In scope:** a list of your factories that fills itself in; `factory fleet` in the terminal, once or live; an All factories page in `factory web`; factories on other machines over SSH.

**Out of scope:** controlling factories from this view; one budget or agent limit shared by all of them; a hosted server, accounts or a shared database.

**Approach:**
1. Keep a list of the factories on a machine, and read all their boards into one model.
2. Show it in the terminal, then on a web page.
3. Add other machines over SSH.
4. Document it.

**First task:** `fleet-t01`, the list of factories, since everything else reads it.

> **Reading guide:** Start here for the purpose and scope. Open the [mockup](../design/webui/fleet.html) to see the page. Read **Execution Plan** for sequencing and review boundaries, **Task Contracts** for factory-executable work, and **Design** plus the remaining sections for implementation detail.

---

## Execution Plan

### Locked Decisions

| Decision | Choice |
|---|---|
| Reach | **This machine first, then other machines over SSH.** A machine is read by running one read-only `factory` command on it. There is no server to host and nothing new listens on a port |
| Control | **Watch only.** The view shows each command, ready to paste with its folder, and runs none of them. It opens every board read-only, so it can't break a factory. Acting on factories, and limits shared by all of them, can build on it later |
| Screens | **The terminal, then the web.** `factory fleet` comes first because its layout code is already merged. One page in `factory web` follows, and links to each factory's own page |
| Timing | **After [polish](polish.md).** `fleet-t01` waits for `polish-t12`, and every other task waits for the one before it. Existing work finishes first, and nothing here edits a page that polish is still redrawing |

### Milestones

| # | Outcome | Exit criteria | Parallelizable with |
|---|---|---|---|
| **M1** | Every factory on a machine is listed and read into one model | `tests/test_fleet_list.py`, `tests/test_fleet_boards.py` and `tests/test_fleet_agents.py` pass | — |
| **M2** | `factory fleet` shows them all, once or live | `tests/test_fleet_view.py` and `tests/test_fleet_watch.py` pass, and the samples in [The terminal view](#the-terminal-view) are printed exactly | — |
| **M3** | The All factories page matches its mockup | `tests/test_web_fleet.py` and `tests/test_web_look.py` pass | — |
| **M4** | Factories on other machines are in both views, and a slow machine delays neither | `tests/test_fleet_machines.py` and `tests/test_fleet_machines_live.py` pass | — |
| **M5** | Documented | `tests/test_templates.py::test_docs_describe_the_fleet` passes | — |

**Sequence:** `M1 → M2 → M3 → M4 → M5`, one task at a time. Most tasks change `factory/fleet.py` or `factory/cli.py`. A single chain also restacks sooner: a pull request with two dependencies moves only once both have merged.

### Task Contracts

| Milestone | Task IDs | Coverage |
|---|---|---|
| **M1** | `fleet-t01`, `fleet-t02`, `fleet-t03` | New `factory/fleet.py`: the list, then the model with `factory fleet --json`, then the agents. Each has a new test file |
| **M2** | `fleet-t04`, `fleet-t05` | The view in `factory/terminal.py` and plain `factory fleet`; then `factory fleet --watch` |
| **M3** | `fleet-t06` | The page and its menu link in `factory/web/`; the address file that lets one factory's page link to another's |
| **M4** | `fleet-t07`, `fleet-t08` | Reading machines over SSH, with its threat model; then background reading for the live view and the page |
| **M5** | `fleet-t09` | README, reference, architecture, spec, roadmap and both copies of the factory-ops skill |

```yaml
- id: fleet-t01
  goal: "Each factory on a machine is on one list: running a factory adds it, and factory fleet add and factory fleet remove change the list by hand"
  spec_refs:
    - "docs/plans/fleet.md#the-list"
    - "factory/config.py"
  depends_on: [polish-t12]
  non_goals:
    - "No view of the factories yet: fleet-t02 adds factory fleet --json and fleet-t04 plain factory fleet"
    - "No change to where a board lives or to what the registering commands do and print"
    - "No docs beyond this task's session entry: fleet-t09 writes them"
  acceptance:
    - "factory sync, run, start, land and web each list the factory they run in, as one file per board holding its name, board folder, checkout and GitHub repository"
    - "A board folder that came from FACTORY_HOME is not listed by those commands, and factory fleet add lists it"
    - "Running a factory again keeps one entry, moving its checkout updates that entry, and commands that register at the same time leave only whole entries"
    - "When the list can't be written, the command prints one warning on stderr and carries on with its own exit code"
    - "factory fleet add lists the factory of the checkout it is given, by default the current one, and refuses with a reason a folder without a factory config or a factory whose board doesn't exist yet"
    - "factory fleet remove takes a name or a board folder off the list and changes nothing in the board or the checkout; a name that two entries share is refused and both board folders are printed"
    - "The list is in ~/.local/state/factory/fleet, or in the folder FACTORY_FLEET names, and tests/conftest.py gives every test its own"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_fleet_list.py"
  risk: medium

- id: fleet-t02
  goal: "fleet.load reads the board of every listed factory into one model, and factory fleet --json prints it"
  spec_refs:
    - "docs/plans/fleet.md#the-model"
    - "factory/board.py"
  depends_on: [fleet-t01]
  non_goals:
    - "No change to board.load, to factory status or to any web page"
    - "No model names, no agents that factory land runs and no merging of boards that share a repository: fleet-t03 adds them"
    - "No docs beyond this task's session entry"
  acceptance:
    - "factory fleet --json prints the format number 1, the host, the time and, for each listed factory in name order, the fields in the plan's model table"
    - "Each factory's needs, running, landing, next, plans and spend equal what board.load returns for that board with the land setting of its own config"
    - "Loading opens every board read-only, writes nothing, and works in a folder that is not a git repository; the only process it starts is the one that reads the factory's own version"
    - "A factory whose board is missing, damaged or from another version, or whose config can't be read, is listed with the reason as one sentence and no board, and the other factories are unaffected"
    - "Every text in the model is free of control characters except newlines, so recorded text can't move a terminal's cursor or change its colours"
    - "fleet.from_json gives back the model fleet.to_json wrote, ignores fields it doesn't know, and refuses another format number with a reason that names it"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_fleet_boards.py"
  risk: medium

- id: fleet-t03
  goal: "The fleet model lists every running agent once, including the ones factory land runs, with the model it uses"
  spec_refs:
    - "docs/plans/fleet.md#agents"
    - "factory/land.py"
  depends_on: [fleet-t02]
  non_goals:
    - "No change to board.load or to what factory status, factory top and the Board page list as running"
    - "No new column in the database and no change to what a run records"
    - "No docs beyond this task's session entry"
  acceptance:
    - "A pull request whose gates or review factory land is running is an agent, with the words Running the gates or Reviewing to land, when the process in land.pid is alive and the run started after that file was written"
    - "A run that an earlier crash left without an outcome is never an agent"
    - "An agent names the model in the first line of its run's transcript, and has no model when there is no transcript, when it can't be read, or when it is outside the board folder"
    - "When two listed boards share a GitHub repository, a task one of them runs is one agent, shown for the board that runs it"
    - "When two listed boards share a GitHub repository, a need with the same task and the same reason is one need; different reasons stay two"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_fleet_agents.py"
  risk: medium

- id: fleet-t04
  goal: "Plain factory fleet prints every factory in one view: what needs you with a command you can paste, then each agent, then one line per factory"
  spec_refs:
    - "docs/plans/fleet.md#the-terminal-view"
    - "docs/plans/polish.md#terminal"
  depends_on: [fleet-t03]
  non_goals:
    - "No live view: fleet-t05 adds --watch"
    - "The samples in docs/plans/polish.md stay exact: factory status and factory top change only for a task id longer than 20 characters"
    - "No docs beyond this task's session entry"
  acceptance:
    - "terminal.fleet_view returns the plan's wide and narrow samples character for character, colour codes aside, for a model built with the values they show"
    - "On a terminal no line is wider than its columns, capped at 110, except a line that holds a command; when the output is not a terminal the layout is 100 wide and no text is cut"
    - "A command starts with cd and the factory's folder, quoted so that it can be pasted into a shell when the folder has spaces or quotes in it"
    - "A factory that can't be read has its reason on its line under Factories and is not counted in the totals"
    - "A task id of any length is followed by at least two spaces, here and in factory status and factory top"
    - "With nothing listed it prints No factories yet. and names factory sync and factory fleet add"
    - "factory fleet --no-color and NO_COLOR=1 print no escape byte"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_fleet_view.py"
    - "uv run pytest -q tests/test_terminal.py"
  risk: low

- id: fleet-t05
  goal: "factory fleet --watch keeps the view on screen and up to date until Ctrl-C"
  spec_refs:
    - "docs/plans/fleet.md#the-live-view"
    - "docs/plans/polish.md#factory-top"
  depends_on: [fleet-t04]
  non_goals:
    - "No keyboard control: Ctrl-C leaves, as in factory top"
    - "No change to what factory top draws"
    - "No docs beyond this task's session entry"
  acceptance:
    - "It draws through the same code as factory top: the alternate screen, lines overwritten in place, the cursor hidden, and both restored when it ends with Ctrl-C or an error"
    - "It reads the list and every board again for each frame, every 2 seconds or as --interval says, so a factory that is added, removed or can't be read for a while changes the next frame and never ends the view"
    - "A frame has at most the terminal's rows and ends with how many lines are not shown and that factory fleet prints them all"
    - "Its last line says when it was updated, how often, and that Ctrl-C leaves"
    - "--watch is refused with a reason when it is given with --json or when the output is not a terminal"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_fleet_watch.py"
    - "uv run pytest -q tests/test_top_view.py"
  risk: low

- id: fleet-t06
  goal: "factory web has an All factories page that matches its mockup and links to each factory's own page"
  spec_refs:
    - "docs/plans/fleet.md#the-web-page"
    - "docs/design/webui/fleet.html"
    - "docs/design/webui/README.md"
  depends_on: [fleet-t05]
  non_goals:
    - "No button, form or address on the page runs a command or changes a board"
    - "No change to the host, origin and token checks, to the content security policy or to the loopback address"
    - "Other pages change only by the new menu entry"
    - "No docs beyond this task's session entry"
  acceptance:
    - "/fleet shows the same needs, agents and factories as factory fleet, in the same order, with the mockup's structure and classes"
    - "The menu on every page has All factories when more than one factory is listed"
    - "A need shows its command with Copy, or a link when its next step is a page on GitHub"
    - "factory web writes its process and port to web.json in the board folder and removes the file when it stops; a factory has Open its board, and its tasks have links, only while that process is alive, and otherwise the command that starts its page"
    - "A factory that can't be read shows its reason and the rest of the page is unaffected"
    - "Text from every board is escaped, only http and https addresses become links, and the page has no style attribute"
    - "The page refreshes itself and works without JavaScript"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_web_fleet.py"
    - "uv run pytest -q tests/test_web_look.py"
  risk: medium

- id: fleet-t07
  goal: "factory fleet add --ssh lists another machine, and factory fleet shows that machine's factories, read over SSH"
  spec_refs:
    - "docs/plans/fleet.md#other-machines"
    - "docs/security.md#trust-boundaries"
  depends_on: [fleet-t06]
  non_goals:
    - "No command changes anything on the other machine, and nothing is installed or started there"
    - "No change to factory fleet --watch or to the All factories page: fleet-t08 adds machines to them"
    - "No password, key or token is asked for, read or stored: ssh uses the keys and the config you already have"
    - "No docs beyond docs/security.md and this task's session entry"
  acceptance:
    - "factory fleet add --ssh lists a machine only after it answers; otherwise it lists nothing and prints the reason ssh gave"
    - "The one remote command is factory fleet --json --local, run through ssh in batch mode so that it never waits for a question, and --local lists that machine's own factories and never another machine's"
    - "A host that starts with a dash, or has a character other than a letter, digit, dot, dash, underscore or at sign, is refused before ssh runs"
    - "factory fleet and factory fleet --json read every machine at the same time and wait at most 10 seconds in all"
    - "A machine that can't be reached, has no factory command, or answers with more than 5 MB or with anything but the model in format 1 is shown with the reason, and the other factories are unaffected"
    - "Such a machine's factories are shown as it last answered, with how long ago that was; its agents, needs and spend are neither shown nor counted"
    - "A factory on another machine is named with that machine, and its commands say to run them there"
    - "factory fleet remove forgets a machine and its last answer"
    - "docs/security.md describes what another machine can send, how it is checked, and that none of it is run"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_fleet_machines.py"
    - "uv run pytest -q tests/test_fleet_view.py"
  risk: high

- id: fleet-t08
  goal: "factory fleet --watch and the All factories page keep other machines up to date without ever waiting for one"
  spec_refs:
    - "docs/plans/fleet.md#machines-in-the-live-view-and-the-page"
  depends_on: [fleet-t07]
  non_goals:
    - "No change to the remote command, to its checks or to how long plain factory fleet waits"
    - "No machine is read by a page other than All factories"
    - "No docs beyond this task's session entry"
  acceptance:
    - "Each machine is read in the background every 15 seconds, with at most one ssh process for it at a time"
    - "A frame or a page shows each machine's newest answer at once, so a machine that never answers delays neither"
    - "A machine that hasn't answered yet says so, and one whose newest answer is more than 45 seconds old is shown as in fleet-t07, with its age"
    - "factory web reads machines only while All factories is open: it starts at the first request for the page and stops 60 seconds after the last one"
    - "When the live view or the server ends, no ssh process it started is left"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_fleet_machines_live.py"
    - "uv run pytest -q tests/test_fleet_watch.py tests/test_web_fleet.py"
  risk: medium

- id: fleet-t09
  goal: "The docs explain how to see every factory at once, on one machine and on several"
  spec_refs:
    - "docs/plans/fleet.md#docs"
    - "docs/reference.md#commands"
    - "docs/architecture.md#components"
    - "NEXT.md"
  depends_on: [fleet-t08]
  non_goals:
    - "No change to code other than the factory-ops skill's template"
    - "No edit to the history in docs/plans or docs/sessions"
  acceptance:
    - "The reference's Commands table has factory fleet with every option, and its web page section describes All factories"
    - "The architecture has a section on the fleet: the list and where it is kept, the model, what is never written or run, how a machine is read, and when an answer is too old to count"
    - "The README shows factory fleet and how to add a deployed box"
    - "Chapter 7 of the spec has factory fleet in its command map and a section on what it reads and shows"
    - "Both copies of the factory-ops skill answer what is running everywhere and how to add a machine"
    - "NEXT.md marks item 34 done and links the architecture's section, and item 6 says what stays open: one budget across boxes and hosted workspaces"
    - "docs/sessions/ has this task's entry"
  verification:
    - "uv run pytest -q tests/test_templates.py -k test_docs_describe_the_fleet"
    - "uv run pytest -q tests/test_templates.py"
  risk: low
```

Planned test additions, one new file per task, apart from `fleet-t09`:

| Task | New tests | What they assert |
|---|---|---|
| `fleet-t01` | `tests/test_fleet_list.py` | Which commands register, `FACTORY_HOME`, moves, races, a list that can't be written, add and remove |
| `fleet-t02` | `tests/test_fleet_boards.py` | The model against `board.load`, read-only access, every way a board can fail to load, cleaned text, the JSON round trip |
| `fleet-t03` | `tests/test_fleet_agents.py` | Land's runs, leftovers from a crash, model names, two boards on one repository |
| `fleet-t04` | `tests/test_fleet_view.py` | Both samples, widths, quoting, long ids, an empty list, no colour |
| `fleet-t05` | `tests/test_fleet_watch.py` | Frames, restoring the terminal, boards that come and go, refusals |
| `fleet-t06` | `tests/test_web_fleet.py` | The page against the model, the menu, `web.json`, escaping, no forms |
| `fleet-t07` | `tests/test_fleet_machines.py` | A fake `ssh` on `PATH`: its arguments, refusals, bad and oversized answers, time limits, the last answer |
| `fleet-t08` | `tests/test_fleet_machines_live.py` | A fake `ssh` that hangs: frames and pages stay fast, one process per machine, nothing left behind |
| `fleet-t09` | `test_docs_describe_the_fleet` in `tests/test_templates.py` | Each place the docs must describe the fleet |

`fleet-t06` also adds `/fleet` to the pages `tests/test_web_look.py` checks.

No task needs a secret, spends money outside its own run, or has to be done by hand. The check on two real machines is under [Verification](#verification) rather than in a contract, because the factory would rebuild a task it can't finish once a day.

`fleet-t07` is `risk: high`, so `factory land` leaves its merge to you: it is the first code that runs a command on another machine and reads the answer.

### Risks

1. **Polish stalls and holds this up.** `polish-t03` and `polish-t07` have each failed once at the tester's step limit, and seven more polish tasks wait on them. **Action:** get those two through first. If polish is put on hold, a plan change can move `fleet-t01`'s dependency to `polish-t05` and leave only `fleet-t06` waiting for `polish-t12`.
2. **Testers run out of steps.** 36 of 114 tester runs since 2026-12-14 hit the limit, mostly where many existing tests pin what changes. **Action:** each task has one new test file, and only `fleet-t06` has to edit another. The two screens reuse the code and styles polish leaves behind.
3. **Old information looks live.** A board from a machine that went to sleep could still say an agent is running. **Action:** an answer older than 45 seconds loses its agents, needs and spend, and says how old it is.
4. **Text from another machine attacks the terminal or the page.** Task notes hold output from agents and tools. **Action:** control characters are removed as the model is read, the page escapes every text, and nothing in an answer is ever run.
5. **Machines run different factory versions.** **Action:** the JSON has a format number, readers ignore fields they don't know, and another number is shown as a reason instead of a guess.
6. **Tests fill your real list with temporary factories.** **Action:** `tests/conftest.py` points every test at its own list, and a board folder set with `FACTORY_HOME` is listed only by hand. That covers the bench, the tag gate and experiments too.
7. **Watching doesn't stop an overspend.** Factories that share one provider account can still use up its credits together. **Action:** today's total is the first line of both views, and a shared limit is listed under [Notes](#notes--out-of-scope) as the next plan to consider.

---

## Background and Evidence

**One machine already runs several factories.** On 2026-12-31 the maintainer's laptop had three in use:

| | What was there |
|---|---|
| Boards | Three, for three repositories. One is outside `~/.local/share/factory/`, because its config sets `home:`, so listing that folder misses it. The folder also holds an empty `default` board and a folder with a cache and no board |
| Running | One worker, one `factory web`, and two `factory land --watch`, in different repositories |
| Needing attention | Two repositories had failed tasks. One task had failed because the model provider's credits had run out, which only that repository's own board showed |

**What exists.**

- `factory/board.py` turns one board into what needs you, what is running, what is landing and what is next, from the database and `worker.json` alone. It was written for one board, and takes the board's folder as an argument (`board.load(db, home, land, now)`).
- `DB(path, readonly=True)` in `factory/db.py` opens a board that another process is writing.
- `factory/terminal.py` lays a board out for a terminal.
- `factory/claims.py` and `factory/landstate.py` let boards on one repository share claims and land's records through GitHub. They don't cover different repositories, and they don't carry live progress or spend.

**What a throwaway prototype showed.** It read the three boards with `board.load`, read-only, and printed the view below in 0.3 seconds, including starting Python. It also found three things the contracts cover:

- Nothing lists the boards (`fleet-t01`).
- A running run has no model in the database: `runs.model` is filled in when the run ends. The first line of its transcript has it (`fleet-t03`).
- `terminal.py` gives a task id 22 columns, so a longer id runs into the text after it (`fleet-t04`).

**Earlier decisions this builds on.** [webui](webui.md) deferred "one page for every board", and roadmap item 6 left "one live view of every box" open. Its sketch was a server database. Reading each board where it is gives the same view with nothing to host, and keeps SQLite's rule that a board stays on a local disk.

## Design

```text
this machine                                   another machine
 factory sync/run/start/land/web                factory sync/run/start/land/web
        │ registers                                    │ registers
        ▼                                              ▼
 ~/.local/state/factory/fleet/                  ~/.local/state/factory/fleet/
   factories/*.json ── board, read-only           factories/*.json ── board, read-only
   machines/HOST.json                                    │
        │                                                │
        ▼                                                ▼
    fleet.load ◀── ssh HOST factory fleet --json --local ┘
        │
        ├── factory fleet [--json | --watch]
        └── factory web: /fleet
```

### The list

`factory/fleet.py` keeps the list in `~/.local/state/factory/fleet/`, or in `$FACTORY_FLEET`:

| File | Holds | Written by |
|---|---|---|
| `factories/KEY.json` | `name`, `home` (the board folder), `root` (the main checkout), `repository` (`owner/name` from `origin`, or nothing), `seen_at` | The five registering commands and `factory fleet add`. KEY is a hash of the board folder's real path |
| `machines/HOST.json` | `host`, `added_at` | `factory fleet add --ssh` |
| `answers/HOST.json` | The last good answer and when it came | `fleet-t07` |

- A file is written to a temporary name and then renamed, so a reader never sees half of one. One file per board means two commands never write the same file unless they run the same factory.
- An entry is rewritten only when something other than `seen_at` changed, or `seen_at` is more than a day old.
- `cli.main` registers after it has parsed the command and before it runs it. Registering asks git for the checkout and the origin once. Nothing that happens there can fail the command.
- A board folder from `FACTORY_HOME` is skipped. The tests, the bench, the tag gate and experiments all use one, and they come and go. To list such a board, run `factory fleet add` with the same `FACTORY_HOME`.
- An entry whose board has gone stays, with "Its board is gone" and `factory fleet remove NAME` as its reason, so that a disk that isn't mounted doesn't empty your list.

### The model

`fleet.load(now, local=False) -> Fleet`. `Fleet` has `host`, `at` and `factories`. Each `Factory` has:

| Field | Meaning |
|---|---|
| `name` | From the config. When two entries share a name, both get their board folder's name in brackets |
| `machine` | Empty for this machine, otherwise the host you added |
| `home`, `folder` | The board folder, and the checkout as you would type it in a shell: `~/git/app`, or the quoted full path when it needs quotes |
| `repository`, `version` | `owner/name` or nothing, and the factory version that read the board |
| `as_of` | When the board was read |
| `board` | The `board.Board` from `board.load`, or nothing |
| `agents` | Its running agents (see [Agents](#agents)). `fleet-t02` fills it from `board.running` |
| `error` | Why there is no board, or why it is old. One sentence from `board.sentence` |
| `web_port` | The port of its running `factory web`, or nothing (`fleet-t06`) |

`fleet.needs(fleet)` and `fleet.agents(fleet)` list the entries of every factory in name order, each in its board's own order, with the factory it came from.

The JSON is `{"format": 1, "host": …, "version": …, "at": …, "factories": […]}`, with the same names. Adding a field keeps the number. Removing one or changing its meaning raises it.

Every string is cleaned as the model is built and again as JSON is read: the control characters in U+0000–U+001F and U+007F–U+009F go, apart from the newline.

### Agents

An agent is a run without an outcome whose process is alive. `board.load` finds the ones a task's own process runs. `fleet-t03` adds the ones land runs:

| Found | Shown as |
|---|---|
| `board.running` | As it is, with the model |
| A run without an outcome, for a task `board.running` doesn't have, when the process in `land.pid` is alive and the run started after the file's modification time | Running the gates for a `gates` step, otherwise Reviewing to land. No steps, and no cost |

`_run_gates` in `factory/land.py` records two runs for one gating, so a task is listed once. Old boards have unfinished runs from crashes weeks ago, which is why the start time matters.

The model is the `model` of the transcript's first line, without its provider: `openrouter:z-ai/glm-5.3` is shown as `glm-5.3`. Only that line is read, and only from a file inside the board folder's `transcripts/`.

Two boards on one repository see the same task. Its own board has it as running. The other has a live claim, which `board.load` also lists as running, with the other board's host in `where`. When both boards are listed, the claim is dropped. Needs are compared by repository, task and reason.

### The terminal view

The samples are exact. At 100 columns:

```text
3 factories                                                           3 agents running   $0.98 today

Needs you  3
  software-factory
  ✗ trunk                         dev is red at 3fa9c1d: tests                                    3m
    Fix dev, or re-run the failed checks if they are flaky. Land merges nothing until dev is green.
  ! web-tools-t04                 CI fails on its head: tests                                    17m
    run cd ~/git/software-factory && factory run web-tools-t04
  storefront
  ✗ payment-provider-removal-t02  This request would exceed your available credits given your…   21h
    run cd ~/git/shop/storefront && factory run payment-provider-removal-t02

Running  3
  ▶ land-handoffs-t09             Building            ━━────────────────── 17 of 170    20m    $1.58
    software-factory, kimi-k3.1-pro. Running uv run pytest -q, quiet for 19m
  ▶ web-tools-t03                 Running the gates                                               3m
    software-factory
  ▶ checkout-smoke-t01            Reviewing           ━━━━━━━━━━━━━───────  38 of 60    11m    $2.48
    storefront, glm-5.3. Thinking

Factories  3
    search-index      worker ○ off     land ○ off       1 plan, 1 ready, 0 landing             $0.00
    software-factory  worker ● up 4h   land ● on        9 plans, 3 ready, 9 landing    $0.33 of $100
    storefront        worker ○ off     land ● on        8 plans, 2 ready, 1 landing            $0.65

factory fleet --watch keeps this on screen.
```

At 64 columns:

```text
3 factories                       3 agents running   $0.98 today

Needs you  3
  software-factory
  ✗ trunk                 dev is red at 3fa9c1d: tests        3m
    Fix dev, or re-run the failed checks if they are flaky. Land
    merges nothing until dev is green.
  ! web-tools-t04         CI fails on its head: tests        17m
    run cd ~/git/software-factory && factory run web-tools-t04
  storefront
  ✗ payment-provider-removal-t02  This request would excee…  21h
    run cd ~/git/shop/storefront && factory run payment-provider-removal-t02

Running  3
  ▶ land-handoffs-t09     Building, 17 of 170         20m  $1.58
    software-factory, kimi-k3.1-pro. Running uv run pytest -q,…
  ▶ web-tools-t03         Running the gates                   3m
    software-factory
  ▶ checkout-smoke-t01    Reviewing, 38 of 60         11m  $2.48
    storefront, glm-5.3. Thinking

Factories  3
    search-index                                           $0.00
      worker ○ off     land ○ off
      1 plan, 1 ready, 0 landing
    software-factory                               $0.33 of $100
      worker ● up 4h   land ● on
      9 plans, 3 ready, 9 landing
    storefront                                             $0.65
      worker ○ off     land ● on
      8 plans, 2 ready, 1 landing
```

Rules, where they differ from [polish's terminal layout](polish.md#terminal):

- **The id column** is as wide as the longest id shown plus two, and at least 22. Below 80 columns it stays 22, and a longer id pushes its text along.
- **Needs you** is grouped by factory, in name order, and keeps each board's own order inside a group.
- **A command** is on its own line, from the fourth column, and is never cut. It starts with `cd` and the folder, so it can be pasted from anywhere.
- **The second line of an agent** has its factory, its model when known, what it is doing, and how long it has been quiet once that is 2 minutes or more.
- **Below 80 columns** the bar goes, the steps follow the words, and each factory takes three lines.
- **A plan count** is of open plans. Spend under Factories is today's, like the total. Both count from 00:00 UTC, as the worker's budget does.
- **A factory that can't be read:** `    old-app           ✗ its board is from another version: no such column: trunk`
- **Another machine:** the first line becomes `4 factories on 2 machines`, the factory is `software-factory on devbox`, and its commands read `on devbox run cd ~/software-factory && factory run web-tools-t04`. If it can't be reached, its line under Factories is `    software-factory on devbox  ✗ can't be reached: Connection timed out. As it was 12m ago:` followed by its counts on the next line.

### The live view

`factory fleet --watch [--interval SECONDS]` draws with the code `polish-t05` writes for `factory top`. If that code is still inside `cmd_top`, `fleet-t05` moves it into a function both commands call. The last line is `Updated 12:00:03, every 2s. Ctrl-C to leave.`

### The web page

The mockup is [fleet.html](../design/webui/fleet.html). It uses only classes `style.css` already has.

- `/fleet` is served by every `factory web`. The header still belongs to the factory that serves it. Board and Plans stay the only two pages in the navigation, as polish decided, and All factories is in the `•••` menu.
- The heading counts what needs you, like the Board. The line below counts agents, factories, machines and today's spend.
- `factory web` writes `web.json` (`pid`, `port`, `started_at`) in its board folder. A link to another factory's page is `http://127.0.0.1:PORT/`, and it is shown only while that process is alive. These are the only links to another port. They open a page and carry no token.
- The page asks for a refresh every 5 seconds.

### Other machines

`factory fleet add --ssh HOST` takes anything `ssh` takes as a destination without options: a name from `~/.ssh/config`, or `user@host`. The command is:

```sh
ssh -o BatchMode=yes -o ConnectTimeout=5 -- HOST 'PATH="$HOME/.local/bin:$PATH" factory fleet --json --local'
```

- It runs without a shell on this side, with no standard input. It is stopped, with its whole process group, when the 10 seconds are up or the answer passes 5 MB.
- `--local` leaves out machines, so two machines that list each other don't ask each other for ever.
- `PATH` is set because a command run over SSH doesn't read the login profile, and `factory deploy` installs into `~/.local/bin`.
- `BatchMode` means ssh fails instead of asking about an unknown host key or a password. Connect once by hand first.
- A box made by `factory deploy` registers its factory when the deploy runs `factory sync` on it.

**What the other machine is trusted with.** You can already log in to it, so the risk runs the other way: its answer holds text written by agents and tools. The answer is parsed as JSON into the model's fields and types, and anything else is refused. Text is cleaned, and only ever shown. Its `folder` and commands are printed for you to run there, and never run or turned into a link here.

### Machines in the live view and the page

One thread for each machine reads it, waits 15 seconds, and reads it again. It keeps the newest answer in memory and in `answers/HOST.json`. Frames and requests take what is there. The live view starts the threads when it starts. `factory web` starts them at the first request for `/fleet`, and they stop when 60 seconds pass without another.

### Docs

`fleet-t09` writes the architecture's "Every factory at once" section, and the other docs link to it. Its test checks for what a reader needs, such as the options, the files, the 45 seconds and the example for a deployed box, rather than for exact sentences.

## Files Changed

| File | Change |
|---|---|
| `factory/fleet.py` | New: the list, the model, JSON, and reading machines |
| `factory/cli.py` | `factory fleet` with `add` and `remove`; registering in `main`; `web.json` in `cmd_web` |
| `factory/terminal.py` | `fleet_view`; the id column's width becomes a parameter of the line helpers |
| `factory/web/server.py`, `factory/web/views.py` | `/fleet` and its menu entry |
| `docs/design/webui/fleet.html`, `docs/design/webui/README.md` | The mockup, added with this plan |
| `tests/conftest.py` | Every test gets its own list |
| `tests/` | The new files under [Task Contracts](#task-contracts) |
| `docs/security.md` | The boundary with another machine |
| `README.md`, `docs/reference.md`, `docs/architecture.md`, `docs/spec/07-spec.txt`, `NEXT.md` | How to use it and how it works |
| `.claude/skills/factory-ops/`, `factory/templates/skills/factory-ops/` | The same, in both copies |

## Test Plan

### Unit tests

The table under Task Contracts has each new file and what it asserts. Boards are built with the helpers in `tests/test_board.py`, and the samples are checked the way `tests/test_terminal.py` checks polish's.

### End-to-end tests

This repository sets no `e2e`. The terminal tests go through `cli.main`, and the web tests through `App.handle`, the entry points people use. SSH is a fake `ssh` program on `PATH`, like the one in `tests/test_deploy.py`, so no test needs a network.

## Verification

- `uv run pytest -q` passes.
- On a machine with at least two factories: `factory fleet` shows both, and every command it prints works when it is pasted into a new terminal.
- `factory fleet --watch` beside `factory top` in each repository: the same agents, steps and costs.
- `factory web`, then All factories, beside the mockup at 1280 and 390 pixels wide, with the keyboard only and with JavaScript off.
- With a second machine, by hand once `fleet-t08` is merged: add it, watch an agent run there, disconnect it, and check that its agents go within a minute and its age is shown.

## Cross-Workstream Coordination

- **Depends on:**
  - [polish](polish.md) `polish-t12`, its last task. This plan uses polish's board model, terminal renderer, live drawing, page frame and stylesheet.
  - [land-handoffs](land-handoffs.md) and [devbox](devbox.md) (shipped parts): land's shared records and the claims decide what needs you and what runs on another board.
- **Required by:** none yet.
- **Related:**
  - [deploy](deploy.md). A deployed box is the first machine to add.
  - [webui](webui.md) deferred one page for every board, which is `fleet-t06`.
  - NEXT.md item 6. This gives it one live view of every box. One budget across boxes and hosted workspaces stay open there.
- **Shares files with:** [web-tools](web-tools.md) and [wiki](wiki.md) (`cli.py`, the docs, the factory-ops skill). They change other functions.

## Notes / Out of Scope

- **Shared limits.** One daily budget and one cap on running agents across factories would change how every worker starts a task. The list and the model here are what it would need. It is the next plan to consider.
- **Acting from the view.** Stop, hold, requeue and run for any factory, from one place. Until then the view prints the commands.
- **A hosted server or a shared database,** with accounts. It would be needed for people who can't reach each other's machines over SSH.
- **History.** The view shows now and today. `factory stats` measures one board over time, and adding boards together can come later.
- **Starting, updating or removing factories,** on this machine or another. `factory init` and `factory deploy` do that.
- **Notifications** when a factory needs you.
- **Windows,** and machines that can only be reached by something other than SSH.
