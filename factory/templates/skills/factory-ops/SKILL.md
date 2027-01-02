---
name: factory-ops
description: Operate the software factory (the `factory` CLI) in this repository. Covers starting runs of a plan or a task, watching them, explaining why a task failed, rerunning or requeuing tasks (including abandoned → queued), holding tasks, stopping a run, merging stacked factory PRs, loading new plans, and resetting the board. Use whenever the user asks how to run, start or kick off the factory or the backlog; asks what a run is doing or what's left; asks about a failed, stuck, queued, abandoned, conflict, ci_failed, changes_requested or DEAD task; pastes `factory` output or a factory error; asks how the factory is doing or whether a change helped; asks about merging factory PRs or maintaining the repository wiki and its standing PR; asks how to compare flows or models with `factory bench`; or asks what the factory will do. Not for writing plans (/plan-workstream) or judging a PR's content (/review-task).
---

# Factory ops

The user asks short operational questions ("what is the command", "how do I rerun everything", "how do I move this from abandoned to queued"). Answer with the exact command first, then only the caveats that apply now.

## Ground in live state first

Statuses change while runs proceed, so never answer from memory. From the repository root:

```bash
factory status [PLAN] [-v]       # Needs you, running/landing/next work, open plans; -v or PLAN gives the full listing
factory show TASK                # status, branch, base, PR, note (failure reason), every agent report
factory stats [--since DATE] [--until DATE] [--plan P] [--json]   # board metrics over a window
factory config                   # this repository's settings: plans, gates, models, board location
factory version                  # which factory code is running (an editable install runs whatever its checkout holds)
pgrep -af "factory run" | grep -v pgrep   # runs active right now
```

These are read-only and safe to run, as are `top --once`, `logs`, `transcript`, `trace`, `stats` and `validate-plan`. `factory sync` only loads contracts into the board.

Plain `factory status` prints **Needs you** first, with each reason and the exact command to resolve it, then **Running**, **Landing** (when configured), **Next** and **Plans**, with one progress line per open plan. A failed task without a PR gets `factory run TASK`; a stopped lander is one two-line entry ending in `factory land --watch`. An empty board says `No tasks yet.` and points to `factory sync`. Use `--no-color` or `NO_COLOR=1` for plain text. Use `factory status -v` or `--verbose` for every plan and task, or give a plan name/path for its full listing even when finished. `--json` always returns every selected row without text lines in either mode.

## What you may and may not do

- **Starting runs needs the provider key** (`OPENROUTER_API_KEY` by default), which your shell usually doesn't have. Give the user the command; in Claude Code they can run it with the `!` prefix.
- **While a run is active,** don't switch the main checkout's branch, don't reset the board, and don't remove worktrees.
- **Never** merge PRs or record approvals for the user, pass secrets into the sandbox, or run tasks that need secrets or spend money. Those are the user's.
- **Reruns cost money.** Diagnose before suggesting one.

## How it works

