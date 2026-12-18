# Plan: The tag gate

**Status:** Planned (2026-12-14). Workstream scoped; awaiting kickoff. Roadmap: [NEXT.md item 31](../../NEXT.md#31-nothing-checks-a-release-end-to-end-with-real-models).

## Plan at a Glance

**Problem:** Nothing checks that a release of the factory still works end to end with real models before it is tagged. CI's end-to-end test uses scripted models. The live smoke uses real models but builds one small Python function, only when someone starts it, and never runs the lander or the promotion. A tag can publish a factory whose prompts or models no longer produce working software.

**Goal:** When this workstream is complete, every push to `main` runs a *tag gate* on GitHub. Using the models it ships with, the factory takes a three-task plan for a small notes app, with a REST backend and a browser frontend, from an empty project to its release branch. It builds each task, lands the pull requests with the real lander, and promotes. Then checks the agents never saw test the app. A release tag publishes only if its commit passed. One command runs the same thing on your machine, and you can start it on `dev` by hand.

**In scope:** the notes project and its hidden checks; a local stand-in for GitHub, so a run needs no real repository; a `factory tag-gate` command capped at $10 by default; the GitHub workflow and the release workflow's check; docs; one calibrating live run.

**Out of scope:** replacing the live smoke or changing branch protection; running the gate on pull requests or a schedule; frameworks or packages in the app; ranking flows or models.

**Approach:**
1. Ship the notes project: its plan, starting files, hidden checks and a reference solution that proves the checks can pass.
2. Build a local stand-in that answers the factory's GitHub calls from a local git origin and runs the project's tests as its CI.
3. Add `factory tag-gate`, which runs sync, run, land and promote in a throwaway directory within a spend cap, merges the promotion and scores the result.
4. Run it on GitHub on pushes to `main` and by hand, and have the release workflow require it.
5. Document it, then run it live once to check the budget.

**First task:** `tag-gate-t01`, the notes project and its hidden checks. Everything else runs it, and it needs no model or network.

> **Reading guide:** Start here for the purpose and scope. Read **Execution Plan** for sequencing and review boundaries, **Task Contracts** for factory-executable work, and **Design** plus the remaining sections for implementation detail.

---

## Execution Plan

### Locked Decisions

| Decision | Choice |
|---|---|
| When it runs, and what it gates | **On every push to `main`, and by hand on any branch.** A promotion merge is a push to `main`, so each release candidate runs once. `gh workflow run tag-gate.yml --ref dev` gives early feedback. The release workflow publishes a `v*` tag only when the tagged commit has a successful `tag gate` check run. People still make (and sign) tags |
| What the factory builds | **A notes app with only the Python standard library and plain JavaScript.** A REST service (`http.server`, `sqlite3`) and a browser frontend it serves, with no build step and no packages. The agents' sandbox has no network, so nothing has to be installed, and a failure points at the factory rather than at a package |
| How much of the factory it drives | **The whole lifecycle with real models.** `factory sync`, `factory run <plan>` (with a task stacked on two open PRs), `factory land` passes with the real lander and its fix flows, and `factory promote`. Then the gate merges the promotion PR as a person would, and scores `main`. All against a throwaway local origin and a GitHub stand-in that ships with the factory, never real GitHub |
| Budget | **$10 per run by default.** `--max-cost` changes it, as does the workflow's `max_cost` input when started by hand. The gate reads the spend from the run's own board and stops what runs once the cap is passed |
| Models | **The invoking project's.** The notes project's config takes `models`, `max_steps`, `flow` and `flows` from the project the gate runs from, and `--model` overrides every role. On this repository the gate tests the pinned models it ships with |
| Pass rule | **All or nothing.** It passes only when `factory land` merged all three tasks, the promotion merged, every hidden check passes on `main`, and the spend stayed within the cap. Otherwise it names the step that failed |
| Isolation | **The factory's own sandbox.** Agents, the stand-in's CI and the hidden checks run in bubblewrap without network. The host's `node` is mounted read-only. Steps never see a GitHub token |

### Milestones

| # | Outcome | Exit criteria | Parallelizable with |
|---|---|---|---|
| **M1** | The notes project ships with hidden checks that fail at its start and pass on its reference solution | The t01 tests in `tests/test_tag_gate_project.py` pass | M2 |
| **M2** | A local stand-in answers the factory's GitHub calls from a local origin and runs the project's tests as CI | The t02 tests in `tests/test_tag_gate_github.py` pass | M1 |
| **M3** | `factory tag-gate` runs the lifecycle within a cap and scores it | The t03 tests in `tests/test_tag_gate.py` pass, including a scripted-model run that passes and one that fails on a hidden check | — |
| **M4** | GitHub runs the gate on `main` and by hand, and a release waits for it | The t04 tests in `tests/test_ci_workflows.py` pass | M5 (after M3) |
| **M5** | The docs say how to run the gate, read a failure and tag a release | `test_docs_describe_the_tag_gate` passes | — |
| **M6** | One live run on GitHub and one local run pass, and the cap is checked against them | The t06 session entry records both runs | — |

**Sequence:** `M1 ∥ M2 → M3 → M4 → M5 → M6`.

### Task Contracts

| Milestone | Task IDs | Coverage |
|---|---|---|
| **M1** | `tag-gate-t01` | `factory/tag_gate/notes/` (starting files, plan, hidden checks, solution), `factory/tag_gate/project.py`, new `tests/test_tag_gate_project.py` |
| **M2** | `tag-gate-t02` | `factory/tag_gate/github.py`, new `tests/test_tag_gate_github.py` |
| **M3** | `tag-gate-t03` | `factory/tag_gate/run.py`, the `tag-gate` subcommand in `factory/cli.py`, new `tests/test_tag_gate.py` |
| **M4** | `tag-gate-t04` | New `.github/workflows/tag-gate.yml`; `release.yml`'s `tag gate passed` job; the dry run in `ci.yml`'s package job; tests in `tests/test_ci_workflows.py` |
| **M5** | `tag-gate-t05` | `README.md`, `docs/reference.md`, `docs/architecture.md`, both copies of the factory-ops skill, `NEXT.md`; a test in `tests/test_templates.py` |
| **M6** | `tag-gate-t06` | By hand: a live run on GitHub and one locally, recorded in a session entry |

```yaml
- id: tag-gate-t01
  goal: "The factory ships a small notes project for the tag gate: its starting files, a three-task plan for a REST backend and a browser frontend, hidden checks kept outside the project, and a reference solution, with offline helpers that materialize the project into a fresh origin and score a commit against the hidden checks"
  spec_refs:
    - "docs/plans/tag-gate.md#the-notes-project"
    - "factory/bench/cases.py"
  depends_on: []
  non_goals:
    - "Running a model, the factory pipeline or gh"
    - "Third-party Python packages or npm packages anywhere in the project, its checks or its solution"
    - "Adding the project to factory bench's shipped cases, or changing factory/bench/"
    - "The GitHub stand-in and the tag-gate command (tag-gate-t02, tag-gate-t03)"
  acceptance:
    - "New directory factory/tag_gate/notes/ holds repo/ (the starting files), hidden/ (the hidden checks) and solution/ (files that, copied over the starting files, complete all three of the project's tasks). They ship in the wheel as part of the factory package. New factory/tag_gate/__init__.py makes the package"
    - "repo/ holds README.md, AGENTS.md, .factory/config.yaml, docs/plans/notes.md, notes/__init__.py, tests/__init__.py, tests/test_smoke.py and tests/smoke.test.mjs. AGENTS.md says the project uses only the Python standard library and plain JavaScript modules, with no build step and no packages, and where the backend (notes/), the frontend (web/) and the tests (tests/) live and how they run"
    - "repo/.factory/config.yaml sets name notes, plans docs/plans/*.md, trunk dev, and a land block with release main, method squash, require_checks true, max_holds 1 and max_fixes 1. It sets test_paths tests/**, no session log, no e2e gate, and two unit_tests: `python3 -m unittest discover -q -s tests -t .` and `node --test tests/*.test.mjs`"
    - "repo/docs/plans/notes.md is a plan whose three contracts validate under that config. notes-t01 is the REST API in notes/ with tests/test_api.py. notes-t02 is web/notes.js, web/app.js and web/index.html with tests/notes.test.mjs, and has no dependency. notes-t03 has the server serve web/ at /, with tests/test_served.py and a README section on running the app, and depends on notes-t01 and notes-t02. Their acceptance states the endpoints, status codes, JSON fields, module exports and page elements listed in the Notes project section of docs/plans/tag-gate.md, which is everything the hidden checks test, and their risk is low or medium"
    - "hidden/ holds the tag_gate_hidden package: test_api.py and test_served.py (Python unittest, each starting `python3 -m notes.server --port PORT --db PATH` on a free port and stopping it) and notes.test.mjs (node:test with a fake fetch). The hidden commands are `python3 -m unittest -v tag_gate_hidden.test_api tag_gate_hidden.test_served` and `node --test tag_gate_hidden/notes.test.mjs`"
    - "New factory/tag_gate/project.py has materialize(dest, config_overrides) and score(origin, ref, sandbox, commands). materialize builds dest/origin.git, a bare repository whose main and dev branches hold one starting commit with a fixed author, committer and dates, and a checkout dest/notes on dev whose origin remote is that repository. It merges config_overrides into .factory/config.yaml before making that commit. score clones the origin at ref into a scratch directory, copies hidden/ in, runs each of the given hidden commands through the given sandbox, and returns each command with pass or fail and its output. Nothing from hidden/ or solution/ is ever written to the origin or the checkout"
    - "Materializing twice with the same overrides gives the same starting commit sha. At the starting commit both unit_tests commands pass and every hidden command fails. With solution/ copied over the starting files and committed, both unit_tests commands and every hidden command pass"
    - "New tests/test_tag_gate_project.py holds the tests named in the verification commands. A test runs its node commands only when node is on PATH and runs the rest either way, so no test is skipped as a whole"
    - "docs/sessions/ has this task's session log entry, as the project rules require"
  verification:
    - "uv run pytest -q tests/test_tag_gate_project.py::test_materialize_gives_the_same_starting_commit_twice tests/test_tag_gate_project.py::test_the_notes_plan_validates_under_its_own_config tests/test_tag_gate_project.py::test_hidden_checks_fail_on_the_starting_commit tests/test_tag_gate_project.py::test_hidden_checks_pass_on_the_reference_solution tests/test_tag_gate_project.py::test_hidden_files_never_reach_the_origin"
    - "uv run pytest -q tests/test_bench.py"
  risk: medium

- id: tag-gate-t02
  goal: "A local stand-in for GitHub, shipped with the factory, answers the gh calls the factory makes against a local bare origin: pull requests follow their branches in the origin, merges change the origin, mergeability comes from a trial merge, and each commit's checks come from running the project's unit tests at that commit"
  spec_refs:
    - "docs/plans/tag-gate.md#the-github-stand-in"
    - "tests/conftest.py"
  depends_on: []
  non_goals:
    - "Changing tests/conftest.py's FAKE_GH or the tests that use it"
    - "Reaching github.com or any network service"
    - "Human reviews, line comments, GitHub Actions or anything else the factory does not call"
    - "The tag-gate command (tag-gate-t03)"
  acceptance:
    - "New factory/tag_gate/github.py has install(bin_dir, state, origin, ci_commands, sandbox_config, sandboxed). It writes an executable bin_dir/gh that runs the stand-in with the current Python interpreter, and it creates the state file. The repository is local/notes, its default branch is main, and the user is `you` with admin permission"
    - "The stand-in answers every gh subcommand and API path that tests/conftest.py's FAKE_GH answers, with the same output shapes and exit codes. That includes --json field selection, --paginate, issue comments, review and comment listings, PATCH of a PR's base, title and body, and the PUT merge with its sha guard and the merge, squash and rebase methods"
    - "A PR's headRefOid, commits and files are read from the origin at the time of the call, so a push to the PR's branch (a rework, a restack or a fix) moves the PR with no other call. A merge changes the base branch in the origin, as GitHub does, and the merged PR reports its merge commit and mergedAt"
    - "mergeable and mergeStateStatus come from a trial merge of the head into the base in a scratch clone: CONFLICTING and DIRTY when it conflicts; MERGEABLE and BEHIND when it merges cleanly but the base's tip is not in the head's history; MERGEABLE and CLEAN otherwise"
    - "A commit's check runs are one run named `ci`. On the first request for a commit, the stand-in runs ci_commands in a scratch clone at that commit, in the factory's sandbox without network when sandboxed is true, with a limit of 600 seconds per command, and caches the result in the state. The run is COMPLETED with conclusion SUCCESS when every command passed and FAILURE otherwise, and its job log endpoint returns the commands' output. A PR's statusCheckRollup reports the same run for its head. The commit status endpoint reports no statuses"
    - "Every call holds an exclusive lock on the state file while it reads and writes it, so factory processes running at once never lose a PR, comment or merge. Every call is recorded in the state. A call the stand-in does not answer prints `gh stand-in: unsupported call:` and its arguments to stderr, is recorded under unsupported in the state, and exits 2"
    - "New tests/test_tag_gate_github.py holds the tests named in the verification command. They run the installed gh as a subprocess against a bare origin made in the test, with sandboxed false"
    - "docs/sessions/ has this task's session log entry, as the project rules require"
  verification:
    - "uv run pytest -q tests/test_tag_gate_github.py::test_a_pr_follows_its_branch_in_the_origin tests/test_tag_gate_github.py::test_a_merge_changes_the_base_branch_in_the_origin tests/test_tag_gate_github.py::test_conflicting_and_behind_prs_are_reported tests/test_tag_gate_github.py::test_checks_run_the_project_commands_once_per_commit tests/test_tag_gate_github.py::test_unsupported_calls_fail_loudly tests/test_tag_gate_github.py::test_concurrent_calls_keep_every_pr"
  risk: medium

- id: tag-gate-t03
  goal: "`factory tag-gate` takes the notes project from its starting commit to a merged release with real models, through the factory's own commands, in a throwaway directory with a local origin and the GitHub stand-in, within a spend cap. It passes only when factory land landed every task, the promotion merged and every hidden check passes on main"
  spec_refs:
    - "docs/plans/tag-gate.md#the-tag-gate-command"
    - "tests/test_dev_lifecycle.py"
  depends_on: [tag-gate-t01, tag-gate-t02]
  non_goals:
    - "Calling real GitHub, pushing anywhere but the run's own origin, or passing on a GitHub token"
    - "Changing what factory sync, run, land or promote do"
    - "Copying the invoking project's prompt overrides (.factory/agents/) or guidance files into the notes project"
    - "Retrying a failed run, or partial credit"
    - "GitHub workflows and docs (tag-gate-t04, tag-gate-t05)"
  acceptance:
    - "`factory tag-gate` takes --max-cost USD (default 10, greater than 0), --out DIR (default the invoking board's FACTORY_HOME/tag-gate/ followed by a UTC timestamp), --model (overrides every role's model), --timeout MINUTES (default 90), --dry-run and --no-sandbox"
    - "Preflight comes first. It checks the provider key of every model the run will use, git, python3, bwrap unless --no-sandbox, and node when the project's unit_tests or hidden commands use it. When any is missing it prints each missing item and exits 2 before writing anything or calling a model"
    - "The run materializes the notes project into --out (tag-gate-t01). The project's config takes models, max_steps, flow and flows from the invoking project's effective config, with --model applied. It mounts the host's node installation (the parent of the directory holding the resolved node binary) read-only in the sandbox and puts that bin directory on the sandbox PATH. The gate installs the stand-in (tag-gate-t02) in --out/bin, with the project's unit_tests as its CI"
    - "Every step runs the factory's CLI as a child process (`python -m factory.cli` with the gate's own interpreter) in the project's checkout. FACTORY_HOME is --out/home, --out/bin comes first on PATH, GH_TOKEN, GITHUB_TOKEN, GH_HOST and GH_ENTERPRISE_TOKEN are removed, and the git identity is fixed. --model and --no-sandbox go to every step that takes them"
    - "The steps run in this order. sync. run notes, with --max-cost set to what is left of the budget. land passes until all three tasks are merged: before each pass the gate waits until no task on the board is running, land's background fixes included, and it fails as stuck after two passes in a row that changed nothing on the board. promote. Then the gate merges the promotion PR through the stand-in with a merge commit, as a person would. Last, it scores main with the hidden checks in the sandbox. The gate never merges a task PR itself"
    - "While a step runs, the gate reads the run's board spend (the sum of every run's cost) every 5 seconds. When the spend passes --max-cost, or the run passes --timeout, it stops the step and any task run the step started, and fails as over_budget or timed_out"
    - "It writes --out/summary.json and --out/summary.md and prints the markdown. The summary gives passed or failed, and the failed step: preflight, sync, run, land, stuck, promote, merge, checks, over_budget or timed_out. It gives each task's status, builds, cost, PR and lander verdicts, the total spend against the cap and the elapsed time. It gives each hidden command's outcome, with the end of its output when it failed, the paths of the board and the logs, and any unsupported gh call the stand-in recorded. The exit code is 0 when the run passed, 1 when it failed and 2 for a failed preflight"
    - "--dry-run reports each preflight item as ok or missing without stopping. It materializes the project, validates its plan, and prints the steps, each role's model and the budget. It calls no model and never runs the stand-in, and it exits 0 when the project materialized and its plan validated"
    - "New tests/test_tag_gate.py holds the tests named in the verification commands. The lifecycle tests run the gate with scripted models in this process through a launch seam, as tests/test_dev_lifecycle.py runs a plan: each builder writes the solution files for its task, and the lander merges. When node is not on PATH they leave the node commands out of the CI and hidden commands, so no test is skipped as a whole"
    - "docs/sessions/ has this task's session log entry, as the project rules require"
  verification:
    - "uv run pytest -q tests/test_tag_gate.py::test_preflight_names_what_is_missing_before_spending tests/test_tag_gate.py::test_dry_run_spends_nothing_and_lists_the_steps tests/test_tag_gate.py::test_the_gate_stops_a_step_past_the_budget tests/test_tag_gate.py::test_steps_never_see_a_github_token"
    - "uv run pytest -q tests/test_tag_gate.py::test_the_gate_passes_when_the_factory_lands_a_working_app tests/test_tag_gate.py::test_the_gate_fails_when_a_hidden_check_fails"
    - "uv run pytest -q tests/test_dev_lifecycle.py tests/test_tag_gate_project.py tests/test_tag_gate_github.py"
  risk: high

- id: tag-gate-t04
  goal: "GitHub runs the tag gate on every push to main and by hand on any branch with a $10 default cap; the release workflow publishes a tag only when its commit has a successful `tag gate` check run; and CI's package job dry-runs the gate from the built wheel"
  spec_refs:
    - "docs/plans/tag-gate.md#on-github"
    - ".github/workflows/live-smoke.yml"
    - ".github/workflows/release.yml"
  depends_on: [tag-gate-t03]
  non_goals:
    - "Changing the live smoke workflow, the test or end-to-end jobs, or branch protection"
    - "Running the tag gate on pull requests or on a schedule"
    - "Creating, signing or pushing tags from a workflow"
    - "Adding the OPENROUTER_API_KEY repository secret, which the live smoke already uses"
  acceptance:
    - "New .github/workflows/tag-gate.yml is named `tag gate`. It runs on push to main and on workflow_dispatch with one input, max_cost (USD, default `10`). Its permissions are contents: read, and its concurrency group is the workflow and the ref, with cancel-in-progress true. Its one job is named `tag gate`, with timeout-minutes 120"
    - "The job checks out the ref, installs bubblewrap as ci.yml does, sets up uv, and sets up Node.js 22 with actions/setup-node. It then runs `uv run --locked factory tag-gate` with --max-cost from MAX_COST and --out under RUNNER_TEMP. MAX_COST is the input, or 10 on a push, passed through env and never written into the script with ${{ }}. OPENROUTER_API_KEY comes from the repository secret of that name, in that step's env only, and the step sets a git identity as live-smoke.yml does"
    - "After the gate step, also when it fails, the job appends summary.md to the job summary when the file exists, and uploads the --out directory as an artifact named `tag-gate`"
    - "release.yml gets a job named `tag gate passed` with permissions contents: read and checks: read. It reads the check runs named `tag gate` on the tagged commit through gh api with the workflow's token, and fails unless the newest one completed with conclusion success. Its failure message says the tag gate has not passed on that commit, and gives the command to start it on main and the command to re-run the release once it is green. The publish job needs both verify and this job"
    - "ci.yml's package job runs the installed wheel's `factory tag-gate --dry-run` in the release-smoke repository after `factory init`, so the notes project and its hidden checks are known to ship in the wheel"
    - "tests/test_ci_workflows.py holds the new tests named in the verification command"
    - "docs/sessions/ has this task's session log entry, as the project rules require"
  verification:
    - "uv run pytest -q tests/test_ci_workflows.py::test_the_tag_gate_runs_on_pushes_to_main_and_by_hand tests/test_ci_workflows.py::test_the_tag_gate_keeps_its_input_and_secret_out_of_scripts tests/test_ci_workflows.py::test_a_release_publishes_only_after_the_tag_gate_passed tests/test_ci_workflows.py::test_the_package_job_dry_runs_the_tag_gate_from_the_wheel"
    - "uv run pytest -q tests/test_ci_workflows.py"
  risk: medium

- id: tag-gate-t05
  goal: "The docs explain the tag gate: what it builds and checks, how to run it locally and on GitHub, what it costs, how to read a failure, and how a release is tagged once it passes; NEXT.md marks item 31 done"
  spec_refs:
    - "docs/plans/tag-gate.md"
  depends_on: [tag-gate-t03, tag-gate-t04]
  non_goals:
    - "Changing code, workflows or docs/spec/"
    - "Changing the live smoke's docs beyond one sentence on how it differs from the tag gate"
  acceptance:
    - "README.md has a section headed `## Run the tag gate`. It says what the gate does: the notes project, its three tasks, sync, run, land, promote, the promotion merge and the hidden checks. It says the gate needs the configured models' keys (OPENROUTER_API_KEY on this repository), bwrap and node. It covers the $10 default cap and --max-cost, --dry-run, and where the summary and logs are written"
    - "The same section covers GitHub. The gate runs on every push to main, and `gh workflow run tag-gate.yml --ref dev`, optionally with `-f max_cost=…`, runs it by hand. The job summary and the `tag-gate` artifact show the result. A release goes in this order: merge the promotion PR, wait for `tag gate` to pass on main's head, tag that commit and push the tag, and re-run the release workflow if the tag was pushed before the gate passed. One sentence says how the live smoke differs"
    - "docs/reference.md's commands table has a `factory tag-gate` row with its flags. docs/architecture.md has a section headed `## The tag gate` that describes the run directory, the stand-in, the steps, the budget and timeout, the pass rule and the release check"
    - "The factory-ops skill in .claude/skills/factory-ops/SKILL.md and factory/templates/skills/factory-ops/SKILL.md, kept identical, has request rows for running the tag gate, and for a failed tag gate or a release that waits for one"
    - "NEXT.md's item 31 row is marked done with a link to the architecture section, and its section says Done"
    - "tests/test_templates.py holds the new test named in the verification command"
    - "docs/sessions/ has this task's session log entry, as the project rules require"
  verification:
    - "uv run pytest -q tests/test_templates.py::test_docs_describe_the_tag_gate"
    - "uv run pytest -q tests/test_templates.py"
  risk: low

- id: tag-gate-t06
  goal: "A maintainer runs the tag gate live once on GitHub and once locally, checks that the $10 cap fits, and records the cost, time and outcome of each run and any gh call the stand-in did not answer"
  spec_refs:
    - "docs/plans/tag-gate.md#verification"
  depends_on: [tag-gate-t05]
  non_goals:
    - "Code changes, apart from a new default cap if the runs show $10 does not fit"
    - "Running the gate more often than calibration needs"
  acceptance:
    - "The tag gate workflow started by hand on dev finishes with the `tag gate` check green. Its job summary shows the three tasks merged by the lander, the promotion merged and every hidden check passed"
    - "A local run of the tag-gate command, from a checkout of dev with the provider key set, passes too"
    - "docs/sessions/ has an entry for tag-gate-t06 that records, for each run, the commit, the models, the total spend, the elapsed time, each task's builds and cost, the lander's verdicts and any unsupported gh call the stand-in recorded. When either run spent more than $8, the entry says so, and the same change raises the default cap in tag-gate.yml, the command and the README"
  verification:
    - "ls docs/sessions | grep -q 'tag-gate-t06'"
  risk: low
```

Planned test additions:
- **t01:** `tests/test_tag_gate_project.py` (new): `test_materialize_gives_the_same_starting_commit_twice`, `test_the_notes_plan_validates_under_its_own_config`, `test_hidden_checks_fail_on_the_starting_commit`, `test_hidden_checks_pass_on_the_reference_solution`, `test_hidden_files_never_reach_the_origin`.
- **t02:** `tests/test_tag_gate_github.py` (new): the six tests in its verification command.
- **t03:** `tests/test_tag_gate.py` (new): the six tests in its verification commands.
- **t04:** four new tests in `tests/test_ci_workflows.py`.
- **t05:** `test_docs_describe_the_tag_gate` in `tests/test_templates.py`.

Every named test is new and fails before its task, because its module, workflow or section doesn't exist yet. That gives strict's red check something to turn red. Each filter selects exactly the named tests. t01's second command reruns the bench suite, because the notes project sits beside the bench's shipped fixtures in the package.

`tag-gate-t06` is done by hand: it spends money and starts a workflow with `gh`, which the factory refuses. Push its session entry on `factory/tag-gate-t06` so `factory status --refresh` adopts the PR.

Prerequisite for `tag-gate-t04` and `tag-gate-t06`: the `OPENROUTER_API_KEY` Actions repository secret, which the live smoke already set up.

### Risks

1. **The budget is too tight for the full lifecycle.** Three tasks, three lander reviews and possible fixes may cost more than $10 with some models, and a run would then fail on budget rather than quality. **Action:** the summary reports `over_budget` apart from a quality failure, a run started by hand can raise `max_cost`, and t06 checks the cap against two real runs and raises the default when a run spends more than $8.
2. **Real models are not deterministic.** A sound release can fail on a bad draw. **Action:** the summary names the failed step and task. Re-running the workflow (`gh run rerun`) gives a new run, and the release check reads only the newest `tag gate` run on the commit. t06 records what a passing run looks like.
3. **The stand-in drifts from what the factory calls.** A new `gh` call in the factory would fail a live run. **Action:** unsupported calls exit 2, are recorded and appear in the summary. t03's lifecycle tests drive the real commands through the stand-in on every CI run, so a new call turns CI red before it reaches a release.
4. **Model-written code runs on the runner.** The stand-in's CI and the hidden checks execute what the agents wrote. **Action:** both run in the factory's bubblewrap sandbox without network, like the gates. The provider key is only in the gate step's env, and the sandbox clears the environment.
5. **This repository's own sandbox has no `node`.** `node` isn't in this repository's sandbox mounts, so t01 and t03's tests would skip there, and a command whose tests all skip is inconclusive. **Action:** a test runs its node commands only when `node` is on PATH and never skips as a whole, and every named red test runs without node. CI's runners have node, so the node paths run there.
6. **A release waits on a gate that is still running or was cancelled.** `cancel-in-progress` cancels an older run when `main` moves. **Action:** the release check's failure message says how to start the gate and re-run the release, and the README gives the release order.
7. **Concurrent factory processes share the stand-in's state.** A plan run starts tasks in parallel, and land starts background fixes. **Action:** every stand-in call takes an exclusive lock on the state file, and `test_concurrent_calls_keep_every_pr` checks it.

---

## Background and Evidence

- **CI's end-to-end test is scripted.** `.github/workflows/ci.yml` runs `tests/test_dev_lifecycle.py` on every push and PR. It takes a four-task plan through `factory sync`, `factory run <plan>`, `factory land`, `factory promote` and `factory status`, with `ScriptedModel` playing every role, the lander included, and the acceptance `gh` double `FAKE_GH` in `tests/conftest.py`. That double merges in a real bare origin, but the test writes each PR's head, mergeability and checks into its state file by hand (`_sync_prs`, `_green_trunk`).
- **The live smoke builds one function.** The land plan's `land-t08` added `.github/workflows/live-smoke.yml`. It runs only on `workflow_dispatch` and runs `factory bench run --require-solved` on shipped cases (default `slugify`, $5). `main`'s branch protection requires it on the promotion PR. Every bench case is one contract (`contract` is a required key in `factory/bench/cases.py`) on a small Python library. The land plan's Notes defer "a live run of the lander… a bench case that lands its result would cover it", and keep the smoke a hand step because it spends money.
- **Tags are not gated.** `.github/workflows/release.yml` runs `ci.yml` on a `v*` tag and publishes. `ci.yml`'s package job checks the tag's form, that it matches the package version and that it is on `main`. Nothing checks for a live run.
- **The agents' sandbox has no network.** `factory/sandbox.py` runs bubblewrap with `--unshare-all` and clears the environment. A project the agents build can't install packages mid-run. Sandbox mounts come from the config's `sandbox` block (`ro_binds`, `path`), and a bench case already overrides them (`factory/bench/fixtures/slugify/case.yaml`).
- **Costs on this board.** The evals tasks cost $0.97 to $13.09 each (`factory status`, 2026-12-14), but on this repository's large codebase. A three-file app should cost a fraction of that per task, and t06 checks it.
- **Spend is already on the board.** Every run records `cost_usd` (`factory/db.py`), and the gate sums it from the run's own `FACTORY_HOME`. `factory run --max-cost` caps one task's run (`factory/pipeline.py:404`), but nothing caps a sequence of commands, so the gate watches the total.
- **The factory's `gh` surface** is `gh pr create|view|list|edit|comment`, `gh repo view`, `gh api graphql`, and REST paths for pulls, merges, reviews, comments, issue comments, commit check runs and statuses, collaborator permission and job logs. These are in `factory/github.py`, `factory/stack.py`, `factory/land.py`, `factory/ci.py` and `factory/cli.py`, and `FAKE_GH` answers all of them for the lifecycle test.

## Design

```
factory tag-gate --max-cost 10
  │
  ├─ preflight: provider keys · git · python3 · node · bwrap          → exit 2 when missing
  │
  ├─ --out/ (default $FACTORY_HOME/tag-gate/<UTC>)
  │    origin.git      bare: main = dev = the starting commit (t01)
  │    notes/          checkout on dev; .factory/config.yaml with the invoking project's models and flow
  │    bin/gh          the stand-in (t02) → github.json (PRs, comments, CI results, calls)
  │    home/           FACTORY_HOME: the run's own board and logs
  │    summary.json · summary.md
  │
  ├─ steps, each `python -m factory.cli …` in notes/, PATH=bin:…, no GitHub token
  │    sync
  │    run notes --max-cost <left>        notes-t01 ∥ notes-t02, then notes-t03 stacked on both
  │    land  (repeat; wait for running tasks between passes; stuck after two idle passes)
  │    promote                            dev → main PR in the stand-in
  │    merge                              the gate merges that PR with a merge commit
  │    checks                             hidden checks on origin's main, in the sandbox
  │
  └─ budget/timeout watcher: board spend every 5 s → stop the step → over_budget | timed_out
```

### The notes project

`factory/tag_gate/notes/repo/` is the starting commit. `docs/plans/notes.md` holds three contracts. Their acceptance states exactly what the hidden checks test:

**notes-t01: the REST API** (`notes/server.py`, `notes/store.py`, `tests/test_api.py`)
- `python3 -m notes.server --port PORT --db PATH` serves on 127.0.0.1 and stores notes in an SQLite file at PATH, creating its table at start.
- A note is `{"id": int, "title": str, "body": str, "created_at": "<ISO 8601 UTC>"}`.
- `GET /api/notes` returns 200 with every note, newest first.
- `POST /api/notes` with a JSON body `{"title": …, "body": …}` returns 201 with the new note. `title` is required, at most 200 characters, and not blank after stripping; `body` is optional and defaults to "". Invalid JSON or a bad title returns 400 with `{"error": "…"}`.
- `GET /api/notes/ID` returns 200 with the note, or 404 with `{"error": "not found"}`. `DELETE /api/notes/ID` returns 204 with no body, or 404 the same way.
- Every API response is `application/json`. Notes survive a restart on the same database file.

**notes-t02: the frontend** (`web/notes.js`, `web/app.js`, `web/index.html`, `tests/notes.test.mjs`)
- `web/notes.js` is an ES module exporting:
  - `escapeHtml(text)`;
  - `renderNotes(notes)`, which returns `<ul class="notes">` with one `<li data-id="ID">` per note, holding the escaped title in `<h2>`, the escaped body in `<p>` and `<button class="delete" data-id="ID">Delete</button>`, or `<p class="empty">No notes yet</p>` for an empty list;
  - `loadNotes(fetchFn)`, which GETs `/api/notes` and returns the array;
  - `createNote(fetchFn, title, body)`, which POSTs JSON to `/api/notes` with `Content-Type: application/json` and returns the created note;
  - `deleteNote(fetchFn, id)`, which sends DELETE to `/api/notes/ID`.

  Each throws an `Error` on a non-2xx response, carrying the server's `error` message when there is one.
- `web/index.html` has a form `#new-note` with an input `name="title"` and a textarea `name="body"`, a `#notes` container, and `<script type="module" src="/app.js">`. `web/app.js` loads the list, creates a note on submit and deletes one on its button, each time rendering again with `renderNotes`.
- No dependency on notes-t01: the tests use a fake `fetch`.

**notes-t03: serve the app** (`notes/server.py`, `tests/test_served.py`, `README.md`)
- The server serves `web/` at `/`: `GET /` returns `web/index.html` as `text/html`, and `GET /app.js` and `GET /notes.js` return `text/javascript`.
- A path outside `web/` or a missing file returns 404. The API keeps working on the same server.
- The README's "Run it" section gives the command.
- Depends on notes-t01 and notes-t02. While both PRs are open, it is built on both (a task stacked on two open PRs), which the lifecycle test in `tests/test_dev_lifecycle.py` doesn't cover.

**Hidden checks** (`factory/tag_gate/notes/hidden/tag_gate_hidden/`): `test_api.py` and `test_served.py` start the server on a free port with a temporary database, and `notes.test.mjs` imports `web/notes.js` with a fake `fetch`. They test only what the contracts state, including HTML escaping (`<b>` becomes `&lt;b&gt;`), the 400 and 404 bodies, the order of the list, and persistence across a restart. They are never written into the project's origin, so no agent can read them.

**Reference solution** (`solution/`): one set of files that completes all three tasks. t01's tests prove every hidden command passes with it and fails without it.

### The GitHub stand-in

`factory/tag_gate/github.py`, installed as `--out/bin/gh`. The differences from `FAKE_GH`:

| | `FAKE_GH` (tests) | The stand-in |
|---|---|---|
| PR head, commits, files | written by the test | read from the origin at each call |
| Mergeable, merge state | written by the test | trial merge: CLEAN, BEHIND or DIRTY |
| Checks | written by the test | one `ci` run per commit, from the project's `unit_tests` in the sandbox, cached |
| Concurrency | one process | exclusive lock on the state file |
| Unknown call | exits 2 | exits 2, recorded, shown in the summary |

It answers the same commands and API paths as `FAKE_GH`, with the same output shapes, so the factory's code paths are the ones the lifecycle test already exercises. `FAKE_GH` stays as it is: it is locked verbatim in `tests/conftest.py`.

### The tag-gate command

`factory/tag_gate/run.py`, registered as `factory tag-gate` in `factory/cli.py`.

- **Child processes, real entry points.** Each step is `python -m factory.cli <step>`, the same code as the gate, with the environment described in t03. `factory run notes` starts its own task children as usual, and `factory land` starts its background fix runs as usual.
- **Land passes.** A pass lands at most one PR, because the trunk's new head has no checks until it is asked for them. The stand-in computes checks on request, so the next pass can go on at once. Between passes the gate waits until no task on the board is in an active status. Two passes in a row that change no task's status, candidate or PR state, with nothing running, mean `stuck`. The summary then lists each task's status and note, for example a HOLD past `max_holds`.
- **The promotion merge.** `factory promote` opens `dev` → `main` in the stand-in. The gate finds it with `gh pr list --head dev --base main` and merges it with `merge_method=merge`, as a person would.
- **Budget and timeout.** A watcher thread reads `SUM(cost_usd)` from the run's board every 5 seconds. Past the cap or the timeout, it stops the step's child process group and runs `python -m factory.cli stop` for any task still running.
- **Dry run.** It materializes, validates, prints, and calls nothing that spends. CI's package job runs it from the wheel.

Summary (`summary.md`), for example:

```
# Tag gate: passed (factory 0.1.0, 7de7126)

| Task      | Status | Builds | Cost  | PR | Lander |
|-----------|--------|--------|-------|----|--------|
| notes-t01 | merged | 1      | $1.12 | #1 | MERGE  |
| notes-t02 | merged | 1      | $0.94 | #2 | MERGE  |
| notes-t03 | merged | 2      | $1.71 | #3 | HOLD, MERGE |

Promotion: #4 merged into main (3f2a91c). Spend $4.38 of $10.00. Elapsed 38m12s.

| Hidden check | Outcome |
|---|---|
| python3 -m unittest -v tag_gate_hidden.test_api tag_gate_hidden.test_served | pass |
| node --test tag_gate_hidden/notes.test.mjs | pass |
```

### On GitHub

```
push to main (a promotion merge) ─┐
gh workflow run tag-gate.yml ─────┴─► tag gate (job) ─► check run `tag gate` on the commit
                                                            │
git tag -s vX.Y.Z <that commit> && git push origin vX.Y.Z   │
        └─► release.yml: verify (ci.yml) ∥ tag gate passed ◄┘ newest `tag gate` run: success?
                                  └─► publish
```

- `tag-gate.yml` mirrors `live-smoke.yml`: bubblewrap, uv, the secret in the gate step's env only, inputs through env, and the summary and artifact steps run on failure. It adds Node.js 22 and `timeout-minutes: 120`.
- `release.yml`'s new job reads `repos/{repo}/commits/{sha}/check-runs?check_name=tag%20gate` with `checks: read`.

## Files Changed

| File | Change |
|---|---|
| `factory/tag_gate/__init__.py` | New package (t01) |
| `factory/tag_gate/notes/` | New: `repo/`, `hidden/`, `solution/` (t01) |
| `factory/tag_gate/project.py` | New: `materialize`, `score` (t01) |
| `factory/tag_gate/github.py` | New: the GitHub stand-in and `install` (t02) |
| `factory/tag_gate/run.py` | New: preflight, steps, watcher, summary (t03) |
| `factory/cli.py` | The `tag-gate` subcommand (t03) |
| `.github/workflows/tag-gate.yml` | New (t04) |
| `.github/workflows/release.yml` | The `tag gate passed` job; publish needs it (t04) |
| `.github/workflows/ci.yml` | The package job dry-runs the gate from the wheel (t04) |
| `README.md`, `docs/reference.md`, `docs/architecture.md` | The tag gate (t05) |
| `.claude/skills/factory-ops/SKILL.md`, `factory/templates/skills/factory-ops/SKILL.md` | Request rows (t05) |
| `NEXT.md` | Item 31 done (t05) |
| `tests/test_tag_gate_project.py`, `tests/test_tag_gate_github.py`, `tests/test_tag_gate.py` | New (t01, t02, t03) |
| `tests/test_ci_workflows.py`, `tests/test_templates.py` | New tests (t04, t05) |
| `docs/sessions/` | One entry per task |

## Test Plan

### Unit tests

- **t01** (`tests/test_tag_gate_project.py`):
  - `test_materialize_gives_the_same_starting_commit_twice`: two materializations give the same sha; main and dev point at it; the checkout is on dev.
  - `test_the_notes_plan_validates_under_its_own_config`: three contracts, the dependencies as above, no validation errors.
  - `test_hidden_checks_fail_on_the_starting_commit`: every hidden command fails; both unit_tests commands pass (node only when present).
  - `test_hidden_checks_pass_on_the_reference_solution`: with `solution/` committed, every hidden command and both unit_tests commands pass (node only when present).
  - `test_hidden_files_never_reach_the_origin`: after materializing and scoring, no path from `hidden/` or `solution/` is in any ref of the origin.
- **t02** (`tests/test_tag_gate_github.py`):
  - `test_a_pr_follows_its_branch_in_the_origin`: `gh pr create`, push a commit, then `gh pr view --json headRefOid,commits,files` shows it.
  - `test_a_merge_changes_the_base_branch_in_the_origin`: squash and merge commit; a wrong `sha` is refused.
  - `test_conflicting_and_behind_prs_are_reported`: DIRTY, BEHIND and CLEAN.
  - `test_checks_run_the_project_commands_once_per_commit`: SUCCESS and FAILURE; the second request doesn't run again; the job log has the output.
  - `test_unsupported_calls_fail_loudly`: exit 2, stderr, recorded.
  - `test_concurrent_calls_keep_every_pr`: eight processes create PRs at once, and all eight are listed.
- **t03** (`tests/test_tag_gate.py`):
  - `test_preflight_names_what_is_missing_before_spending`: no key gives exit 2, names it, and `--out` doesn't exist.
  - `test_dry_run_spends_nothing_and_lists_the_steps`: exit 0, the steps and models printed, no stand-in calls, no runs on the board.
  - `test_the_gate_stops_a_step_past_the_budget`: a long child step and a board whose spend passes the cap; the step is stopped and the summary says `over_budget`.
  - `test_steps_never_see_a_github_token`: with GH_TOKEN set in the gate's environment, every step's environment lacks it, and `gh` resolves to the stand-in.

### End-to-end tests

- `test_the_gate_passes_when_the_factory_lands_a_working_app` (t03): scripted models, real `sync`, `run`, `land` and `promote` through the stand-in. All three tasks merged by land, the promotion merged, hidden checks pass, exit 0, `summary.json` says passed.
- `test_the_gate_fails_when_a_hidden_check_fails` (t03): notes-t02's builder writes a `renderNotes` that doesn't escape HTML. Land still merges it, the hidden check fails, exit 1, and the summary names `checks` and the failing command.
- t04: the four workflow tests read the YAML and check triggers, inputs, permissions, the secret's scope, env-only inputs, the always-run steps, the release job's dependency, and the package job's dry run.
- t05: `test_docs_describe_the_tag_gate` checks the README section, the reference row, the architecture section, the skill rows (identical copies) and NEXT.md item 31.

## Verification

- `uv run pytest -q` passes, including the t01–t05 tests.
- `factory tag-gate --dry-run` prints the steps and exits 0 from a fresh clone.
- t06, by hand: `gh workflow run tag-gate.yml --ref dev` turns `tag gate` green, `factory tag-gate` passes locally, and both runs are recorded.
- After the next promotion merge, `tag gate` runs on `main` by itself. A tag on that commit publishes only once it has passed.

## Cross-Workstream Coordination

- **Depends on:** [land](land.md) (done): `factory land`, `factory promote`, the trunk and release branches, the live smoke this gate goes beyond, and `tests/test_dev_lifecycle.py`, whose pattern t03's tests follow.
- **Required by:** none.
- **Related:**
  - [release-review](release-review.md): a read-only review of the promotion PR with a `release review` check. The tag gate builds instead of reviewing, runs after the promotion merges, and gates the tag, not the merge. They don't touch the same files.
  - [agent-loop-perf](agent-loop-perf.md), [evals](evals.md), [external-evals](external-evals.md): measure and rank flows and models. The tag gate is a pass/fail release check on one fixed project.
  - [bench](bench.md) (done): t01 borrows the shape of a bench case (`repo/`, `hidden/`, `solution/`) without becoming one.
- **Overlaps, with no ordering:** `tag-gate-t03` adds a subcommand to `factory/cli.py`, which devbox, steer and security-review tasks also change. `tag-gate-t05` edits `README.md`, `docs/reference.md`, `docs/architecture.md`, the factory-ops skill and `NEXT.md`, as most plans' docs tasks do. The factory's conflict resolution handles these.

## Notes / Out of Scope

- **Retiring the live smoke.** It stays required on the promotion PR. Once the tag gate has a track record, `main`'s branch protection could require the tag gate's check on the promotion PR instead, but that is a branch-protection change made by hand.
- **Running on pull requests or a schedule.** Each run spends money. The gate runs once per promotion, plus whatever someone starts by hand.
- **Frameworks and packages.** A FastAPI or React project would need a package cache in the sandbox. A second project could be added later beside `notes/` once the cache exists.
- **The invoking project's prompt overrides and guidance.** The notes project runs the factory's shipped prompts with its own `AGENTS.md`. A project with `.factory/agents/` overrides isn't testing them through the gate.
- **Real GitHub.** A scratch GitHub repository would test the real API, but it needs a token with repository rights, and it is slow and leaves state behind. The stand-in keeps the run local and repeatable.
- **Signing or creating tags in a workflow.** People still make tags.
