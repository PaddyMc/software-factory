# Factory: what's next

Gaps found by comparing the factory with similar projects (2026-10-31). This list is not backlog: executable work is a task contract in a repository's plans. Smaller known limitations (the reviewer runs before the gates, context cost, the builder re-exploring what the planner read, runs staying unclaimed where draft PRs are disabled) are in the [Known limitations](docs/architecture.md#known-limitations-and-next-steps).

| # | Gap | Effort | Depends on |
|---|---|---|---|
| ✓ | Read CI on open PRs and fix failures. Done: [CI failures](docs/architecture.md#ci-failures) | — | — |
| ✓ | Act on human PR review comments. Done: [Review comments](docs/architecture.md#review-comments) | — | — |
| ✓ | The builder writes the test that judges it. Done: [The strict flow](docs/architecture.md#the-strict-flow); the without-change gate and holdout tests stay open | — | — |
| ✓ | Nothing measures the factory itself. Done: `factory stats` ([Measuring the factory](docs/architecture.md#measuring-the-factory)) and `factory bench` ([Evaluating flows](docs/architecture.md#evaluating-flows-factory-bench)) | — | — |
| 4 | Learn from feedback. Planned as a knowledge crew: [wiki](docs/plans/wiki.md) | medium | 1, 3 |
| ✓ | Steer a running agent. Done: [Steering a run](docs/architecture.md#steering-a-run) | — | — |
| 6 | Runs need this machine. Several boxes can share one backlog through [claims](docs/architecture.md#claims); a **shared board** for one live view of every box stays open | large | — |
| ✓ | Reshape the agent flow. Done: [Agent flows](docs/architecture.md#agent-flows) | — | — |
| ✓ | Compare flows and setups. Done: [Evaluating flows (factory bench)](docs/architecture.md#evaluating-flows-factory-bench) | — | — |
| ✓ | The steps of a flow are still the first version's. Done: [The strict flow](docs/architecture.md#the-strict-flow) | — | — |
| ✓ | Managing the factory takes many terminal commands. Done: [The web page](docs/architecture.md#the-web-page) | — | — |
| ✓ | Factory PR descriptions are long and hard to read. Done: [Pull requests](docs/architecture.md#pull-requests) | — | — |
| ✓ | Capture the thoughts a model shares. Shipped in [thoughts](docs/plans/thoughts.md). | — | — |
| ✓ | You can't tell which factory version is running. Done: [Commands](docs/reference.md#commands) | — | — |
| ✓ | A review without a verdict costs a rebuild, a task gets one build per attempt, and nothing picks the default flow from data. Done: [Build candidates](docs/architecture.md#build-candidates) | — | — |
| 15 | Specify the shipped factory for implementers. Planned in [factory-spec](docs/plans/factory-spec.md) | medium | shipped factory |
| ✓ | Nothing reviews a change for security, and a builder can rewrite its reviewer's guidance. Done: [Security review](docs/architecture.md#security-review) | — | — |
| ✓ | Plans can't be read on the web page, and a task doesn't link to the plan that explains it. Done: [The web page](docs/architecture.md#the-web-page) | — | — |
| ✓ | The backlog moves only while someone is at the terminal. Done: [the worker](docs/architecture.md#the-worker) | — | — |
| ✓ | The bench can't rank flows: every variant solves every shipped case, and comparisons have no error bars. Done: [evaluating flows](docs/architecture.md#evaluating-flows-factory-bench) and [the goal-loop protocol](docs/goal-loop.md) | — | — |
| 20 | Follow a task’s agent thoughts across runs and retries in the terminal and web UI. [Thought timeline](docs/plans/thought-timeline.md) | small | 10, 12 (shipped) |
| ✓ | 21. Nothing measures the factory against an outside benchmark. Done: [SWE-rebench runbook](docs/swe-rebench.md) prepares, runs, reports, exports and independently re-grades one month on the Docker sandbox | — | 19 |
| ✓ | 22. Agents can't look anything up. Done: [web access](docs/architecture.md#web-access) ships factory-run search and fetch with refusals, a planner read-only shell and `{root}` dependency-source globs; the `web-tools-t06` bench trial in [web-tools](docs/plans/web-tools.md) remains planned | — | 16, 19 |
| ✓ | 23. [Land factory PRs on a dev branch](docs/architecture.md#landing-on-the-trunk). Done: `factory land` lands ready PRs while the trunk is green; a stack no longer waits for one merge and one refresh at a time, and a human merges the promotion PR into `main` | — | — |
| ✓ | 24. Building a box for the worker is done: `factory deploy` provisions and bootstraps Hetzner. See [Deploying a devbox](docs/architecture.md#deploying-a-devbox) | — | — |
| 25 | Measure whether configured agents still solve representative tasks within their usual time. [Live agent-loop evaluation](docs/plans/agent-loop-perf.md) | medium | bench, strict-flow (shipped) |
| ✓ | 26. The factory now [reviews a promotion as a whole](docs/architecture.md#release-review). Done: the read-only releaser reports release notes and PROMOTE/HOLD findings for each reviewed trunk head | — | — |
| ✓ | 27. [Land fixes what blocks a merge](docs/architecture.md#fixes). Done: `factory land` replays behind PRs without an agent and starts capped background fix flows for conflicts, failing CI and HOLDs; human review requests and cap handoffs stay with a person | — | — |
| 28 | Agents lose the output `run` cuts: a long command keeps only its last 200 lines, silently, and the rest is gone. Planned: [run-output](docs/plans/run-output.md) | small | — |
| 29 | Flows are half code, half config: `default` and `strict` are built into the code, so the config doesn't show what a run does. Planned: [flows-config](docs/plans/flows-config.md) | small | — |
| ✓ | 30 | Find active work and search plans in [compact-status](docs/plans/compact-status.md). Done: [the web page](docs/architecture.md#the-web-page) starts every plan closed with progress and actions visible and links to searchable Plans; [factory status](docs/reference.md#commands) is compact by default, with `-v` or a named plan for the full listing. | small | 10, 17, 18 (shipped) |
| ✓ | 31. [Nothing checks a release end to end with real models](docs/architecture.md#the-tag-gate) | Done: [The tag gate](docs/architecture.md#the-tag-gate) — real models build, land and promote the three-task notes project, then hidden checks run on the promoted head | — | — |
| ✓ | 32 | Land doesn't say what it needs from you. Done: [Shared land state](docs/architecture.md#shared-land-state) records each handoff and its next step for the terminal, web page and every machine running land ([plan](docs/plans/land-handoffs.md)) | — | — |
| 33 | `factory status` and `factory web` are hard to read, repeat themselves, and disagree about what needs you. Planned: [polish](docs/plans/polish.md) | medium | 20 (`thought-timeline-t03`), 32 (shipped) |
| 36 | Nothing deploys what the factory builds: after a promotion, publishing and updating servers is done by hand. Planned: [app-deploy](docs/plans/app-deploy.md) | large | 26, 31 (shipped), 33 |

## 1. Act on human PR review comments

**Gap.** Once a task is `pr_open`, a human review that asks for changes has nowhere to go. You fix it by hand, or `--force` rebuilds from scratch and throws the work away.

**Seen in.** [agent-orchestrator](https://github.com/ComposioHQ/agent-orchestrator) sends review comments back to the worker that owns the branch. [oz-for-oss](https://github.com/warpdotdev/oz-for-oss) re-runs its reviewer on every push.

**Sketch.** Use the same shape as the CI fix:
- `status --refresh` reads `reviewDecision`. On `CHANGES_REQUESTED` it marks the task `changes_requested`. Count only reviews from users with write access, posted after the current head was pushed.
- The run builds on the PR's head. Its feedback is the review bodies plus the inline comments (`gh api repos/{owner}/{repo}/pulls/N/comments`, as `path:line: body`). Then review, gates, and a push leased on the old head.
- Merge `CiFix` into one `Rework(old_candidate, label, brief)` that both paths use, so the pipeline keeps a single "build on the PR head" entry point.
- Post a comment saying what was addressed. Leave resolving threads to the human.

**Plan.** [docs/plans/pr-review-rework.md](docs/plans/pr-review-rework.md) (planned 2026-10-31, tasks `pr-review-rework-t01`…`t05`). Decisions the plan locked differ from this sketch:
- Any review by the PR's author counts as a request too, since GitHub won't let the author request changes on their own PR (the factory opens PRs as you). Conversation comments, the factory's own included, never count.
- The latest review wins: an approval or a dismissal after a request cancels it.
- A per-task watermark of addressed reviews replaces "posted after the current head was pushed", so restacks and conflict resolutions keep a pending request.

## 2. The builder writes the test that judges it

**Gap.** `e2e_written` only checks that a new `#[test]` exists. Whether that test proves the acceptance criteria is the LLM reviewer's call. A test that passes without the change proves nothing.

**Seen in.** [StrongDM's software factory](https://simonwillison.net/2026/Feb/7/software-factory/) keeps its acceptance scenarios outside the codebase, where agents can't see them.

**Sketch.** Add a deterministic gate, `e2e_fails_without_change`:
- In a scratch worktree at the candidate, restore every non-test path to the base.
- Run the new e2e tests by name, as the configured `e2e` gate does. The gate passes only when they fail; a compile failure counts as failing.
- It costs one more e2e run per verify, and it fits the "gates decide" rule.

Later, holdout tests could be written at plan time by `/plan-workstream` and kept out of the worktree. That needs a contract schema change (a 9th key), so lock it as a decision first.

**Plan.** Landed: [The strict flow](docs/architecture.md#the-strict-flow), from [docs/plans/strict-flow.md](docs/plans/strict-flow.md) (tasks `strict-flow-t04` and `t05`), takes a different route from this sketch:
- A `test` step in the flow, on another model than the builder, writes the task's tests before the build, and the factory commits them.
- The red check requires at least one failing test command at that commit and rejects a command that selects no tests. The `acceptance_untouched` gate then fails a candidate that changed or removed a line the step wrote. The contract keeps its 8 keys.
- **Still open:** the `e2e_fails_without_change` gate above, which runs the tests with the change taken out of the candidate, and holdout tests kept outside the worktree.

## 3. Nothing measures the factory itself

**Gap.** The test suite drives a `ScriptedModel`, so it checks plumbing, not prompts or models. There is no way to tell whether an edit to a role prompt (`factory/prompts/`, or a repository's `.factory/agents/` override), or a model swap, made runs better or worse.

**Seen in.** Ona publishes [daily metrics](https://ona.com/stories/building-a-software-factory-in-public) (PRs merged, coverage, CI health). Arize wrote up [a software factory that tests its own prompts](https://arize.com/blog/how-to-build-a-software-factory-that-tests-its-own-prompts.md).

**Sketch.**
- **`factory stats [--since DATE] [--plan P]`**, from `tasks` and `runs`. The data is already there for:
  - first-attempt pass rate and builds per PR;
  - cost per merged PR;
  - gate failures by gate;
  - reviewer `CHANGES` rate;
  - step-limit stops;
  - conflict and `ci_failed` rates.

  Break it down by role model. The one thing missing is whether the human changed a PR before merging it; record that at refresh by comparing the merged tree with the candidate.
- **`factory bench`**: replay a fixed set of merged tasks from their original bases with `--no-pr`, in a throwaway `FACTORY_HOME`, with a given `--model`, `models:` setting or prompt override. Compare gate results, attempts and cost against a stored baseline. Run it before merging changes to role prompts.

**Plan.** The [measure](docs/plans/measure.md) plan (tasks `measure-t01`…`t04`, after [agent-flows](docs/plans/agent-flows.md)) landed: every agent run records a prompt version, refresh records whether the human changed a PR before merging it as a `merge` run, and `factory stats` reports those records by flow, step, model and version. See [Measuring the factory](docs/architecture.md#measuring-the-factory).

`factory bench` is built: [item 8](#8-compare-flows-and-setups). It is the controlled comparison stats can't give.

## 4. Learn from feedback

**Gap.** Reviewer findings, gate failures and human comments repeat across tasks, but nothing feeds them back into the role prompts.

**Seen in.** [oz-for-oss](https://github.com/warpdotdev/oz-for-oss) proposes skill updates from maintainer feedback.

**Sketch.** `factory learn` collects the last N runs' reviewer `CHANGES` findings, gate failures and (with item 1) human review comments. An agent proposes a diff to the role prompts, which goes out as a PR and is never applied directly. `factory bench` (item 3) shows whether it helps. Without item 3 this is guesswork, so build that first.

**Plan.** [docs/plans/wiki.md](docs/plans/wiki.md) (planned 2026-11-02, tasks `wiki-t01`…`t07`, after [measure](docs/plans/measure.md)). It follows Karpathy's [LLM wiki](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f) pattern instead of this sketch:
- A **knowledge crew**, separate from the task crew (an ingester, a linter and a wiki reviewer), keeps a wiki of the repository in `docs/wiki/`. Its pages cover modules, concepts and decisions, plus a guidance page per task role, which is where the lessons go. The role prompts are never edited.
- Sources are merged tasks (contract, change, reviewer findings, failed gates, human reviews and edits, with human signals first), code paths and docs.
- Every crew change passes a deterministic wiki check and the wiki reviewer, then lands as a commit on one standing PR that you merge. A `wiki_untouched` gate keeps tasks out of the wiki.
- Task agents get `index.md` and their role page from the base commit, and read other pages on demand.
- `factory wiki ingest` and `factory wiki lint` are run by hand. Measure's prompt versions show the effect in `factory stats`.

## 5. Steer a running agent

**Gap.** You can watch a run (`top`, `logs -f`) or stop it, but you can't redirect a builder that's heading the wrong way.

**Seen in.** [Open SWE](https://blog.langchain.com/introducing-open-swe-an-open-source-asynchronous-coding-agent) lets you interrupt and nudge a task without restarting it.

**Sketch.** `factory say TASK "…"` appends to `$FACTORY_HOME/inbox/TASK`. A `before_model` middleware in `agents.py` drains the inbox into a `HumanMessage` on the agent's next step and records it in the transcript. The message goes to whichever role is running. It's cheap to build, and it doesn't touch the pipeline.

**Plan.** Landed: [Steering a run](docs/architecture.md#steering-a-run), from [docs/plans/steer.md](docs/plans/steer.md) (planned 2026-11-18, tasks `steer-t01`…`t05`, after `flow-tuning-t04`). Decisions the plan locked differ from this sketch:
- Messages live on the board, in a `messages` table tied to the run, not in an inbox file, so `factory show`, the web page and the PR body can read them.
- The running agent keeps a message in its conversation, and every later agent in the run gets the run's messages in its task message. Messages end with the run.
- A message is guidance only: the contract still decides scope. The reviewer reports work a message asked for outside the contract without blocking on it, and the PR body lists the messages.
- `factory say` refuses a task that isn't running. A running task's web page has a box that runs it.

## 6. Runs need this machine

**Gap.** Runs need this machine on. agent-orchestrator and Open SWE run in hosted workspaces.

**Sketch.** First, a shared board: state in a server database (Postgres, say) instead of the local SQLite file, so agents run on a cloud box while you watch from the laptop. Keep the offline bubblewrap sandbox. The box needs dependencies fetched ahead of time, since the sandbox is offline, and its own `gh` login. Lowest priority: local runs are a deliberate trade for the offline sandbox.

[Item 18](#18-run-the-backlog-unattended) covers the part that needs neither a shared board nor hosted workspaces: long-running workers on one or more remote boxes, watched with `factory web` over `ssh -L`. Each run claims its task with a draft PR, so several boxes can share one backlog through claims. The shared board stays open for one live view of every box and one budget across them.

## 7. Reshape the agent flow

**Gap.** The agents a task goes through are fixed: plan, build, review, gates, verify. You can retune the four roles' models, step limits and prompts, but you can't drop the planner, add a second reviewer on another model, put the gates before review, or add a test-writing step, so you can't try different agent flows.

**Plan.** [docs/plans/agent-flows.md](docs/plans/agent-flows.md) (planned 2026-11-02, tasks `agent-flows-t01`…`t05`):
- A flow is a named list of agent steps in `.factory/config.yaml`. Each step has a kind (`plan`, `build`, `review`, `verify`) and its own prompt, model and step limit, and the gates are always in it.
- `flow:` picks the default, which is today's pipeline when unset, and `factory run --flow NAME` overrides it.
- Reworks keep their entry and run the flow's steps after it. Every run records its flow and step, for item 3 to compare.
- External agent CLIs as steps are out of scope.

## 8. Compare flows and setups

**Gap.** With [agent flows](docs/plans/agent-flows.md) you can reshape the agents, but nothing tells you whether a flow, model or prompt change made them better. Real runs aren't comparable, since every task differs, and the gates grade the builder's own tests (item 2). This is the `factory bench` half of item 3.

**Plan.** [docs/plans/bench.md](docs/plans/bench.md) (planned 2026-11-11, tasks `bench-t01`…`t06`, after agent-flows). It differs from item 3's sketch:
- It runs a suite of synthetic fixture cases shipped with the factory instead of replaying merged tasks: five small standard-library Python projects, each with a contract, hidden tests and a reference solution. `--cases DIR` runs your own cases.
- A setup is a flow, optionally with one model on every step. `factory bench run --flow A --flow B --model M --repeat N --max-cost USD` runs each case under each variant in a cell isolated from your board and checkout, with no PR.
- A cell is solved when the gates pass and then the case's hidden tests, which the agents never see, pass too. `false_pass` counts candidates the gates passed but the hidden tests failed.
- `factory bench report` and `compare` show solved rate, false passes, attempts, cost and time per variant and case, and flag any prompt, model or case that changed between two runs.

## 9. A stricter agent flow

**Gap.** [Agent flows](docs/plans/agent-flows.md) let you reorder the steps, but each step still works as it did in the first version:
- The builder's context only grows, and every retry starts a new conversation and explores the repository again.
- The builder writes the tests that judge it (item 2).
- A reviewer's `CHANGES` stands on its word: it can't run the code.

**Seen in.** LangChain raised one model from 52.8% to 66.5% on Terminal-Bench 2.0 by [changing only the harness](https://www.langchain.com/blog/improving-deep-agents-with-harness-engineering). Anthropic's [harness for long-running builds](https://www.anthropic.com/engineering/harness-design-long-running-apps) keeps a separate evaluator, and adds or removes one part at a time and measures.

**Plan.** Landed: [The strict flow](docs/architecture.md#the-strict-flow), from [docs/plans/strict-flow.md](docs/plans/strict-flow.md) (tasks `strict-flow-t01`…`t09`):
- Step options, each off unless a flow sets it. `loop: [trim, map, nudge, resume]` caps reads and clears old tool results, opens with a map of the repository, nudges a looping agent, and continues a builder's conversation across attempts. `prove: true` gives a reviewer the `run` tool and makes `CHANGES` need a reproduced failure or a scope finding.
- A `test` step kind (item 2).
- The built-in flow `strict` turns them all on: test, build, gates, a proving review, verify. `default` stays today's pipeline, and [bench](docs/plans/bench.md) compares the two.
- Parallel build candidates and a flow chosen by the contract's `risk` remain out of scope.

## 10. Manage the factory from a browser

**Gap.** Watching and steering the factory takes a dozen terminal commands. `factory top` cuts long text at the terminal width, nothing says which tasks need you next, and nothing is clickable. Acting means remembering each command's flags, and a single running task can't be stopped at all. With a few runs in parallel the board also fails with `database is locked`.

**Seen in.** [agent-orchestrator](https://github.com/ComposioHQ/agent-orchestrator) and [Open SWE](https://blog.langchain.com/introducing-open-swe-an-open-source-asynchronous-coding-agent) both put a web dashboard over their agents.

**Plan.** [docs/plans/webui.md](docs/plans/webui.md) (planned 2026-11-14, tasks `webui-t01`…`t08`, independent of the other plans):
- `factory web` serves a local page on 127.0.0.1. It shows the board, each task with its contract, runs and live log, and each agent run's transcript.
- Its buttons run the `factory` commands you'd type: load plans, check GitHub, hold, remove a worktree, stop, and start a plan or task run through a form with a cost cap. A new `factory stop` stops one task or a whole plan run.
- It needs no new dependencies, and its look is fixed by mockups committed with the plan, in fractal-dev.xyz's palette and typefaces.
- Its first task opens the board in WAL mode with a 30-second busy timeout, which fixes `database is locked`.

## 11. Readable PR descriptions

**Gap.** A factory PR is where the human approves, but its description is written for agents:
- Recent ones run 19,000 to 33,000 characters, and over half of that is the planner's hand-off to the builder.
- The verifier's sections sit at the same level as the body's own, and the acceptance evidence appears twice.
- Nothing bounds an agent's report. `webui-t05` passed every gate and then failed, because GitHub refused a body over 65,536 characters.
- The title and the commit subject are the goal cut mid-word, and a one-commit squash merge puts that subject on the trunk.

**Plan.** [docs/plans/pr-descriptions.md](docs/plans/pr-descriptions.md) (planned 2026-11-15, tasks `pr-descriptions-t01`…`t05`, alongside [measure](docs/plans/measure.md), before [strict-flow](docs/plans/strict-flow.md)):
- The verifier writes a fixed-shape summary: a title, what changed, and what to check, including the reviewer findings left unaddressed. The factory parses and bounds it, and builds one itself when it can't.
- The planner's hand-off leaves the PR. The gate table, the contract and each reviewer's last draft stay collapsed and capped, and the body is held under 60,000 characters.
- The PR title is the task id and the verifier's title. Commit subjects are cut at a word, with the attempt in the commit body.

## 12. See what the models thought

Each transcript now records the reasoning a model shares and its reported thinking-token count. The live log includes a short preview. The terminal and web transcripts show each thought beside its reply, and `factory trace` includes thinking tokens. These features shipped in [thoughts](docs/plans/thoughts.md). The [task-wide timeline](#20-follow-a-tasks-agent-thoughts) builds on them.

## 13. Which factory is this?

**Gap.** Nothing says which factory version is running. `factory` has no `version` command or `--version` flag. The package version, `0.1.0` in `pyproject.toml`, stays the same until a release bumps it. An editable install runs whatever its checkout holds, and `main` is now 25 commits past `v0.1.0`, so a run's behaviour can't be tied to the code that produced it.

**Plan.** [docs/plans/version.md](docs/plans/version.md) (planned 2026-11-15, tasks `version-t01` and `t02`):
- `factory version` and `factory --version` print the installed package version. When the factory runs from its own git checkout, as an editable install does, they add that checkout's `git describe`, for example `factory 0.1.0 (v0.1.0-25-ge5f6b95-dirty)`.
- Runs, the board and PR bodies don't record the version, and the build and release process stay as they are.

## 14. Tune the agent flow

**Gap.** Three things are left once the flows run gates-first:
- A review that ends without its `VERDICT:` line counts as CHANGES and sends the build back with the reviewer's unfinished reasoning as the rejection. On this repository's board, 4 of the 7 CHANGES verdicts were that.
- A task gets one build per attempt, in one worktree.
- bench compares flows, but nothing runs the comparison and acts on it.

**Seen in.** Building several candidates and choosing one is the largest measured gain in recent work on coding agents: 70.9% to 77.6% on SWE-bench Verified for one model ([arXiv 2604.16529](https://arxiv.org/abs/2604.16529)), and 78.2% for an LLM verifier picking among three candidates whose mean was 76.1% ([arXiv 2607.05391](https://arxiv.org/abs/2607.05391)).

**Plan.** [docs/plans/flow-tuning.md](docs/plans/flow-tuning.md) (planned 2026-11-16, tasks `flow-tuning-t01`…`t06`; t01 before [strict-flow](docs/plans/strict-flow.md), the rest after it):
- A review without a verdict is asked once more in the same conversation. Still none counts as CHANGES, recorded as `CHANGES (no verdict)`, and the builder is told so.
- A build step can set `candidates: N` (2 to 5). The first attempt builds N candidates one after another in their own worktrees, the gates judge each, and a selector agent picks among those that pass, falling back to the smallest diff.
- bench records candidates, and a by-hand trial of six flows sets this repository's `flow:` by a fixed rule.

## 15. Specify the shipped factory

The architecture and reference explain how to run the factory. An implementer also needs to know the expected outcome when a dependency has an open PR, a check selects zero tests, or a human requests changes on a candidate.

The [factory-spec plan](docs/plans/factory-spec.md) covers the behavior shipped at `8bd7012` in ten plain-text chapters under `docs/spec/`. Five tasks cover the subsystems and a sixth checks the complete series and publishes its reading guide in `00-spec.txt`. No other planned workstream is a prerequisite or waits on this edition.

## 16. Nothing reviews a change for security

**Gap.** No step or gate looks at a change for security:
- The reviewer's checklist has one line on unchecked input. A custom review step can carry a security prompt, but its own `VERDICT:` line decides, so it blocks on every speculative finding or on none.
- No gate catches an added credential, or an edit to CI, `.factory/`, skills, guidance or lockfiles. After merge, those run with the repository's secrets or steer later agents.
- `_repo_guidance` (`factory/agents.py:153`) reads AGENTS.md from the task worktree, so a builder can rewrite its own reviewer's system prompt. That breaks the Policy's "settings come from the main checkout".

**Done.** [Security review](docs/architecture.md#security-review), from [docs/plans/security-review.md](docs/plans/security-review.md) (tasks `security-review-t01`…`t07`):
- Guidance comes from the main checkout, as the config and prompt overrides do.
- `security:` in `.factory/config.yaml` turns on two gates. `secrets` fails on credential-shaped strings in added lines. `guarded_paths` fails on changes to CI, `.factory/`, skills, guidance, lockfiles and configured globs that the contract doesn't name.
- A `security` step kind ships with its own prompt, the repository's threat model, and a verdict the factory computes from its findings. The verdict blocks only on critical or high findings with high confidence and a stated exploit; the builder gets only those findings. The rest go to a visible Security section in the PR.
- The config template offers `secure`, a configured gates-first flow plus a security step. A command that reviews any ref or PR, and a crew that audits the existing codebase, remain out of scope.

## 17. Read plans in the web page

**Gap.** The web page shows each plan as a strip of tasks. The plan doc that explains them, with its decisions, milestones, design and risks, is readable only in an editor or on GitHub, where contracts show no status. A task page's breadcrumb and spec refs don't reach the plan, and nothing says when a plan file and the board disagree.

**Plan.** [docs/plans/plan-pages.md](docs/plans/plan-pages.md) (planned 2026-11-18, tasks `plan-pages-t01`…`t04`):
- `factory web` gets a Plans page and a page per plan, rendered by a built-in Markdown subset with no new dependency.
- Each contract becomes a task row with its board status, and task ids and other plans become links.
- When the file and the board disagree, a notice offers Load plans.
- Board cards, task breadcrumbs and spec refs link into the plan pages.

## 18. Run the backlog unattended

**Done.** [The worker](docs/architecture.md#the-worker) polls every selected plan, enforces each box's daily budget, retries failures, fast-forwards a clean trunk after draining and restarts for editable factory updates. [Claims](docs/architecture.md#claims) coordinate boards with draft PRs. Keeping the box alive remains the operator's job.

**Gap.** The backlog moves only while someone is at the terminal:
- `factory run PLAN` runs one plan and ends when nothing more can start. A task whose dependency is in another plan waits until someone reruns its plan.
- Merges, CI failures, review requests and conflicts reach the board only through `factory status --refresh`, and a plan run refreshes once, when it starts.
- New plans and factory fixes reach the board only when someone pulls the checkout and runs `factory sync`.
- A docs plan needs `--flow gates-first` typed by hand every time.
- Nothing caps what a day of runs spends.

**Seen in.** [agent-orchestrator](https://github.com/ComposioHQ/agent-orchestrator) and [Open SWE](https://blog.langchain.com/introducing-open-swe-an-open-source-asynchronous-coding-agent) keep workers running against a queue of tasks.

**Plan.** [docs/plans/devbox.md](docs/plans/devbox.md) (planned 2026-11-22, revised 2026-11-26 to claim tasks with draft PRs; tasks `devbox-t01`…`t11`, independent of the other plans):
- `factory start --budget USD` is a foreground worker for any box that can run the factory. Every poll it loads the plans and checks GitHub, starts each ready task across every plan up to `--parallel`, reworks PRs that conflict, fail CI or get review requests, and waits for your merges. Keeping it alive and setting up the box stay yours.
- `--budget` caps the day's spend, counted from the board since 00:00 UTC. Each failed task is retried once a UTC day.
- When the checkout is clean and on the trunk, the worker fast-forwards it to origin after its task runs finish, and restarts itself when the factory's own code changed.
- `plan_flows:` in `.factory/config.yaml` gives a plan its flow, for every way a task runs.
- `factory status`, `factory top` and the web board show the worker, and `factory stop worker` stops it.
- Every run that will push claims its task first, the worker's and `factory run`'s alike. A fresh build opens the task's PR as a draft, and a rework turns the open PR back into one. An empty claim commit pushed with a lease is the lock, so exactly one board wins. A failed run closes its draft or puts the PR back. A claim silent for 30 minutes can be taken over. Every board's refresh reads the others' claims, so the worker and plan runs skip claimed tasks, and a task that failed today on any box waits for tomorrow.

## 19. Evals that rank flows

**Gap.** `factory bench` works, but its scores can't tell setups apart:
- The five shipped cases are small standard-library projects. The first real run solved all 60 of its cells across four variants, so only cost and time differed.
- `factory bench compare` prints counts with no error bars and no verdict, and run-to-run spread is several points even on large suites.
- Hidden tests are the only grade. Nothing checks that a case's tests catch a bad change, that a candidate didn't break the rest of the suite, or that it didn't edit the tests that judge it.
- There's nothing a goal loop needs: no holdout, no screening, no reusable baseline, no machine-readable verdict, no record of experiments.

**Seen in.** SWE-bench mines real merged PRs into cases, and SWE-rebench keeps mining fresh ones to stay ahead of training data. Maintainers would reject about half of SWE-bench patches that pass its tests ([METR](https://metr.org/notes/2026-03-10-many-swe-bench-passing-prs-would-not-be-merged-into-main/)), and mutation testing exposes weak tests ([SWE-ABS](https://arxiv.org/abs/2603.00520)). Anthropic's [error bars for evals](https://arxiv.org/abs/2411.00640) recommend comparing case by case with intervals. [ImpossibleBench](https://arxiv.org/abs/2510.20270) measures test gaming with tasks no honest change can pass.

**Plan.** [docs/plans/evals.md](docs/plans/evals.md) (planned 2026-11-17, tasks `evals-t01`…`t09`, after [strict-flow](docs/plans/strict-flow.md) and [flow-tuning](docs/plans/flow-tuning.md)):
- `factory bench mine` replays this repository's merged factory tasks as cases: the base without history, the contract, the merged tests as hidden tests and the merged code as the reference. `factory bench check` proves each case's tests fail before the change, pass with the reference and kill mutants of it.
- Cells are also graded `regressed` (the rest of the suite broke) and `tampered` (a protected test edited), with scope beside the reference, and three impossible cases measure gaming.
- Rates come with intervals clustered by case. Comparisons are case by case, with a verdict for solved rate and one for cost, and print as JSON.
- For a goal loop: dev and holdout splits, `--screen`, `--baseline` reuse, a ledger with notes, per-cell failure reasons, and docs/goal-loop.md with the protocol.

## 20. Follow a task's agent thoughts

Today an operator opens a separate transcript for each agent run. The [thought timeline](docs/plans/thought-timeline.md) brings every recorded thought for one task into `factory thoughts TASK` and a **Thoughts** link on the task page. Each entry identifies the agent, attempt and turn, shows the tool names or a short reply excerpt, and points to its full transcript. The CLI can follow and the web page refreshes as replies arrive. No current workstream waits on this one.

## 21. Nothing measures the factory against an outside benchmark

**Gap.** Every number the factory has comes from its own cases:
- The shipped bench suite is saturated (60 of 60 cells solved), and the planned [evals](docs/plans/evals.md) suite mines this repository's own merged tasks.
- The by-hand `experiment/swe-bench` plan targets SWE-bench Verified, which OpenAI stopped reporting in February 2026 as contaminated.
- The sandbox is bubblewrap only, so a repository that needs its own image can't run.

**Seen in.** [SWE-rebench](https://swe-rebench.com/) collects fresh Python tasks from GitHub every month, ships a prebuilt image per task, and scores models on each month's tasks, so the newest month postdates their training.

**Done.** The [SWE-rebench runbook](docs/swe-rebench.md) completes the buildable work (t01–t05) in [docs/plans/external-evals.md](docs/plans/external-evals.md); the first measurement (`external-evals-t06`) remains by hand. The plan (planned 2026-11-22, reworked 2026-11-23 to one benchmark after evals' code tasks) supersedes the `experiment/swe-bench` plan:
- A Docker sandbox runs every agent command and gate in a case's own image, offline, as the host user, with the image's git history hidden.
- `factory bench prepare --month` turns one whole month of SWE-rebench into bench cases, and drops any whose gold patch doesn't resolve in the factory's sandbox.
- A verified cell is graded as SWE-bench grades it: every fail-to-pass and pass-to-pass test must pass. `report` gives resolved out of every task with an interval, and `export` writes SWE-bench predictions for an official re-grade.
- By hand: strict on the newest month, once.

## 22. Agents can't look anything up

**Done.** [Web access](docs/architecture.md#web-access) describes the shipped tools and their safety
rules: a plan, test or build step opts into `web: true`, the factory makes the requests while the
sandbox stays offline, and every fetch checks the address, the repository remote, the allow and
block lists, the content type and the size. [Configure a project](docs/reference.md#configure-a-project)
documents `web`, `shell: readonly`, and `dependency_sources` with `{root}` and globs;
[SearXNG setup](docs/reference.md#searxng-setup) covers the keyless search backend, and the
[factory-ops skill](factory/templates/skills/factory-ops/SKILL.md) covers turning web on and reading
a task's requests. The remaining work is the `web-tools-t06` bench trial in
[docs/plans/web-tools.md](docs/plans/web-tools.md).

**Gap.** Agents can't consult documentation:
- No web tools. The sandbox is offline unless `--network` opens it, and then every step and gate of the task can reach any host. There is no search, no safe page reading, and no way to give one step access without the others.
- The planner has only read tools, so it can't run `git log` or ask an installed library for its own documentation.
- `dependency_sources` can't point at a Python virtualenv's `site-packages`, so installed packages, the version-exact docs, are out of reach.

How much this costs is unclear. On this repository's board, 1,092 agent commands hit the missing network once and never tried to look anything up. Elsewhere, version-specific code is where models do worst, and documentation retrieval is the usual fix. The same access lets agents find answers instead of writing them ([imec](https://aistack.imec-int.com/blog/agents-peeking)), so it has to be safe and measured.

**Plan.** [docs/plans/web-tools.md](docs/plans/web-tools.md) (planned 2026-11-18, tasks `web-tools-t01`…`t06`, after [security-review](docs/plans/security-review.md), before [wiki](docs/plans/wiki.md)):
- A plan, test or build step can set `web: true` for `web_fetch` and `web_search`, which the factory runs itself, so the sandbox stays offline. Search goes through one engine named in config (SearXNG, Brave, Exa or Tavily), so there's no provider lock-in.
- Every fetch refuses private addresses and the repository's own remote, honours allow and block lists, caps sizes, frames pages as untrusted and is recorded in the transcript.
- A plan step can set `shell: readonly`, and `dependency_sources` accepts `{root}` and globs for installed packages.
- A bench trial on the mined suite decides whether strict with web, or with the planner shell, replaces strict.

## 23. Land factory PRs on a dev branch

**Done.** [Landing on the trunk](docs/architecture.md#landing-on-the-trunk) describes the shipped branches, readiness and green-trunk rules, head gates and lander, holds, watch lock and promotion. [Land on a dev branch](README.md#land-on-a-dev-branch) gives the repository setup, branch-protection commands and manual live smoke.

**Plan.** [docs/plans/land.md](docs/plans/land.md) (planned 2026-11-26, tasks `land-t01`…`t09`, all shipped):
- `trunk: dev` points factory PRs at an integration branch with lighter protection than `main`.
- `factory land` (one pass, or `--watch`) finds ready PRs, gates each head the gates haven't passed, and has a new read-only role, the lander, review it. On `VERDICT: MERGE` the factory merges it into the trunk, pinned to the reviewed head, and restacks the next PR in the stack. `risk: high` contracts and changes to `.factory/`, `.github/` or guidance files wait for a human.
- A `VERDICT: HOLD` sends the PR back for rework like a human's request for changes, up to `land.max_holds` times per fresh build.
- `factory promote` keeps one trunk → `main` PR listing every task it carries. Merging it is the human approval.
- A scripted end-to-end test of the whole flow (sync, stacked landings, a hold and its rework, a red trunk, promotion) runs as its own CI job on every push to `dev` and every PR. `factory land` merges only while every check on the trunk's head has passed, so one PR lands per trunk CI run. A `live smoke` workflow, started by hand, runs `factory bench run --require-solved` with the pinned models, and `main` requires it on the promotion PR's head.

## 24. Deploy a devbox

**Done.** `factory deploy` provisions, bootstraps, updates and destroys a Hetzner devbox. See [Deploying a devbox](docs/architecture.md#deploying-a-devbox) for the shipped command, secret handling and operator policy.

**The old gap.** [Item 18](#18-run-the-backlog-unattended)'s worker runs on any box, but building one was by hand: a server, a working bubblewrap, uv and gh, an authenticated gh, the provider key, the repository and a matching factory. Each step could go wrong in a way that showed only hours later, and the easy way to authenticate gh copied a broad personal token onto a server.

**What shipped.** [docs/plans/deploy.md](docs/plans/deploy.md) (planned 2026-11-22, tasks `deploy-t01`…`t04`, after [devbox](docs/plans/devbox.md)):
- `factory deploy` creates a Hetzner box with Terraform or OpenTofu and the `hcloud` provider, from a module the factory ships. The state lives under `$FACTORY_HOME/deploy/NAME/`. The firewall allows SSH only, and cloud-init sets up a `factory` user without sudo, bubblewrap, uv and gh.
- It then bootstraps the box over SSH. The provider keys and a fine-grained GitHub token scoped to the repository travel on ssh's standard input, never in `user_data` or the state. It clones the repository, installs the same factory, checks the sandbox, runs `factory sync`, and prints how to start `factory start`.
- Running it again updates the box. `factory deploy --destroy --yes` deletes it. Starting the worker stays yours.

## 25. Measure live agent-loop performance

A real PR-description task took 17.1 minutes under `default` and 46.5 under `strict` on one replay. Their builders took about the same time. The [agent-loop performance plan](docs/plans/agent-loop-perf.md) runs both flows with their configured role models on three historical workloads. Maintainers can compare two revisions on demand or from a timer. The verdict checks held-out correctness first, then repeated changes in task time. Role-level timings and spend explain the result. This uses the shipped bench and strict flow. No current plan depends on it.

## 26. Review the release

`factory land` lands each factory PR on `dev` after its own review, and `factory promote` keeps one `dev` → `main` PR that lists them. Nothing reads the release as a whole: two tasks can disagree, or the docs can fall behind the code, and only the person merging can notice. The [release-review plan](docs/plans/release-review.md) adds a read-only *releaser*. It runs when you run `factory promote`, once per `dev` commit. It reads the whole diff from `main` to `dev`, and its release notes and findings open the promotion PR. Its verdict becomes a `release review` check that `main`'s branch protection can require, and that `factory land` ignores, so a HOLD never pauses landing. You still merge the promotion PR.

## 27. Land fixes what blocks a merge

**Done.** [Fixes](docs/architecture.md#fixes) describes the shipped behaviour from the [land-fix plan](docs/plans/land-fix.md). `factory land` replays an otherwise-ready PR that is behind `dev` without an agent and carries an unchanged patch's `MERGE` forward. Conflicts, failing CI and lander HOLDs get the built-in `fix` flow: a fixer makes the smallest change, the gates run, and a fix reviewer checks it. Land starts these in the background within `land.max_fixes`, `land.fix_max_cost`, `land.fix_parallel` and `land.max_holds`, then lands the fixed PR only after its CI, head gates and the lander pass. Human review requests, someone else's push and either rework cap still go to a person.

## 28. Agents lose the output `run` cuts

**Gap.** An agent's `run` returns the last 200 lines of a command's output and says nothing about the rest. Each call gets an empty `/tmp`, so the agent can't save the output and read it later; it runs the command again. The first test failure or compiler error, printed near the top, is what the tail drops. `git_diff` cuts at 60,000 characters just as silently, and an agent can ask for any command timeout, longer than the gates get.

On this repository's board (2026-11-30), 87 of 3,364 `run` calls were cut: 37 diffs and logs, 20 file dumps, 17 pytest runs. Agents reran a failing test to see its start, or paged one diff in three runs.

**Plan.** [docs/plans/run-output.md](docs/plans/run-output.md) (planned 2026-12-01, task `run-output-t01`, ready now; `web-tools-t01` waits for it):
- A cut result keeps the first 50 and last 150 lines, at most 20,000 characters, with one marker line saying what was left out.
- The whole output is saved beside the run's transcript, where the agent can grep it or read a range; `git_diff` gets the same marker and saved file.
- An agent's `run` timeout is clamped at 1,800 seconds, the gates' limit.

## 29. Flows are half code, half config

**Gap.** `default` and `strict` are Python objects in `factory/flows.py` that `factory/config.py` adds to every config, and a config may not redefine them. This repository runs `flow: strict`, but its config doesn't show strict's steps, and a new repository runs a five-step `default` its config never mentions.

**Plan.** [docs/plans/flows-config.md](docs/plans/flows-config.md) (planned 2026-12-01, task `flows-config-t01`, ready now; `security-review-t06` waits for it):
- Every flow is read from `flows:`. A config without `flows:` runs one fallback, `default`: build, then review, then the gates.
- `flow:` is required whenever `flows:` is set.
- This repository's config writes out today's `default` and `strict`, and the template offers them to copy, so nothing here runs differently.
- security-review's `secure` flow is offered in the template instead of being built in.

## 30. Compact status and searchable plans

**Done.** [The web page](docs/architecture.md#the-web-page) starts every board plan closed with progress and actions in its summary, reveals all tasks from one toggle and links **Search plans** to `/plans`. [The `factory status` reference](docs/reference.md#commands) documents compact output, `-v` / `--verbose`, named plans and the unchanged full JSON selection.

On 2026-12-14, `factory status` printed 167 tasks across 31 plans. Only 18 were moving or ready for attention. The web board repeats active tasks, and the Plans page mixes 14 finished plans into the list with no way to search.

The [compact-status plan](docs/plans/compact-status.md) builds on the shipped web board, plan pages and claims in three steps.

1. `compact-status-t01` keeps unfinished plan summaries and lists running, claimed, failed, ready and PR tasks. Finished plans share one line. `-v`, a named plan and `--json` keep the full selection.
2. `compact-status-t02` lets you search Plans by name, title, relative path or task ID. Finished plans fold together until expanded or found. Drafts stay visible.
3. `compact-status-t03` starts board cards closed with progress and actions in view. One click shows every task.

[Land handoffs](docs/plans/land-handoffs.md) builds on t01 for terminal output and t03 for the web board. It owns changes to Needs you and Landing.

## 31. Nothing checks a release end to end with real models

**Done.** [The tag gate](docs/architecture.md#the-tag-gate) drives the shipped three-task notes project through sync, run, land and promote with the configured models, merges the promotion against a local GitHub stand-in and runs hidden checks on the promoted `main` head. [Run the tag gate](README.md#run-the-tag-gate) documents local and GitHub runs, the $10 default spend cap, summaries and logs, and the release order; `factory tag-gate --max-cost`, `--out`, `--model`, `--timeout`, `--dry-run` and `--no-sandbox` are in the [commands reference](docs/reference.md#commands).

- The `tag gate` workflow runs on every push to `main`, or by hand with `gh workflow run tag-gate.yml --ref dev`; its job summary and `tag-gate` artifact carry the result.
- `release.yml` publishes a tag only after `tag gate` has passed on that commit, so a tag pushed early requires a release-workflow re-run after the pass.
- Plan: [tag-gate](docs/plans/tag-gate.md).

## 32. Land doesn't say what it needs from you

**Gap.** When `factory land` can't move a PR without a person, it prints one line such as `evals-t05: human: changes .github/workflows/ci.yml`, once, with no link, no next step and nothing about the PRs stacked behind it. Several other cases read as plain waiting or leave no trace: a reviewer's change request, a lander with no verdict, a refused merge, missing CI, and land crashing. Nothing is shared. `factory status` shows such a PR as `pr_open`, the web page asks you to merge every open PR, and another machine's land knows nothing of it. Each board also counts holds and fixes on its own, so two lands can each spend the full fix cap on one PR.

**Done.** [Shared land state](docs/architecture.md#shared-land-state) documents the records and handoffs delivered by [docs/plans/land-handoffs.md](docs/plans/land-handoffs.md) (planned 2026-12-14, tasks `land-handoffs-t01`…`t09`):
- Every case where land stops for a person gets a fixed reason and next step.
- Land shares each open PR's record on GitHub, with its hold and fix counts, under `refs/factory/land/tasks/`, along with each land instance's state under `refs/factory/land/boards/`. Leased pushes keep concurrent lands from losing an update, so the caps hold across machines.
- A PR that needs you gets one land comment, edited in place, and the `factory: needs you` label. Land prints a "needs you" block (PR, why, what to do, what it blocks) and a reminder at most every 30 minutes.
- Every board's refresh caches the records. `factory status`, `factory show` and the web page read that cache. The web page's Needs you lists only what needs you, and PRs land is handling move to a Landing section.

## 33. Status and the web page are hard to read

**Gap.** On 2026-12-28 one crashed landing filled 17 lines of `factory status` with the same git error twice, and two blocks of the web page. The terminal and the web page decide separately what needs you, so a task that failed without a pull request was on one list and not the other. The web page repeats its counts, lists all 31 plans on two pages, and shows weeks-old log lines as the latest.

**Plan.** [docs/plans/polish.md](docs/plans/polish.md) (planned 2026-12-29, tasks `polish-t01`…`t12`; t01 is ready now):
- One board model decides what needs you, what is running, what is landing and what is next, for the terminal and the web page.
- `factory status` and `factory top` share one layout: what needs you first, each with the command that fixes it, and one line per open plan.
- The web page keeps its dark look and loses what repeats: two pages in the navigation, three lights in the header, errors in one sentence. The [mockups](docs/design/webui/README.md) and the stylesheet are done; the tasks move one page at a time.

## 36. Nothing deploys what the factory builds

**Gap.** The factory takes work to the release branch and stops. Publishing a package, updating servers or sending a build to a store is done by hand, differently in every project, and nobody checks whether a release needs something special, such as new servers that can't read the old data. `factory deploy` exists, but it builds a machine for the worker.

**Plan.** [docs/plans/app-deploy.md](docs/plans/app-deploy.md) (planned 2027-01-01, tasks `app-deploy-t01`…`t14`, after [polish](docs/plans/polish.md) and [wiki](docs/plans/wiki.md)):
- A repository lists its apps. Each has its own written instructions, credentials and checks, so a library, a web service and a mobile app can live together.
- `factory deploy` runs a flow for each app that changed: a planner, a deploy agent on staging, checks the factory runs itself, and a reviewer. Then it waits for you.
- `factory deploy --approve APP` takes that exact commit to production, and `--rollback APP` undoes it the way its plan says.
- Only the deploy agent holds credentials, for one environment at a time, and never production's before you approve.
- The command that builds a worker machine becomes `factory devbox`.
- Starting deploys automatically, more environments, and limiting which hosts a deploy can reach stay open.