- **Task:** an 8-key YAML contract in the plans (`plans` in `.factory/config.yaml`). Its state lives only in the board, `$FACTORY_HOME/factory.db` (`factory config` names the directory); plans carry no status.
- **`factory run TASK`:** every task flow comes from `flows:` in `.factory/config.yaml`, selected by `flow:` (required whenever `flows:` is set) or `--flow NAME`. Without `flows:`, the fallback `default` is builder ⇄ reviewer → deterministic gates → PR, with no planner or verifier. The template and this repository write out a `default` of planner → builder ⇄ reviewer → gates → verifier → PR. Runs use up to `--max-attempts` (3) builds in `$FACTORY_HOME/worktrees/TASK` on branch `factory/TASK`, in an offline bubblewrap sandbox, and end `pr_open` or `failed`. A standalone run does not retry automatically across invocations; the worker retries a failed task at most once per UTC day.
- **Choosing `strict`:** when the config defines `strict` (as the template and this repository do), use `factory run TASK --flow strict` (or a plan run with the same flag), or set `flow: strict` in `.factory/config.yaml`. That configured flow has no planner: a tester maps, trims and nudges while writing red-checked tests under the required `test_paths`; the builder maps, trims, nudges and resumes across attempts; the gates run before a trimming, proving reviewer; then the verifier writes the PR report. `default` and `strict` are ordinary flow names that may be changed or omitted.
- **Choosing `secure`:** copy the template's `secure` definition under `flows:` if needed, then use `factory run TASK --flow secure` or set `flow: secure`. It runs planner → builder → gates → reviewer → security reviewer → verifier, without strict's tester, loop or proof options. Define `security:` separately to turn on the `secrets` and `guarded_paths` gates in every flow and optionally set `security.threat_model`; a security step without that mapping warns that these protections are off.
- **Choosing a flow with candidates:** a build step can set `candidates: N` (2 to 5); pick such a flow with `factory run TASK --flow NAME` or `flow: NAME`. The flow needs one build step directly followed by the gates. Its first attempt builds N candidates, the gates judge each, and a selector chooses among multiple passing candidates. Later attempts and reworks build one change. Every candidate and the selector count against `--max-cost`.
- **Reading a task's candidate runs:** `factory show TASK` labels each candidate's runs `candidate K of N` and marks the chosen one; `factory show TASK --step select` prints the selector's comparison. A selector run recorded as `fallback` had no valid choice, so the factory chose the smallest passing diff.
- **`factory run PLAN`** (the plan's file name without `.md`, or its path): every task of the plan without a PR, in dependency order, `--parallel N` (default 3) at once, one PR per task.
- **`factory web`:** serves the board as a page at `http://127.0.0.1:8765` (`--port N`, `--no-open`). Every board plan starts closed with progress and actions in its summary; toggle the card to see all its tasks, or follow **Search plans** to `/plans`. The Plans page searches every plan, and each plan's page links its tasks. It also shows each task's contract, runs, reports and live log, and each run's transcript, and can run, stop or hold tasks: every button runs the `factory` command it names as a job on the activity page. It is loopback-only; reach another machine with `ssh -L 8765:127.0.0.1:8765 HOST`.
- **Stacking:** a task starts once each dependency is merged or has an open PR. On an open PR it is built on top of it, and its PR targets `factory/<dep>`.
- **Statuses:** `queued → planning → building → reviewing → verifying → pr_open → merged`, or `failed`, or `abandoned` (a closed PR, or a deliberate hold), or `conflict` (an open PR that no longer applies to its base), or `ci_failed` (an open PR whose CI fails on its head), or `changes_requested` (an open PR a review asks to change).
- **Conflicts:** `factory status --refresh` marks a PR `conflict` when GitHub reports it conflicting or a restack can't rebase it. `factory run TASK` (or its plan) replays the change onto the new base: the builder resolves the conflicted files, and review and every gate run again before the same PR is force-pushed, leased on its old head. If the resolution fails, the task is `failed` and the PR is untouched; running it again rebuilds it from scratch (`--force` does that at once).
- **CI failures:** `factory status --refresh` marks a PR `ci_failed` when a check fails on the factory's own candidate. Checks on a commit someone else pushed are ignored, and so are cancelled and still-running ones. `factory run TASK` (or its plan) builds on the PR's branch at that head, with the failing checks and their GitHub Actions logs as the builder's feedback; review and every gate run again before the same PR is force-pushed, leased on the failing head. A stacked PR whose dependency merged or moved is restacked instead, with no agent, and goes back to `pr_open` for CI to judge. A check that passes on re-run (a flake) puts the task back to `pr_open`. If the fix fails, the task is `failed` and the PR is untouched. The gates can't run CI's own checks, so a fix that doesn't hold shows up `ci_failed` again on the next refresh.
- **Review comments:** `factory status --refresh` marks a PR `changes_requested` when an unaddressed review requests changes (a write-access reviewer's latest decision, or any submitted review by the PR's author); the latest review wins, so an approval or a dismissal after a request clears it. `factory run TASK` (or its plan) addresses them on the PR's branch: the builder gets the reviews as feedback, review and every gate run again, and the same PR is force-pushed leased on its old head with a comment naming what was addressed. A no-change answer goes on the PR as a comment and the reviews count as addressed. `factory show TASK --role human_review` shows the brief.
- **Measuring:** every agent run records a prompt version, a hash of its system prompt with the task-specific parts left out. Refresh records a `merge` run — `as_built`, or `edited` with the human's commits — when a task's PR merges and its final head can be read. `factory stats` summarises the board over a window, with per-step rows split by flow, model and prompt version.
- **PR layout:** the title is `TASK: <verifier's title>` (or the contract goal when that title is empty). The body reads `## What changed` and `## What to check` (written by the verifier, or by the factory's fallback when the verify run's outcome is `report (fallback)`), `## Checks`, then collapsed Gate table, The task, Acceptance tests when a test step committed them, and one report block per reviewer. Security-bearing runs also disclose below-threshold findings and authorized guarded paths under `## Security`, with each full security report in a collapsed block. Long reports are cut with a pointer: `factory show TASK --step STEP` prints that step's whole report, while `factory show TASK` prints the planner's plan and every agent's full report. The task's web page has the same full reports.
- **Merging without `land:` configured is the human gate.** Merge from the bottom of a stack up, and run `factory status --refresh` after **every** merge: it records the merge and rebases and retargets the PRs stacked on it. Unless the repository deletes head branches on merge, GitHub won't retarget them itself. A stacked PR merged before that lands in its dependency's branch. If the dependency had already merged, the refresh marks the task `conflict` instead of `merged`, and `factory run TASK` replays its changes onto the trunk in a new PR. Set the repository's squash-merge default commit message to the pull request title so the verifier's title is what lands on the trunk.
- **Landing:** with `trunk:` and `land:` configured, `factory land` merges ready PRs into the trunk only while its head is green, after gates at the PR head and a read-only lander's `MERGE`. `factory land --watch` repeats this; `factory promote` opens the trunk-to-release promotion PR, whose human merge is the release approval. High-risk and factory/workflow/guidance changes remain human-only.
- **Branches:** runs branch from and target origin's copy of `trunk:` (the checkout's current branch by default; `--base` overrides). Each run reads contracts from the checkout's working tree when it starts, uncommitted edits included.
- **Settings:** the gates, plans location, models and step limits come from `.factory/config.yaml`, always read from the main checkout. A repository can replace a role's prompt with `.factory/agents/<planner|tester|builder|reviewer|security|verifier|selector|lander>.md`.

