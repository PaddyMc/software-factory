# Software factory

`factory run <plan>` turns each **task contract** in a plan into a **pull request** for you to review. For every task, four AI agents (planner, builder, reviewer, verifier) work in a sandboxed git worktree, and a PR opens only when every deterministic check passes. Agents never push, merge or see secrets. By default, you merging the PR is the approval; with `land:` configured, the factory lands ready PRs on a trunk and your merge of the promotion PR approves the release.

- [Architecture](docs/architecture.md): how a task goes from contract to PR, stacked PRs, conflicts, CI fixes, gates and the sandbox.
- [Reference](docs/reference.md): configuration, task contracts, skills, every command and flag, troubleshooting.

## Install

Prerequisites (Linux only): `uv`, `git`, `gh` (authenticated), bubblewrap (`bwrap`), and your project's toolchain.

```bash
uv tool install git+https://github.com/PaddyMc/software-factory
uv tool upgrade software-factory     # later, to update
```

To work on the factory itself, install from a checkout so your edits apply straight away:

```bash
uv tool install --editable /path/to/software-factory
```

`factory version` shows what is installed. An editable install also shows the commit it runs, as its checkout's `git describe`.

## Set up a repository

```bash
cd your-repo
factory init                    # .factory/config.yaml, skills, a starter plan, an AGENTS.md section
$EDITOR .factory/config.yaml    # where plans live, test commands, models, sandbox
factory config                  # the effective settings, and where the state lives
```

