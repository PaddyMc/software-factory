# Working with the software factory

This repository uses the software factory to turn reviewed task contracts into pull requests. A plan describes the work; the factory builds each task in an isolated worktree, runs its deterministic gates, and opens a PR only when the run succeeds. Agents never push, merge, or receive secrets.

The repository's settings live in [`.factory/config.yaml`](../.factory/config.yaml). In particular, plans are read from `docs/plans/`, the default agent flow is `strict`, the unit-test gate is `uv run pytest -q`, and every task adds its own entry under `docs/sessions/`.

## Plan work

Use the planning skill to scope a workstream and write its task contracts:

- Claude Code or OpenCode: `/plan-workstream`
- Codex: `$plan-workstream`

The skill writes a plan under `docs/plans/`. Each task is an eight-key YAML contract with an id, a goal, specification references, dependencies, non-goals, acceptance criteria, offline verification commands, and a risk level. Keep task status out of the plan: it belongs to each maintainer's local factory board.

Check the contracts before opening the plan PR:

```bash
factory validate-plan docs/plans/<plan>.md
```

The plan itself is reviewed by a human. After its PR merges into `dev`, load the reviewed contracts from an up-to-date checkout and inspect the board:

```bash
factory sync
factory status <plan>
```

`factory validate-plan` without a plan argument checks every configured plan. `factory sync` loads contracts but does not start agents.

## Run tasks

Fetch dependencies first because agent commands run offline. The shell that starts a run also needs the configured model provider's credentials; for this repository that is `OPENROUTER_API_KEY`.

```bash
uv sync
export OPENROUTER_API_KEY=...
factory run <plan> --parallel 3 --max-cost 10
```

Use `factory run <task-id>` instead to run one task in the foreground. A plan is named by its file name without `.md`, or by its path. Add `--flow <name>` to override the configured `strict` flow for that run.

The strict flow writes and red-checks acceptance tests where needed, builds the change, runs the gates, performs a proving review, and prepares the verifier's PR report. Each task gets its own branch and PR. Dependent tasks can build on open dependency PRs, forming a stack; merge such stacks from the bottom up.

To process the backlog unattended, run `factory start --budget <usd>` in a persistent terminal after `factory sync`. A failed standalone run does not retry by itself: inspect it with the commands below, then rerun the task or plan.

## Watch and diagnose runs

In another terminal, use:

```bash
factory status                 # compact board: active, ready, and problem tasks
factory status --refresh       # also reconcile PRs, reviews, merges, and CI with GitHub
factory top                    # live dashboard
factory logs <task-id> -f      # follow one task's log
factory show <task-id>         # status, failure note, and every agent report
```

`factory show <task-id> --step <step>` focuses on one step, such as `test`, `build`, `review`, or `verify`. For a browser view, `factory web` serves the same board at `http://127.0.0.1:8765`; its buttons run the corresponding factory commands. Use `factory stop <task-id>` to stop a running task.

## Review a task

Review the factory PR's **What changed**, **What to check**, and **Checks** sections together with the task contract. For a second opinion using the same gates and reviewer checklist as the factory, invoke:

- Claude Code or OpenCode: `/review-task <task-id> [ref]`
- Codex: `$review-task <task-id> [ref]`

The optional ref defaults to `factory/<task-id>` when that branch exists, otherwise `HEAD`. The review skill runs `factory gates`, checks every acceptance criterion and non-goal, and reports **APPROVE** or **REQUEST CHANGES** with file-and-line evidence. It is report-only: it never edits, commits, pushes, or merges. A green factory run and an approving review do not replace the human merge decision.

If a GitHub review requests changes, run `factory status --refresh` followed by `factory run <task-id>` to give that feedback to the builder and re-run review and every gate.

## Land and release

This repository targets the `dev` trunk and enables landing into it. Preview readiness, then run one landing pass or keep watching:

```bash
factory land --dry-run
factory land --watch
```

The lander merges only ready PRs while `dev` is green. High-risk contracts and changes to factory configuration, workflows, or repository guidance remain human-only. When merging a stack by hand, merge bottom-up and run `factory status --refresh` after every merge so dependent PRs are retargeted and updated.

`factory promote` opens or updates the promotion PR from `dev` to `main`. After its required checks and live smoke pass on the exact promotion head, a human merges that PR with a merge commit; this is the release approval.

See the [architecture guide](architecture.md) for the pipeline, gates, stacking, and sandbox, and the [reference](reference.md) for every command and configuration option.