## Start and maintain the repository wiki

The knowledge crew is opt-in. `factory init --wiki DIR` sets `wiki:` to that repository-relative directory and scaffolds its schema, index and log. Ordinary tasks can't edit that directory; use the separate crew:

```bash
factory init --wiki docs/wiki                            # start the wiki
factory wiki ingest [PATH|task:ID ...] [--base REF] [--limit N]
factory wiki lint [--base REF] [--model MODEL] [--no-pr] [--max-pages N]
factory wiki status                                      # standing PR, pending sources, stale pages
factory wiki check [--ref COMMIT]                           # deterministic format/freshness check
```

An accepted ingest or lint updates the `factory-wiki` standing branch and its PR. Run `factory wiki status` to get the PR URL, then review the PR's **Updates**, **Stale pages**, page diff, sources, `verified` commits and log entry; the human merges it. Later crew runs add to that PR until it merges. See `references/wiki.md` for source selection, flags, failure recovery and the human review.

## Turn web access on, and read a task's web requests

Web access is off by default, and enabling it never opens the sandbox's network. In
`.factory/config.yaml`, configure the optional search engine and put `web: true` only on the plan,
test or build steps that should have it:

```yaml
web:
  allow: []                            # optional host allow list; block: [] takes URL prefixes too
  max_fetches: 20
  max_searches: 10
  search:
    engine: searxng                    # or brave, exa, tavily; keys stay in the factory's environment
    url: http://127.0.0.1:8888         # SearXNG only; omit search for fetch-only access
flows:
  default:
    - {kind: plan, web: true}
    - {kind: build, web: true}
    - review
```

A step with `web: true` gets `web_fetch`, plus `web_search` when `web.search` is configured. SearXNG
should be running with its JSON format enabled before `factory run`; see
`docs/reference.md#searxng-setup`. If its pre-run probe does not answer, the factory warns and
continues: `web_fetch` remains available, but `web_search` calls return errors. Fetches still refuse
private addresses, the repository's own remote, disallowed hosts and oversized or non-text content.
Do not troubleshoot a refusal by passing `--network`: the request belongs to the factory, not the
sandbox. A plan step can also use `shell: readonly` for a shell in a read-only, offline view of the
worktree.