Re-running `factory init` is safe: it keeps existing files, and `--force` overwrites them. See [what it writes](docs/reference.md#factory-init) and [every config key](docs/reference.md#configure-a-project).

## Run tasks

A task is a fenced YAML contract in a plan, by default under `docs/plans/` ([format](docs/reference.md#task-contracts)). `/plan-workstream` in Claude Code or OpenCode (`$plan-workstream` in Codex) writes plans with you. Credentials come from the environment, so each shell or service is its own instance: see [credentials](docs/reference.md#credentials). To use Ollama Cloud or another OpenAI-compatible API, see [custom endpoints](docs/reference.md#ollama-and-other-openai-compatible-endpoints).

```bash
export OPENROUTER_API_KEY=sk-or-...
export GITHUB_TOKEN=github_pat_...  # optional: this instance's GitHub identity, instead of your gh login
uv sync                         # or cargo fetch, npm ci, …: the sandbox is offline, so fetch dependencies first

factory validate-plan           # check the contracts
factory sync                    # load them into the db
factory status                  # what needs you, running and next work, then open plans
factory status -v               # every plan and task (also --verbose)

factory run <plan>              # every task in a plan, one PR each (a plan's file name or path)
factory run <task-id>           # one task, in the foreground
factory top                     # live dashboard, in another terminal
factory web                     # the board as a page on 127.0.0.1:8765, with a button per command
```

Plain `factory status` starts with **Needs you**, giving each reason and the command to resolve it (including `factory run <task-id>` for a failed task without a PR). **Running**, **Landing** (with `land:` configured), **Next** and **Plans** follow, with one progress line per open plan. A stopped lander is one two-line Needs you entry ending in `factory land --watch`. An empty board says `No tasks yet.` and points to `factory sync`. Use `factory status --no-color` or `NO_COLOR=1` to suppress colours and hyperlinks; redirected output has neither. Use `-v` or `--verbose` for the full board; `factory status <plan>` always prints the full selected plan, even when finished. `--json` emits every selected row without text lines in either mode.

`factory web` opens a page that says what needs you, where every button runs the `factory` command you'd type ([the web page](docs/reference.md#the-web-page)); `factory stop <task>` stops one running task.

Read one task's saved model reasoning with `factory thoughts TASK` (add `--role`, `--step`, `--attempt` to filter, or `--follow` to watch). On the web board, open **Thoughts** beside the task heading, or visit `/tasks/TASK/thoughts`: the same chronological entries have role, flow-step and attempt filters, plus links back to the exact transcript turn. Long thoughts keep their complete text behind a fold, and a running task's timeline refreshes with its handoffs.

A task whose dependency isn't merged yet is built on top of the dependency's open PR, so one run covers the whole plan. Without `land:` configured, merge from the bottom of each stack up, and after each merge run:

```bash
factory status --refresh        # records the merge, moves the PRs stacked on it, flags conflicts and failing CI
```

If a task fails, `factory show <task-id>` shows each step's report and `factory logs <task-id> -f` follows its log. Run the task or its plan again to retry. More in [troubleshooting](docs/reference.md#troubleshooting).

## Run it on a devbox

`factory deploy` provisions and bootstraps a Hetzner Cloud devbox for you. It spends real money and must be run by you, never by an agent. Add the provider to `.factory/config.yaml`; the other settings default to a `cx33` server named `factory-devbox` in `fsn1`, running Ubuntu 24.04:

```yaml
deploy:
  provider: hetzner
```

Install Terraform or OpenTofu on your machine and make sure the public key at `~/.ssh/id_ed25519.pub` exists (or set `deploy.ssh_key`). Export `HCLOUD_TOKEN` with a Hetzner Cloud API token. For the box's GitHub login, create a fine-grained personal access token scoped to this repository with **Contents, Pull requests and Workflows read and write**, and **Actions, Checks and Commit statuses read**, then export it as `FACTORY_DEPLOY_GH_TOKEN`. Also export the key for each configured model provider. Then preview and apply:

```bash
export HCLOUD_TOKEN=...
export FACTORY_DEPLOY_GH_TOKEN=...
export OPENROUTER_API_KEY=sk-or-...   # or your configured provider's key
factory deploy --dry-run              # render, init and plan; no box and no bootstrap
factory deploy
```

The command prints the box's IPv4 address and the cloned repository path. It installs the dependencies, authenticates `gh`, writes the provider environment, clones the repository, installs the matching factory, checks bubblewrap and runs `factory sync`. Starting the worker remains a separate, deliberate step:

```bash
ssh factory@IPV4
cd REPO
factory start --budget USD
```

See [Deploying a devbox](docs/architecture.md#deploying-a-devbox) for the bootstrap and secret-handling details, defaults, re-runs and the web tunnel. To delete the server and its local board, run `factory deploy --destroy --yes`; its PRs stay on GitHub.

For a by-hand setup instead, a box needs Linux, bubblewrap (`bwrap`), `uv`, `git`, an authenticated `gh`, the project's toolchain and cached dependencies, and the provider key for its configured models in the worker's environment. Keep `OPENROUTER_API_KEY` (or the configured provider's key) in the shell that starts the worker; agents never receive it.

Clone the factory and install the factory itself as editable so a checkout update takes effect straight away. Then clone and prepare the target repository in the usual way:

```bash
git clone https://github.com/PaddyMc/software-factory.git
uv tool install --editable ./software-factory

git clone https://github.com/OWNER/REPO.git
cd REPO
gh auth login                     # skip when gh is already authenticated
export OPENROUTER_API_KEY=sk-or-...
uv sync                           # or the target project's own dependency fetch
factory sync                      # load every configured plan into this box's board
```

Start `factory start --budget USD` inside a terminal multiplexer. For example, this worker covers every plan on this board with a daily budget of 20 USD:

```bash
tmux
factory start --budget 20
```

The worker is a foreground process. Keeping it alive is up to the box: use tmux, screen, or a service you write. The factory ships no service unit or container setup. `factory stop worker` stops the worker and its task children; Ctrl-C leaves the children running so they can finish their PRs.

To watch from another machine, serve the board on the box without opening a browser there:

```bash
factory web --no-open
```

Then tunnel the loopback-only page from the other machine and open `http://127.0.0.1:8765` locally:

```bash
ssh -L 8765:127.0.0.1:8765 HOST
```

Several boxes can work one backlog, each with its own board, because every run claims its task with a draft PR before agents start. A live claim keeps the other boards from starting a duplicate, and a claim silent for 30 minutes can be taken over. Each box's `--budget` counts only that box's spend, not the other boxes' runs. See [the worker](docs/architecture.md#the-worker) and [claims](docs/architecture.md#claims) for polling, updates, retries, signals and claim cleanup.

## Land on a dev branch

Use a lightly protected `dev` branch as the integration trunk, with `main` as the release branch. Factory PRs target `dev`; `factory land` merges the ready ones while `dev` is green, and a human merges the promotion PR into `main`.

Create `dev` from `main`, keep the maintainer's checkout on that trunk, and opt in under `.factory/config.yaml`:

```sh
git push origin main:dev
git switch -c dev --track origin/dev
```

```yaml
trunk: dev
land:
  release: main
  method: squash
  max_holds: 2
  require_checks: true
```

Run CI on **pushes to `dev`** as well as on pull requests. The push checks are essential: every landing moves `dev`, and the next landing waits for CI on that new head. For this repository the workflow trigger is:

```yaml
on:
  push:
    branches: [main, dev]
  pull_request:
```

### Protect the two branches

On `main`, require a pull request and an approving review, the CI checks, the manually started `live smoke` check, and the `release review` status. On `dev`, require the CI checks but **no approving review** (`required_pull_request_reviews` is `null`), so the lander can merge through GitHub's API. These commands use this repository's check names; adapt the contexts to your own jobs. The release-review requirement puts the releaser's PROMOTE/HOLD result at the human release merge; it does not make `factory land` pause on a HOLD.

For `main`:

```sh
gh api --method PUT repos/{owner}/{repo}/branches/main/protection --input - <<'JSON'
{
  "required_status_checks": {
    "strict": true,
    "contexts": [
      "tests (incl. end-to-end pipeline with a scripted model)",
      "package",
      "end-to-end: a plan to the release branch through dev",
      "live smoke",
      "release review"
    ]
  },
  "enforce_admins": true,
  "required_pull_request_reviews": {
    "required_approving_review_count": 1
  },
  "restrictions": null,
  "required_linear_history": false,
  "allow_force_pushes": false,
  "allow_deletions": false
}
JSON
```

On `dev`, set `strict` to `false`. GitHub still requires the listed checks on each PR. When one independent PR lands, the next can land after CI passes on the new `dev` head without first updating its own branch.

```sh
gh api --method PUT repos/{owner}/{repo}/branches/dev/protection --input - <<'JSON'
{
  "required_status_checks": {
    "strict": false,
    "contexts": [
      "tests (incl. end-to-end pipeline with a scripted model)",
      "package",
      "end-to-end: a plan to the release branch through dev"
    ]
  },
  "enforce_admins": true,
  "required_pull_request_reviews": null,
  "restrictions": null,
  "required_linear_history": false,
  "allow_force_pushes": false,
  "allow_deletions": false
}
JSON
```

Branch protection is a repository-admin operation done by a human, not by a factory agent. The token used for landing needs permission to read PRs and checks, comment, and merge into `dev`; it needs no merge permission on `main`.

### Run the lander

Preview one pass, then run it once or keep watching:

```sh
factory land --dry-run
factory land --watch
```

A watcher polls every 120 seconds by default (`--poll SECONDS` changes this), and only one `factory land` process can run on a board. Each ready head needs green PR checks, a gate pass at that head, and the read-only lander's `VERDICT: MERGE`. High-risk contracts and changes to `.factory/`, `.github/` or guidance files stay with a human. A `HOLD` goes back for rework up to `land.max_holds`; see [Landing on the trunk](docs/architecture.md#landing-on-the-trunk) for all readiness rules.

**Several machines can run `factory land` against one repository.** They share each PR's handoff, their instance state and the hold/fix caps through the git refs under `refs/factory/land`; each board's refresh caches those records. When land **needs you**, run `factory status --refresh`: the terminal's **Needs you** section gives each reason with its exact command, and **Landing** lists the other PRs in flight. The web page's **Needs you** section shows the same records, and the PR carries a `factory: needs you` label and a land comment with the `do:` instruction. `factory show TASK` has the full record under `## land`.

Land fixes **conflicts, failing CI and its own HOLDs** by itself: it starts background `fixer → gates → fix-review` runs on the existing PRs, then lands a fixed head only after fresh CI, gates and lander review. A PR that is merely behind the trunk gets a no-agent replay instead. `land.max_fixes` (default **2** per fresh build) and `land.max_holds` (default **2**) bound automatic rework; `land.fix_max_cost` (default **3 USD per fix**) bounds its spend and `land.fix_parallel` (default **2**) bounds concurrent fix children. Human review requests, someone else's push and a PR at either rework cap still wait for a person. The fixer and fix reviewer spend from the **same `OPENROUTER_API_KEY`** and credits as the factory's other model calls; no extra key or service is needed. See [Fixes](docs/architecture.md#fixes) for the flow and handoff rules.

If `dev` is **red**, landing stops altogether—even for PRs whose own checks are green. Fix the failure, then use the check run's **Re-run failed jobs** action or `gh run rerun RUN_ID --failed` to re-run a failed check. Wait for every check on the current `dev` head to pass. If there are no checks yet, confirm the workflow runs on pushes to `dev`.

To make the lander's merges and comments appear under a separate GitHub identity, give the maintainer-started command that identity's token:

```sh
GH_TOKEN=<token-for-the-factory-identity> factory land --watch
```

The token stays in the factory process's environment; agents do not receive secrets or call `gh`. Run the watcher from the checkout on `dev` and leave it running while plans produce PRs.

### Promote to the release branch

First add `OPENROUTER_API_KEY` as an **Actions repository secret**. The live smoke needs it to run the repository's pinned models with `factory bench run --require-solved`.

A hand-run `factory promote` also runs the read-only **releaser** on the whole promotion. Its shell needs `OPENROUTER_API_KEY` (or the key for its configured model provider), separate from the Actions secret. It spends **one review per trunk head**, reusing a PROMOTE or HOLD already recorded at that head; failed reviews can be retried. `factory land` promotes without running the releaser. Use `--no-review` to skip it explicitly, `--model SPEC` to override its model, or `factory promote --show` to read the newest full report. `--dry-run` runs no agent and changes nothing on GitHub.

When `dev` is ready to release, open or update the promotion PR and start the live smoke on its head:

```sh
factory promote
gh workflow run live-smoke.yml --ref dev
```

Do not move `dev` between starting the smoke and merging its promotion PR: the smoke must belong to the PR's exact head. Read the [Release review](docs/architecture.md#release-review) section and the PR's verdict before merging. Wait for `live smoke` and the other required checks to pass, then have a human merge the promotion PR into `main` **with a merge commit** (not a squash or rebase), for example with `gh pr merge PROMOTION_PR --merge`. That merge is the human release approval. If `main` has commits `dev` lacks, merge `main` into `dev` first and repeat the checks.

This repository's [`.github/workflows/live-smoke.yml`](.github/workflows/live-smoke.yml) is an example for other projects: it is manual-only, checks out the ref on which it was started, uses a throwaway `$FACTORY_HOME`, and runs the shipped bench cases with the pinned models. Copy and adapt its case inputs and required secret when setting up another trunk.

## Run the tag gate

The **tag gate** proves a release path with real models, not scripted ones. It materializes the shipped **notes** project — a small notes REST app with **three tasks** — and drives `factory sync`, `factory run`, `factory land` (the real lander) and `factory promote` against a local origin and a local GitHub stand-in. It then merges the dev → main **promotion PR** and runs **hidden checks** on main's head; those checks are never given to the agents.

A local run needs the **configured models' provider keys** in the environment. On this repository that key is `OPENROUTER_API_KEY`; export it before running. It also needs **bwrap** (bubblewrap) for the sandbox and **node** for the JavaScript checks, alongside git and Python.

```bash
factory tag-gate
factory tag-gate --max-cost 12 --out /tmp/tag-gate
factory tag-gate --dry-run
```

The total board spend cap is **$10** by default; `--max-cost USD` changes it. `--dry-run` materializes and validates the project and prints its steps, models and budget without calling a model. The run directory defaults to `$FACTORY_HOME/tag-gate/TIMESTAMP/`; `--out DIR` chooses it. A real run leaves **`summary.md`** there — pass/fail, the failed step, per-task status, lander verdicts, spend and hidden-check results — plus machine-readable `summary.json` and the step **`logs/`** in `logs/`. Read the summary first on a failure, then that step's log. See [The tag gate](docs/architecture.md#the-tag-gate) for the pass rule and timeout.

On GitHub the `tag gate` workflow runs on **every push to `main`**. To run it by hand on another branch:

```bash
gh workflow run tag-gate.yml --ref dev
gh workflow run tag-gate.yml --ref dev -f max_cost=12
```

The run's **job summary** shows the result, and the **`tag-gate` artifact** contains the whole run directory, including both summaries and the logs.

Tag a release **in this order**:

1. Merge the **promotion PR** into `main`.
2. Wait for **`tag gate`** to pass on **main's head** (the push starts it; you can also start it with `gh workflow run tag-gate.yml --ref main`).
3. Tag **that commit** and push the tag:

   ```bash
   git tag -a v0.2.0 <main-head-sha> -m "Software factory v0.2.0"
   git push origin refs/tags/v0.2.0
   ```

4. If the tag was pushed before the gate passed, wait for the pass and then **re-run the release workflow** (`gh run rerun RUN_ID`). `release.yml` refuses to publish until the tagged commit has a successful `tag gate` check.

The **live smoke** is different: it starts only by hand and runs small `factory bench` cases with real models, but never lands or promotes.

## Where things live

The state is local to your machine, in `$FACTORY_HOME`. That defaults to `~/.local/share/factory/<name>`, where `<name>` is `name` in `.factory/config.yaml` (the repository's directory name by default).

| Path | Contents |
|---|---|
| `$FACTORY_HOME/factory.db` | The SQLite database: every task's status, branch, PR and cost, and every agent run (older schemas migrate in place) |
| `$FACTORY_HOME/worktrees/<task>/` | The task's git worktree, on branch `factory/<task>` |
| `$FACTORY_HOME/worktrees/factory-wiki/` | The knowledge crew's worktree on branch `factory-wiki` for a project named `factory`; generally `worktrees/<name>-wiki/`, present only while an ingest or lint needs it |
| `$FACTORY_HOME/logs/<task>.log` | Stage changes, agent messages, tool calls, gate results |
| `$FACTORY_HOME/logs/wiki.log` | Knowledge crew ingests, reviews, lints, commits and failures (only when `wiki` is configured) |
| `$FACTORY_HOME/transcripts/<task>/NNNNN-ROLE-ATTEMPT.jsonl` | A full transcript per role step: system prompt, messages, tool calls and results, usage, cost, and the reasoning each model returned |
| `$FACTORY_HOME/transcripts/wiki/` | One transcript per ingester, wiki-reviewer or linter attempt |
| `$FACTORY_HOME/cache/` | Shared build caches, and the OpenRouter price list (refreshed daily) |

To keep a separate board, for example for experiments, set `FACTORY_HOME` or `home:` in the config. Inside the repository, the factory's only files are the ones [`factory init` writes](docs/reference.md#factory-init) and your plans.

## Development

```bash
uv run pytest -q tests
```

How the tests are put together: [architecture](docs/architecture.md#development). What's planned next: [known limitations](docs/architecture.md#known-limitations-and-next-steps) and [`NEXT.md`](NEXT.md).

---

Extracted from the Cleartree project's factory, which keeps its own project-specific copy.