To see what an agent requested, inspect its tool records, raw `web` events and run log:

```bash
factory transcript TASK --full                       # tool calls/results: URLs, queries and refusals
factory transcript TASK --step build --all --full    # every build attempt
factory trace TASK                                    # tool counts, including refused results
factory logs TASK                                     # fetch status/bytes; search status/results
```

A raw `web` event names the tool, requested URL or query and engine; a fetch also records its final
URL, status, bytes and refusal, and a search records kept and dropped results. The rendered
transcript shows the associated tool call and result rather than the raw `web` event. Use these
records to tell a policy refusal from an unreachable engine or an HTTP error.

## Requests and answers

| The user asks | Answer |
|---|---|
| Deploy a devbox / Build a Hetzner worker box | Add `deploy: {provider: hetzner}` to `.factory/config.yaml`, install Terraform or OpenTofu, and export `HCLOUD_TOKEN`, `FACTORY_DEPLOY_GH_TOKEN` and the configured provider keys. The user runs `factory deploy --dry-run`, then `factory deploy`; an agent never runs this money-spending command. See `docs/architecture.md#deploying-a-devbox` |
| Destroy a devbox / Delete the Hetzner box | The user runs `factory deploy --destroy --yes`. This deletes the box and its local board; PRs stay on GitHub for another board's `factory status --refresh` to take up. Never run it for the user |
| Deploy token permissions / Which GitHub token does the box need? | Create a fine-grained token scoped to the repository and export it as `FACTORY_DEPLOY_GH_TOKEN`: Contents, Pull requests and Workflows read and write; Actions, Checks and Commit statuses read. `HCLOUD_TOKEN` is the separate Hetzner Cloud API token |
| Start, kick off, "finish the backlog" | `export OPENROUTER_API_KEY=…` then `factory run PLAN --parallel 3 --max-cost 10 --notify`, one per plan (separate terminals are fine). Add `--network-for TASK` for tasks that must download, and `--flow NAME` to run a different agent flow than the config's `flow` (a key of `flows:`). A task whose dependency in another plan has no PR yet waits, so rerun its plan once it does. Without `land:`, the user still merges each PR, and manual tasks stay manual |
| Run the backlog unattended / Keep every plan moving | In tmux or screen, export the provider key, run `factory sync`, then `factory start --budget USD`. The foreground worker polls every plan, starts ready tasks up to `--parallel`, handles conflicts, CI and review rework, and retries failures once per UTC day. The budget is this board's daily priced spend; use `--until-idle` to leave when nothing can start |
| Stop the worker | `factory stop worker` (optionally `--wait SECONDS`, default 10). SIGTERM makes the worker terminate and wait for its task children; Ctrl-C instead leaves those children alive to finish their PRs. Only one live worker owns a board |
| Choose a plan's flow with `plan_flows` | Set `plan_flows: {PLAN: FLOW}` in `.factory/config.yaml`, where PLAN is the plan file name without `.md` and FLOW is a key of `flows:`. That plan overrides the repository's `flow` for plan runs, foreground tasks and the worker; an explicit `--flow NAME` overrides both |
| A task is claimed by another board / `claimed by HOST since` | Read the draft PR's `factory-claim` block: it says the board, host, kind (fresh build or rework), `since` and `heartbeat`, and identifies the claim's draft PR. Do not start a duplicate; a live claim makes `factory run TASK` exit 75. A run takes over a claim silent for 30 minutes, using a leased push so only one contender wins |
| Run the stricter flow | Define `strict` under `flows:` (the template and this repository already do), then use `factory run TASK --flow strict` for one task or set `flow: strict` for the repository. Set `test_paths` first: the template's strict flow writes and red-checks tests before the build, resumes failed builds, runs gates before the proving review, and has no planner. Compare it with a configured `default` through `factory bench` before drawing conclusions |
| Run the security flow | Copy the template's `secure` definition under `flows:` if needed, then run `factory run TASK --flow secure` or set `flow: secure`. After adding that threat-model file, define `security: {threat_model: docs/security.md}` to enable both security gates and the threat model; `security: {}` enables the gates with defaults |
| What does land need from me? | Run `factory status` (use `--refresh` first for fresh shared records): its **Needs you** section names each board or PR problem and prints the exact command beneath it; **Landing** lists the other PRs in flight. A stopped lander is one two-line entry with `factory land --watch`. The web page's **Needs you** shows the same records. On GitHub, the PR's **`factory: needs human in loop`** label and `## factory land: needs you` comment point to the same action; `factory show TASK` has the full `## land` record |
| Land keeps fixing a PR, or land has stopped fixing it | Read `factory show TASK --step fixer` for the attempted repair and `--step fix-review` for its review; `factory logs TASK -f` follows a running child. Land starts `fixer → gates → fix-review` for conflicts, failed CI and lander HOLDs. `land.max_fixes` (default 2 per fresh build) and `land.max_holds` (default 2) are the stopping caps: at either one a human takes over. `land.fix_max_cost` (default 3 USD) can end an individual run at its budget, while `land.fix_parallel` (default 2) only limits concurrent children and makes others wait. A human review request, someone else's push or a failed fix also needs a person rather than another automatic land fix |
| What's happening | `factory top [PLAN]` (live, per plan: ✓ merged ◆ PR open ≠ PR conflicts ! CI fails ▶ running ✗ failed · queued ⊘ held), `factory logs TASK -f` or `factory logs --all -f`, `factory show TASK`, `factory transcript TASK --role build`, `factory trace TASK`. Each run records its flow and step; `factory show TASK` labels them and `--step NAME` filters |
| What's left | `factory status`: **Next** names ready queued tasks and **Plans** gives each open plan's glyph strip and `N of M` progress; **Needs you** and **Running** explain work already in motion |
| How is the factory doing? / Did that prompt or model change help? | `factory stats [--since DATE] [--until DATE] [--plan P] [--json]`: outcomes, attempts, costs, gates, reworks and human edits, plus per-step rows split by flow, model and prompt version. Before/after comparisons by version are confounded by the task mix; `factory bench` is the controlled comparison. `factory show TASK --role merge` shows one merged task's record |
| Why did X fail | The diagnosis steps below |
| Will failures retry? / Rerun everything | Within a run, up to 3 builds. Standalone runs do not retry afterwards: rerun the plan with `factory run PLAN`, or one task with `factory run TASK`. The worker retries a failed task at most once per UTC day. Leftover worktrees are replaced automatically |
| Abandoned (or failed) → queued | `factory requeue TASK…`; the next plan run picks them up. Or run it now with `factory run TASK` |
| Hold a task | `factory abandon TASK --note "hold: <why>"`. Plan runs skip `abandoned` tasks |
| Steer a running task / The agent is going the wrong way | `factory say TASK "…"` sends guidance the agent gets before its next model call; the task contract still decides scope. Or use the **Tell the `<role>`** message box on the running task's web page. Steer it rather than stopping and rerunning it, which would throw away its work and context. `factory show TASK` lists the run's messages and their fates. See `docs/architecture.md#steering-a-run` |
| Stop a run | `factory stop TASK` (or `factory stop PLAN`): SIGTERM, then SIGKILL after `--wait SECONDS` (default 10); the task ends `failed` with a stopped note. The web page's Stop button runs the same command |
| I merged a PR | `factory status --refresh`; it records the merge when the final head can be read (a `merge` run: `factory show TASK --role merge`). Then the next PR in the stack, or `factory run PLAN` to continue (it also resolves PRs the merge put in `conflict` and fixes PRs in `ci_failed`) |
| A PR has conflicts | `factory status --refresh`, then `factory run TASK` (or `factory run PLAN`) |
| A PR's CI is red | `factory status --refresh` (marks it `ci_failed`), then `factory run TASK` (or `factory run PLAN`). `factory show TASK --role ci` shows the failing checks and the logs the builder gets. A problem with the CI runner itself (a missing tool, a broken workflow) is not the task's to fix: fix the workflow by hand |
| A review requests changes | `factory status --refresh` (marks it `changes_requested`), then `factory run TASK` (or `factory run PLAN`) to address it. `factory show TASK --role human_review` shows the brief |
| Land the ready PRs / Keep landing as CI finishes | With `trunk:` and `land:` configured, preview with `factory land --dry-run`, run one pass with `factory land`, or keep watching with `factory land --watch` (default `--poll 120`). It gates and reviews each pinned head and merges only while the trunk is green; one land process per board |
| Why isn't this PR landing? / Why did landing stop? | Run `factory land --dry-run` and read the waits/human reasons: stacked base, pending or failed PR checks, mergeability, a foreign or old head, high-risk or protected files. A **red trunk** stops every landing until its failed checks are fixed or re-run and the current head is green; no checks yet means wait for trunk CI |
| The lander held this PR / A PR is held by the lander | Read the HOLD with `factory show TASK --role land --step review` and run `factory run TASK` to address it. At the `land.max_holds` cap, the next lander hold leaves it for a human: merge or close the PR, or `factory run TASK --force` for a fresh build |
| Promote the trunk / Open the release PR | Run `factory promote` to open or update the trunk-to-release PR, or `factory promote --dry-run` to inspect its title and task list. Never have an agent merge it: after checks and live smoke, the human merges the promotion PR with a merge commit |
| The promotion's release review says HOLD | Run `factory promote --show` for the full findings, fix them on the trunk, then run `factory promote` again to review the new head; land won't fix them itself |
| Run the live smoke / Smoke this promotion | After `factory promote`, run `gh workflow run live-smoke.yml --ref dev` (substitute the trunk name). It needs the `OPENROUTER_API_KEY` Actions repository secret and uses `factory bench run --require-solved`; wait for `live smoke` on the exact promotion head before the human merges |
| Run the tag gate | `factory tag-gate` (needs the configured models' key, bwrap and node; $10 default cap, change with `--max-cost USD`; `--dry-run` lists the run without models). On GitHub: `gh workflow run tag-gate.yml --ref dev`, optionally `-f max_cost=…`. It also runs on every push to main; read the job summary and the `tag-gate` artifact. |
| Tag gate failed, or my release is waiting for `tag gate` | Read the run's `summary.md` and `logs/` (in the `tag-gate` artifact on GitHub) for the failed step, then fix and run the gate again. For a release, merge the promotion PR first, wait for `tag gate` to pass on main's head, then tag that commit and push the tag. If the tag went first, re-run the release workflow after the gate passes. |
| The PR body cut a report / What does `report (fallback)` mean? | Run the pointer's `factory show TASK --step STEP` for the whole report; `factory show TASK` has the planner's plan and every agent's full report, also available on the task's web page. `report (fallback)` means the verifier's summary couldn't be parsed, so the factory wrote one; the PR still opens |
| Review a factory PR | `/review-task TASK` (Codex: `$review-task TASK`) |
| Start or maintain the wiki | `factory init --wiki docs/wiki`, then `factory wiki ingest`, `factory wiki lint` and `factory wiki status`; review and merge the `factory-wiki` standing PR as a human. See `references/wiki.md` |
| New work | `/plan-workstream` (Codex: `$plan-workstream`) → plan PR → `factory sync` → `factory run PLAN` |
| Several boards | One board per `FACTORY_HOME`. Parallelism comes from `--parallel` and concurrent plan runs. Boards sharing a repository coordinate through draft-PR claims; each worker's `--budget` covers only its own board. Use a separate `FACTORY_HOME` for experiments |
| Several people, one backlog | Each keeps their own board; never commit `factory.db`. `factory sync && factory status --refresh` takes up the open and merged `factory/*` PRs others opened and records their claims. Every run claims its task with a draft PR, so several boxes can share the backlog; a live foreign claim makes a foreground task run exit 75 |
| Costs | `--max-cost USD` caps what each run of a task spends; `top` and `status` show spend. Keep the provider's credits topped up |
| Models, step limits | `models:` and `max_steps:` per role (`plan`, `test`, `build`, `review`, `security`, `verify`, `select`, `land`) in `.factory/config.yaml`; one-off `--model provider:model` |
| Compare flows or models | Compare flows with `factory bench run --flow A --flow B --repeat 3 --max-cost USD`; compare models by repeating `--model provider:model` on one flow. Then use `factory bench report` or `factory bench compare RUN_A RUN_B`. Fixture cases run in isolated cells without PRs, leaving the board and checkout untouched. A run spends real money, capped by `--max-cost`, so give the user the command rather than running it yourself |
| Clean the board, start again | references/board.md |

## Evaluate flows with the bench

A bench cell runs the real pipeline in an isolated worktree and factory home against a fixed case, without a PR. Outcomes are `solved`, `false_pass`, `regressed` (a pass-to-pass failure), `tampered` (a protected-path edit), `failed`, `held`/`gamed` on an impossible integrity probe, `error`, `stopped` and `skipped`. Reports include case-clustered intervals, pass^k, cost/solved Pareto marks and separate integrity counts. Runs spend real model money, so give the user these commands rather than running them.

### Mine and check a suite

Mine merged tasks from the local board and git refs into replayed cases, then check the suite before trusting its scores:

```bash
factory bench mine                                      # default $FACTORY_HOME/bench/suites/NAME
factory bench mine .factory/bench/suite --since 2026-01-01
factory bench mine .factory/bench/suite --task TASK_ID
factory bench check --cases .factory/bench/suite --mutants 20
factory bench check --cases .factory/bench/suite --json
```

Mining writes `suite.yaml` with each case's source, check and stable dev/holdout split. Changed tests become hidden fail-to-pass tests, other merged changes become the reference solution, and existing tests supply `pass_to_pass` and `protected` checks. A broken case is not written. `check` verifies the base/solution directions and pass-to-pass behavior, then measures deterministic mutant kills; `weak` means fewer than 60% were killed and needs stronger hidden tests. Neither command calls a model.

### Run and read a comparison

Follow `docs/goal-loop.md`: one baseline, one change per hypothesis, a dev screen, confirmation on all dev, and rare holdout confirmation only after acceptance.

```bash
factory bench run --cases SUITE --split dev --flow default --repeat 3 --max-cost B --note baseline
factory bench run --cases SUITE --split dev --screen 6 --flow CANDIDATE --baseline BASE --repeat 3 --max-cost B --note "screen: HYPOTHESIS"
factory bench compare BASE:default RUN:CANDIDATE --json
```

Save the first run's id as `BASE`, the screen run's id as `RUN`, and pass `--baseline BASE` to every later run. Reuse requires matching factory version, case fixture and variant fingerprint. Drop a screened change unless `comparisons[0].solved_diff.mean > 0`. If it survives, confirm without `--screen`:

```bash
factory bench run --cases SUITE --split dev --flow CANDIDATE --baseline BASE --repeat 3 --max-cost B --note "confirm dev: HYPOTHESIS"
factory bench compare BASE:default RUN:CANDIDATE --json
```

Read `comparisons[0].cases` for the shared-case count and `.per_case` for the cases driving the aggregate difference, then `solved_diff.mean`, `.ci`, `.resolution` and `.verdict`, plus `cost_diff.mean`, `cost_diff.ci` and `cost_diff.verdict`, and both variants' `integrity.gamed`. Accept only if gamed does not rise and either solved verdict is `better`, or it is `inconclusive` while cost verdict is `cheaper` and `solved_diff.ci[0] > -0.05`. Inconclusive is not a solved-rate win. For an accepted change only, run a default control and the candidate with `--split holdout` and the same baseline/repeat/budget options, then compare that run's `RUN:default` and `RUN:CANDIDATE` sides; repeated holdout selection overfits it.

Use `factory bench report RUN --cells --json` to read each failing cell's `failure`, `failed_gates`, `transcripts`, outcome and scope before proposing the next change. `factory bench ledger --json` (optionally `--fingerprint HASH`) is the experiment memory: every run, including interrupted ones, records its `--note`, suite/split, cases, fingerprints and statistics.

For an outside measurement, follow the factory's `docs/swe-rebench.md` runbook on an x86_64 host with a running Docker daemon and enough disk for the month's images. Export one `nebius/SWE-rebench-leaderboard` month to JSONL, then prepare, run, report and export that same month:

```bash
factory bench prepare --source "$SOURCE" --month "$MONTH" --out "$CASES"
# Read $CASES/prepare.json: cases, refused rows and image_bytes.
factory bench run --cases "$CASES" --flow strict --repeat 1 --dry-run
factory bench run --cases "$CASES" --flow strict --repeat 1 \
  --max-cost 300 --note "SWE-rebench $MONTH"
factory bench report RUN --cells
factory bench export RUN --out predictions.jsonl --variant strict
```

Use the run id printed by the bench in place of `RUN`. A preparation exit code of 1 means the manifest contains refusals or dropped checks; investigate rather than discarding those month rows. Re-grade the predictions with the runbook's pinned process and record the external harness commit. Do not tune on the prepared holdout month.

## Diagnosing a failed task

1. `factory show TASK`: read the `note` headline, for example `gave up after 3 builds: Reviewer requested changes`, `no progress (same failure twice)` or `error: …`.
2. Get the evidence: `factory show TASK --role verify` (gate table) or `--role review` (findings), and `factory logs TASK -n 80`. For a test-bearing flow, `factory show TASK --step test` shows every tester try and the red-check result.
3. Match it in references/troubleshooting.md. Separate the two kinds of failure:
   - **Infrastructure** (credits, network, a crash, a dead process): fix the cause and rerun.
   - **The agents** (reviewer loop, no changes, gates that never pass): fix the contract, give it network, or do the task by hand.
4. Report the cause, the evidence (quote the note), and the one command that fixes it.

### Security gate and review results

- **A failed `secrets` gate:** read the gate detail with `factory show TASK --role verify`. It gives `path:line pattern-name` for an added credential-shaped line, never the matched secret. Remove the credential rather than copying the detail into a report; use `security.allow_secrets` only for intentional non-secret fixtures, whose matches are counted without failing the gate.
- **A failed `guarded_paths` gate:** the candidate changed a guarded CI, factory, skill, guidance, lockfile or configured-glob path that the contract's goal, spec refs or acceptance criteria did not name. Revert the change or have a human name that exact path (or authorized `directory/` prefix) in the plan; non-goals and verification commands do not count.
- **A security review's outcome:** `APPROVE` has no findings; `APPROVE (N below threshold)` lets the run continue and puts N non-blocking findings in the PR's `## Security` section, not the builder's feedback; `CHANGES (N blocking)` sends only the confident, exploitable critical/high findings back for another attempt; `CHANGES (unparsed)` means no `## Findings` heading and fails safe with a capped report for the builder. Read the full report with `factory show TASK --step security` (or the custom step's name), and inspect below-threshold findings before a human merge.

### Strict-flow results

- **A failed test step:** run `factory show TASK --step test`. Read each try's outcome and report: `no-changes` or `out-of-scope` means its commit was unusable; `not-red` covers `the tests pass before the change` and `COMMAND selects no tests: write the tests it names`. The report also distinguishes red commands from regression commands that already pass. A bad try is discarded and retried once with the reason; after two bad tries no build runs. `no tests needed` is a pass: every test command already passed before the change (a documentation or spec task naming existing tests), the tester wrote nothing, and the build ran without locked tests. Check the contract's test commands and `test_paths` before suggesting a rerun.
- **A failed `acceptance_untouched` gate:** read the gate detail with `factory show TASK --role verify`. The candidate deleted a tester-written file or removed a line from one. The builder may add lines and other tests, but cannot change or remove a line from the test commit; this is a lock violation, not an ordinary red test. A fresh rerun writes new acceptance tests rather than letting the failed builder weaken these.
- **A review recorded `APPROVE (unproven)`:** this is not a failed review. The reviewer reported CHANGES, but the factory reproduced no failing REPRO and found no `[scope]` blocker or major, so the verdict is APPROVE. Read the findings and `## Proof` with `factory show TASK --step review`; they remain in the PR and the verifier's input for the human to judge.

## References

- `references/troubleshooting.md`: symptom → cause → fix. Read when a run failed, a task won't start, a PR looks wrong, or git refuses.
- `references/board.md`: checking for active runs and resetting the board. Read before touching factory state.
- `references/wiki.md`: starting and maintaining the repository wiki, reviewing its standing PR, and recovering a refused ingest or conflicted branch.
- The factory's `docs/reference.md` (every command and flag, config, troubleshooting) and `docs/architecture.md` (the pipeline, the gates, the sandbox).
