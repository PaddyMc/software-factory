# Reference

Configuration, task contracts, skills, commands and troubleshooting. To install and run the factory, see the [README](../README.md); for how it works, see [architecture](architecture.md).

---

## `factory init`

Run it at the root of a repository (any subdirectory works; it finds the main checkout). It writes:

| File | What |
|---|---|
| `.factory/config.yaml` | Settings, every key documented in comments. `name` is the directory name, `session_log: docs/sessions` is on, `unit_tests` is guessed from `Cargo.toml` (`cargo test --workspace`) or `pyproject.toml` (`uv run pytest -q`), and the default, strict and secure flows are written out. `--wiki` adds or sets `wiki:` |
| Wiki directory (with `--wiki DIR`) | The opt-in knowledge wiki at the repository-relative `DIR`: `SCHEMA.md`, `index.md` and `log.md`. For example, `--wiki docs/wiki` creates `docs/wiki/` |
| `.claude/skills/{plan-workstream,review-task,factory-ops}/` | The workflow skills, copied from the installed factory |
| `.agents/skills/{plan-workstream,review-task,factory-ops}` | Relative symlinks to those same skill folders, for Codex discovery |
| `docs/sessions/README.md` | The session-log convention, when the directory is new or empty |
| `docs/plans/example.md` | When the repository has no plans yet: the contract format and one valid, runnable task. Replace or delete it before `factory run` |
| `AGENTS.md` | A "Software factory" section between `<!-- factory:begin -->` and `<!-- factory:end -->`. It goes into the first `guidance` file that exists (so a `CLAUDE.md`-only repository gets it there), and `AGENTS.md` is created when there is none |

Re-running is safe: existing files are kept (`keep … (exists; --force overwrites)`), and only the text between the markers is replaced. `--force` rewrites the files, which is how skills pick up a new factory version. `--no-skills` skips the skills, `--session-log DIR` picks another log directory, and `--no-session-log` turns the requirement off. `--wiki DIR` enables the knowledge wiki at that repository-relative directory; use `factory init --wiki docs/wiki` for the conventional location. On an existing config it appends `wiki:` when that key is absent, and existing wiki files are kept unless `--force` is used. Plain init leaves the wiki disabled.

Codex links are also added when re-running `factory init` in a repository initialized by an older version. Existing files and directories at the Codex skill paths are preserved, even with `--force`; an existing symlink to a different target is replaced only with `--force`. To refresh the skill instructions for Codex after upgrading, use `factory init --force` (this also rewrites the other scaffolded files).

---

## Configure a project

`.factory/config.yaml`. Every key is optional; `factory config` prints the effective values.

| Key | Default | Meaning |
|---|---|---|
| `name` | repo directory name | Names the state directory `~/.local/share/factory/<name>` |
| `home` | — | State directory override (`$FACTORY_HOME` wins over both) |
| `plans` | `["docs/plans/**/*.md"]` | Markdown files holding task contracts |
| `exclude` | `[]` | Globs never read as backlog (e.g. `docs/ideas/**`) |
| `trunk` | the checkout's branch | The branch factory PRs build on and target, and the only branch `factory land` merges into |
| `land` | — | Enables `factory land` and `factory promote`; requires `trunk`. Without it, neither command runs |
| `land.release` | `main` | The promotion PR's base, which must differ from `trunk`; only a human merges into this release branch |
| `land.method` | `squash` | Merge method for the trunk: `squash`, `merge` or `rebase` |
| `land.max_holds` | `2` | Lander HOLDs returned for automatic rework per fresh build; the next hold waits for a human |
| `land.max_fixes` | `2` | Background fixes `factory land` may start for a task per fresh build, across conflicts, failing CI and lander HOLDs. At this count the task waits for a human; a fresh build resets it |
| `land.fix_max_cost` | `3` | Dollar budget passed to each land-started fix as `--max-cost`; it covers both agent calls and all of that run's attempts |
| `land.fix_parallel` | `2` | Maximum background fix children one `factory land` process runs at once. Additional eligible tasks are considered on a later pass when a slot is free; this is a concurrency limit, not a per-task fix cap |
| `land.require_checks` | `true` | Require at least one finished, passing CI check on a PR head before it can be ready. Trunk checks are always required |
| `guidance` | `["AGENTS.md", "CLAUDE.md"]` | Repository guidance: the first file that exists is appended to every agent's prompt |
| `wiki` | — (disabled) | Repository-relative directory for the knowledge crew's durable pages, normally `docs/wiki`. Setting it enables base-commit wiki reading and the `wiki_untouched` gate; `factory init --wiki DIR` scaffolds and sets it, and the `factory wiki` subcommands operate on it. See [Repository wiki](#repository-wiki) |
| `session_log` | — | Directory: every task must add its own `<dir>/<today>-<task id>.md` (`session_log` gate) |
| `e2e.dir` | — | Every task must add a new test directly under this directory (`e2e_written` gate) |
| `e2e.language` | `rust` | How new tests are found: `rust` (`#[test]`, `#[tokio::test]` fns) or `python` (`def test_*`) |
| `e2e.run_new` | — | Command run per new test; `{target}` = file stem, `{name}` = function, `{path}` = repo-relative file |
| `e2e.run_all` | — | The whole suite (used with `--full-e2e`, or when `run_all_when` matches) |
| `e2e.run_all_when` | `[]` | Regexes over changed paths that run the whole suite instead of only the new tests |
| `unit_tests` | `[]` | Commands for the `unit_tests` gate |
| `lockfiles` | common lockfiles | Files the `diff` gate notes when they change |
| `security` | — | Any mapping, including `{}`, enables the `secrets` and `guarded_paths` gates in every flow. `security.guarded_paths` (`[]`) adds globs to the guarded CI, factory, skill, guidance and lockfile defaults; `security.allow_secrets` (`[]`) names paths whose credential-pattern matches are counted but do not fail; `security.threat_model` (none) is a repository-relative Markdown file read from the main checkout into each security step's prompt (capped at 8,000 characters). A missing configured threat-model file refuses the run before any work |
| `dependency_sources` | cargo registry and git sources, rustup toolchains | Directories the agents' file tools may also read, by absolute path (never write). Entries may start with `{root}` for the main checkout and contain globs; each matching directory is included, and an unmatched glob is ignored |
| `test_paths` | `[]` | Globs where a `test` step may write, in the syntax of `plans` and `exclude`; required by a flow with a test step (`factory run` refuses without it) |
| `web` | — | Web tools for steps with `web: true`; see [Web access](architecture.md#web-access). `web.allow` (`[]`) and `web.block` (`[]`) are host globs, and block entries may also be URL prefixes; `web.max_fetches` (`20`) and `web.max_searches` (`10`) are per-agent-run limits; `web.search.engine` (none) is `searxng`, `brave`, `exa` or `tavily`, and `web.search.url` is required for `searxng` only. The other engines need `BRAVE_API_KEY`, `EXA_API_KEY` or `TAVILY_API_KEY` in the factory's environment. See [SearXNG setup](#searxng-setup) |
| `flow` | `default` | The flow `factory run` uses; `factory run --flow` overrides it per run. It is required whenever `flows:` is set. Without `flows:`, `default` is the fallback build → review → gates flow |
| `plan_flows` | `{}` | A map from plan file name (without `.md`) to a configured flow, giving each plan its own flow. It overrides `flow` for that plan; a run's or worker's `--flow` overrides both |
| `deploy.provider` | `hetzner` | Required in a `deploy:` block, and the only supported provider |
| `deploy.name` | `factory-devbox` | Server and deploy-directory name; 1–63 lowercase letters, digits and hyphens |
| `deploy.server_type` | `cx33` | Hetzner server type |
| `deploy.location` | `fsn1` | Hetzner location |
| `deploy.image` | `ubuntu-24.04` | Server image |
| `deploy.ssh_key` | `~/.ssh/id_ed25519.pub` | Public key allowed to log in as `factory` |
| `deploy.ssh_from` | `["0.0.0.0/0", "::/0"]` | CIDRs allowed to reach TCP 22. The default allows anywhere; narrow it to your own addresses |
| `deploy.engine` | first of `terraform` and `tofu` on `PATH` | Provisioner to run; an explicit value must be `terraform` or `tofu` |
| `flows` | — | Named agent flows: name → ordered step list, with no flows added by the config loader. `default` and `strict` are ordinary names that may be defined, changed or omitted. Without this key, the only configured flow is the fallback `default`: build → review → gates. A step is a kind string (`plan`, `test`, `build`, `review`, `security`, `verify`, `gates`) or a mapping with `kind` and optional `name`, `model`, `max_steps`, `loop`, `prove`, `candidates`, `web` and `shell`. Exactly one gates step; one is inserted after the last review or security (else build) step when omitted |
| `models` | `{}` | Model per step kind (`plan`, `test`, `build`, `review`, `security`, `verify`), the candidates `select` role, the `land` role, the `release` role, and the knowledge crew's `ingest`, `lint` and `wiki_review` roles, e.g. `{review: "anthropic:claude-…"}`; over the prompt's frontmatter |
| `max_steps` | `{}` | Model calls per agent run, per step kind (`plan`, `test`, `build`, `review`, `security`, `verify`), the candidates `select` role, the `land` role, the `release` role, and the knowledge crew's `ingest`, `lint` and `wiki_review` roles; over the prompt's frontmatter |
| `denied_commands` | `[]` | Extra regexes the agents' `run` tool refuses, matched anywhere in the command. Built in: git push/commit/reset…, `sudo`, `gh`, `terraform apply/destroy` and `factory`, matched only where the shell runs a command, so a heredoc body, a quoted string or a path that mentions one is allowed |
| `sandbox.image` | — | Optional Docker image reference. When set, agent and gate commands run in Docker even if `--no-sandbox` is passed; SWE-rebench preparation inspects or pulls the image and bench preflight resolves its exact id |
| `sandbox.mount` | — | Optional absolute path inside the container where the worktree is additionally mounted. Commands still execute in the worktree's host path; prepared SWE-rebench cases use `/testbed` so image tooling that names that path still works. Relative paths are refused |
| `sandbox.ro_binds` / `rw_binds` | rustup + uv read-only, `~/.cargo` writable | Host paths visible inside the sandbox (missing ones are skipped) |
| `sandbox.hide` | cargo credentials | Files masked with `/dev/null` |
| `sandbox.path` | `~/.cargo/bin`, `~/.local/bin` | Prepended to `PATH` |
| `sandbox.env` / `offline_env` | cargo/uv cache dirs / `CARGO_NET_OFFLINE`, `UV_OFFLINE` | Environment (`~` = home, `{cache}` = `$FACTORY_HOME/cache`); `offline_env` applies without `--network` |
| `sandbox.cache_dirs` | `target`, `uv` | Subdirectories of the shared cache to create |

**Agent flows:** choose a configured one with `flow:` (required with `flows:`) or `factory run --flow`; see [Agent flows](architecture.md#agent-flows) for how a flow runs. A repository without `flows:` runs the fallback `default`: builder → reviewer → gates → PR, with no planner or verifier. `factory config` prints the selected flow and every flow in effect, including this fallback.

```yaml
flow: careful
flows:
  lean:                           # no planner, gates decide, no verifier report
    - build
    - review
  careful:
    - plan
    - build
    - review
    - {name: second-review, kind: review, model: "anthropic:claude-opus-5-5"}
    - verify
  gates-first:
    - plan
    - build
    - gates                       # reviewers only see changes that pass the gates
    - review
    - verify
  default-trim: [plan, {kind: build, loop: [trim]}, review, verify]
  test-first:
    - plan
    - {name: tests, kind: build}  # prompt: .factory/agents/tests.md
    - build
    - review
```

Steps follow `[plan]? [test]? build+ (review | security | gates)* [verify]?`. There is at most one test step, directly before the first build step; it needs non-empty `test_paths`. In `lean`, `careful`, `default-trim` and `test-first`, a gates step is inserted after the last review; `gates-first` places it explicitly. Custom steps can set their own prompt, model and step limit as described under [Agent flows](architecture.md#agent-flows).

A step mapping also takes **`loop`**, a list containing any of `trim`, `map`, `nudge` and `resume` once each. The first three work on any agent step: `trim` caps reads and clears old tool results, `map` adds a repository map and spec references, and `nudge` warns near the step limit and about repeated edits or failures, and tells a tester that has written nothing by 40% of its limit to start. `resume` is valid only on build steps and carries the conversation into later attempts. **`prove`** is a boolean valid only on review steps: with `prove: true`, the reviewer gets sandboxed `run`, and CHANGES needs a reproduced failure or a `[scope]` blocker or major. Kind **`test`** runs the tester once before the builds; its tests are committed, red-checked and locked. Kind **`security`** adds a read-only security reviewer after the builds: a finding blocks only when critical/high severity, high confidence and a non-empty Exploit line coincide, while lower-threshold findings go to the PR without stopping the run.

A step mapping can also set **`web: true`** on a plan, test or build step: that step gets
`web_fetch`, and `web_search` when `web.search` is configured. The factory makes the requests on the
host, so the sandbox stays offline; the refusals and limits are under
[Web access](architecture.md#web-access). **`shell: readonly`** is valid on a plan step only: the
planner gets `run` in a read-only, offline view of the worktree, and every other tool becomes
read-only. Both are off when absent; `web` is a boolean and `shell` takes only `readonly`.

**Build candidates:** a build step mapping can set `candidates` (an integer from 2 to 5): the first
attempt of a fresh build builds that many candidates, each in its own worktree, and the gates judge
each. A flow with `candidates` needs one build step followed by the gates, so a candidate is judged
before a review. The flow's other steps are unchanged:

```yaml
flows:
  gates-first-x3:                        # the gates stay directly after the candidates build
    - plan
    - {kind: build, candidates: 3}
    - gates
    - {kind: review, prove: true}
    - verify
```

Only the first attempt of a fresh build makes candidates; later attempts and reworks make one change.
The `select` role's selector chooses among multiple passing candidates. One passing candidate is kept
directly, an invalid selector choice falls back to the smallest passing diff, and with none passing the
candidate with the fewest failing gates carries on. See [Build candidates](architecture.md#build-candidates)
for the selection, feedback and cost details.

The `strict` flow used by this repository and offered by the config template combines those options and omits the planner. Define or change it like any other configured flow:

```yaml
flow: strict
flows:
  strict:
    - {kind: test, loop: [map, trim, nudge]}
    - {kind: build, loop: [map, trim, nudge, resume]}
    - gates
    - {kind: review, prove: true, loop: [trim]}
    - verify
```

Choose a configured strict flow with `flow: strict` or `factory run TASK --flow strict`; see [The strict flow](architecture.md#the-strict-flow) for the red check, lock and proof rules. To price one behaviour alone, define the `default` and `default-trim` examples and bench them with `factory bench run --flow default --flow default-trim --repeat 3 --max-cost USD`.

The config template also writes out `secure`, the gates-first example plus a read-only security review:

```yaml
flow: secure
flows:
  secure:
    - plan
    - build
    - gates
    - review
    - security
    - verify
```

Select that definition with `flow: secure` as above or `factory run TASK --flow secure`. The step and the `security:` mapping are independent: the step can use the default verdict rules without the mapping, while the mapping enables the `secrets` and `guarded_paths` gates (and optional threat model) in every flow. Without `security:`, a run containing a security step warns that those protections are off. See [Security review](architecture.md#security-review) for the findings format, verdict outcomes and PR report.

The separate **`fix`** flow is the short loop `fixer → gates → fix-review`, available when the config does not define `flows.fix`. `factory run TASK --flow fix` reworks the existing PR of a `conflict`, `ci_failed` or `changes_requested` task, keeping its branch and base; it refuses a fresh-build or unblocked status. The fixer uses its shipped build prompt, repository map, trimming and nudges (60 model calls by default), the project gates run, and the fix reviewer uses its own shipped review prompt and trimming (40 calls by default). For a land-started fix, CHANGES returns to the fixer once, for two attempts, because land passes `--max-attempts 2`; a manual fix run keeps the default of three attempts. There is no verify step. See [Fixes](architecture.md#fixes) for the push lease and landing rules.

Print the exact prompts and their effective model and limits with `factory prompt fixer --flow fix` and `factory prompt fix-review --flow fix`. Repository prompt overrides are `.factory/agents/fixer.md` and `.factory/agents/fix-review.md`; both step names are reserved, and `flows.fix` may replace the flow. With `land:` configured, `factory land` starts this flow in the background for its own conflicts, failed CI and HOLDs, bounded by `land.max_fixes`, `land.fix_max_cost` and `land.fix_parallel`. A PR that merely trails the trunk is replayed without an agent instead.

**A Rust workspace** with a dedicated e2e crate (`my-e2e`); changes to the core crates run the whole e2e suite:

```yaml
name: my-chain
exclude: ["docs/ideas/**"]
session_log: docs/sessions
e2e:
  dir: crates/e2e/tests/
  language: rust
  run_new: "cargo test -p my-e2e --test {target} {name} -- --exact"
  run_all: "cargo test -p my-e2e"
  run_all_when: ['^crates/(core|consensus|node)/']
unit_tests: ["cargo test --workspace --exclude my-e2e"]
```

**Installed dependency sources.** `dependency_sources` entries may start with **`{root}`**, the
main checkout (not the task worktree), and may contain **globs**; a leading `~/` expands to the
user's home. An entry with a glob contributes each matching directory, in sorted order, and
a glob that matches nothing contributes nothing rather than failing. This makes an installed
virtualenv's version-exact sources readable:

```yaml
dependency_sources:
  - "{root}/.venv/lib/python*/site-packages"
  - "~/.cargo/registry/src"
```

Sources stay read-only and are reached by absolute path through `read_file` and `grep`. With
`shell: readonly`, the project rules also name the checkout's `.venv/bin/python` when it exists, so
a planner can run `python -c "import pkg; help(pkg.name)"` without writing.

**A Python project:**

```yaml
name: shop
plans: ["planning/**/*.md"]
e2e:
  dir: tests/e2e/
  language: python
  run_new: "uv run pytest {path}::{name}"
  run_all: "uv run pytest tests/e2e"
unit_tests: ["uv run pytest -q tests/unit"]
sandbox:
  ro_binds: ["~/.local/bin", "~/.local/share/uv"]
  rw_binds: []
  env: {UV_CACHE_DIR: "{cache}/uv"}
  offline_env: {UV_OFFLINE: "1"}
```

---

### SearXNG setup

[SearXNG](https://docs.searxng.org/) is the keyless search backend: run an instance the factory host
can reach, enable its JSON format, and point `web.search` at it. For a local throwaway instance:

```bash
docker run -d --name searxng -p 127.0.0.1:8888:8080 searxng/searxng:latest
```

In that instance's `settings.yml`, enable JSON and switch off the limiter that otherwise rejects
non-browser requests (the volume `-v "$PWD/searxng:/etc/searxng"` mounts a local configuration
directory):

```yaml
server:
  limiter: false
search:
  formats:
    - html
    - json
```

Then configure and enable a step:

```yaml
web:
  search:
    engine: searxng
    url: http://127.0.0.1:8888
flows:
  default:
    - {kind: plan, web: true}
    - {kind: build, web: true}
    - review
```

The URL is a **search endpoint**, not a page the fetch policy retrieves: a loopback SearXNG is
allowed, while `web_fetch` still refuses private and loopback targets. `factory run` probes the
configured SearXNG once before starting. If nothing answers, it prints
`warning: web search uses searxng at URL, but it did not answer: …` and **continues the run**:
`web_fetch` remains available, but `web_search` calls return an error until the instance answers.
Start the container before the run to make search available, or remove `web.search` to leave
fetch-only web access. Brave, Exa and Tavily instead take their key from the factory process's
environment; see the `web` row above and [Troubleshooting](#troubleshooting).

---

## Repository wiki

The optional knowledge crew maintains durable Markdown pages outside the task flow. Set `wiki: docs/wiki` (or another repository-relative path) under [Configure a project](#configure-a-project), or use [`factory init --wiki DIR`](#factory-init) to set it and scaffold `SCHEMA.md`, `index.md` and `log.md`. With no `wiki:` key, task prompts and gates are unchanged and the wiki commands refuse to run.

The ingester adds knowledge from one source at a time, the linter repairs the whole wiki, and the read-only wiki reviewer approves or returns findings. Every accepted change passes the mechanical check before it reaches the `factory-wiki` standing branch. See [The knowledge crew](architecture.md#the-knowledge-crew) for the pipeline.

### factory wiki check

`factory wiki check [--ref COMMIT] [--base DIR]`

Run the deterministic page and freshness checks on the Markdown files in the working tree; this command calls no model. By default it reads the configured `wiki:` directory, while `--base DIR` reads pages from `DIR` instead, such as a resolved worktree's wiki directory. It validates frontmatter, page kinds, source and commit existence, relative links, exact index coverage, log headings and size caps.

`--ref COMMIT` (default: the checkout's current `HEAD`) bounds source existence and staleness: the checker resolves cited paths at that commit and reports pages whose sources changed after their `verified` commit. It does **not** load the wiki pages themselves from `COMMIT`.

The exit status is **0** when there are no errors (stale pages alone still exit 0), **1** when any error is reported, including an unreadable ref, and **2** only when `wiki:` is not configured. Crew jobs run the same check on uncommitted worktree pages before review and commit.

### factory wiki ingest

`factory wiki ingest [PATH|task:ID ...] [--base REF] [--model MODEL] [--no-pr] [--limit N]`

Ingest each named source as a separate job. `PATH` is a repository file or directory that must exist at `REF`; `task:ID` reads a merged task's brief, including its change, reviewer findings, failed gates and human feedback. An unmerged task is refused. With no sources, the command selects the oldest merged tasks not already represented in the base or standing-branch log.

- `--base REF` sets the source and wiki base (default: `trunk:` when configured, otherwise the current branch; origin's tip is used when it can be fetched).
- `--model MODEL` overrides the configured ingester model for this run; the wiki reviewer keeps `models.wiki_review`.
- `--no-pr` keeps an accepted commit local and does not push or open/update a PR.
- `--limit N` caps automatic merged-task selection (default: **10**); it does not limit explicitly named sources.

Each job gets at most three ingester/check/reviewer attempts. A refused source or a job that never passes is not committed or pushed. Use `factory wiki status`, `$FACTORY_HOME/logs/wiki.log` and `$FACTORY_HOME/transcripts/wiki/` to diagnose the outcome.

### factory wiki lint

`factory wiki lint [--base REF] [--model MODEL] [--no-pr] [--max-pages N]`

Check the whole wiki and, when needed, give the linter its structural errors and stale pages with the commits and patches that changed their sources. The linter re-reads those sources, repairs pages, updates `verified` and the index, and appends a lint log entry. A clean wiki starts no agent.

- `--base REF` sets the source and wiki base (default: `trunk:` when configured, otherwise the current branch; origin's tip is used when it can be fetched).
- `--model MODEL` overrides the configured linter model for this run; the wiki reviewer keeps `models.wiki_review`.
- `--no-pr` keeps an accepted commit local and does not push or open/update a PR.
- `--max-pages N` limits the stale pages sent to the linter (default: **15**), stalest first; structural errors are not capped by this flag.

### factory wiki status

`factory wiki status`

Print the `factory-wiki` PR URL (or that none is open), merged tasks still awaiting ingestion, the current stale-page count and the last ten ingest/lint runs with their outcomes and reports. This command has no flags and starts no model run.

### Standing PR and task reads

Without `--no-pr`, each accepted ingest or lint pushes with a lease and opens or updates one **standing PR** for `factory-wiki`. A later job rebases the branch onto its requested base and adds to that PR until a human merges it. Review the PR's **Updates**, **Stale pages**, complete page diff, citations, `verified` commits and log entry before merging. A rebase conflict stops the crew before its agent starts and leaves the branch and PR unchanged; see [Troubleshooting](#troubleshooting).

Task steps instead read `index.md` and their role page from the task's base commit: `roles/planner.md`, `roles/builder.md`, `roles/reviewer.md` or `roles/verifier.md`. They never read the live standing branch. When `wiki:` is configured, the `wiki_untouched` gate rejects task changes under the wiki directory, so durable knowledge goes through the crew and its human-reviewed PR.

### Page format and its caps

Every content page is Markdown with YAML frontmatter containing `title`, `kind`, `sources` and `verified`:

```markdown
---
title: Task state
kind: module
sources:
  - factory/task_log.py
verified: 0123456789abcdef0123456789abcdef01234567
---

The board's states and transitions are …
```

`kind` is `module`, `concept`, `decision`, `overview` or `role`. `sources` cites the repository paths or `task:` ids supporting the page, and `verified` is the commit at which those sources were checked (use a full commit SHA). Local Markdown links must resolve, `index.md` must link every content page exactly once, and `log.md` records ingests and lints. `SCHEMA.md` defines the contract and is read-only to the ingester and linter.

The checker enforces these caps, including frontmatter in the file length:

| Page | Cap |
|---|---|
| Ordinary wiki page | **20,000 characters** |
| Role page under `roles/` | **3,000 characters** |
| Wiki index page (`index.md`) | **8,000 characters** |

### Crew models, prompts and step limits

Configure `models.ingest`, `models.lint` and `models.wiki_review`, plus their independent `max_steps` limits. For example, these are the shipped values:

```yaml
models:
  ingest: "openrouter:z-ai/glm-5.3"
  lint: "openrouter:deepseek/deepseek-v4-pro"
  wiki_review: "openrouter:z-ai/glm-5.3"
max_steps:
  ingest: 60
  lint: 40
  wiki_review: 40
```

Print each effective prompt, model and limit with:

```bash
factory prompt ingest
factory prompt lint
factory prompt wiki_review
```

A repository can replace the whole prompt with `.factory/agents/ingester.md`, `.factory/agents/linter.md` or `.factory/agents/wiki-reviewer.md`. Optional frontmatter supplies `model` and `max_steps`; explicit config values take precedence. The command-line `--model` overrides only the ingester or linter for that run; the wiki reviewer always uses `models.wiki_review`.

---

## Credentials

Each factory instance takes its credentials from its own environment, so two shells or services can run as different identities. They are never in the repository, and agents never see them: both sandboxes clear the environment.

| Variable | Needed | Used for |
|---|---|---|
| `OPENROUTER_API_KEY` | Yes, with the default models | The agents' model calls. `factory run` refuses to start without the key of every provider the roles use (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY` and `OLLAMA_API_KEY` for those providers) |
| `GITHUB_TOKEN` or `GH_TOKEN` | No | The GitHub identity. Unset: `gh` uses your `gh auth login`, and git fetches and pushes with the remote's own credentials (often your SSH key). Set: `gh` uses the token, and git fetches and pushes to github.com over HTTPS with it, an SSH remote rewritten for the call, so a PR and its commits come from the same account. `GH_TOKEN` wins when both are set |
| `HCLOUD_TOKEN` | For `factory deploy` | Hetzner Cloud API token. The provisioning engine reads it from your environment; it is not written to the rendered module or its state |
| `FACTORY_DEPLOY_GH_TOKEN` | For `factory deploy` (not destroy or dry-run) | Fine-grained GitHub personal access token scoped to this repository. Permissions: Contents, Pull requests and Workflows read and write; Actions, Checks and Commit statuses read. It is used only for `gh auth login --with-token` on the box |

`factory config` names the GitHub identity in use on its first line. git asks a credential helper for the token when it needs it, so the token is never on a command line or written to disk. Only github.com is handled; other hosts use git's own credentials.

A fine-grained token scoped to the repository needs Contents and Pull requests: read and write, Actions and Commit statuses: read (CI checks and job logs), and Workflows: read and write if a task may change `.github/workflows/`. A classic token needs `repo`, plus `workflow` for the same reason.

`factory deploy` also needs the environment key for every model provider the project uses (`OPENROUTER_API_KEY`, `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` or `OLLAMA_API_KEY`). It sends those keys and the dedicated deploy token to the box only over SSH standard input.

---

### Ollama and other OpenAI-compatible endpoints

`ollama:` models run on Ollama Cloud. Export its key and name the models in `.factory/config.yaml`, or for one run with `--model`:

```bash
export OLLAMA_API_KEY=...
```

```yaml
models:
  plan: "ollama:gpt-oss:120b"                  # everything after the first colon is the model name
  build: "ollama:deepseek-v4.1-flash:1214"
```

Use the names from `https://ollama.com/api/tags`, which have no `-cloud` suffix. For an Ollama server of your own, set `OLLAMA_BASE_URL=http://HOST:11434/v1`, use the names that server lists, and set `OLLAMA_API_KEY` to any value if it needs no key.

For any other OpenAI-compatible API, set `OPENAI_BASE_URL` and `OPENAI_API_KEY`, and use `openai:` models. That URL applies to every `openai:` model.

- **Always give the prefix.** It chooses the API and the key. Without it, the provider is guessed from the model's name.
- **Every role.** A role left out keeps its own model and still needs that provider's key.
- **No prices.** Costs show `-`, and `--max-cost` and `--budget` don't count this usage. Set a spending limit with the provider.
- **Tools.** The model must support tool calling. Match `--parallel` to the number of concurrent requests your plan allows.

## Task contracts

A plan carries a fenced `yaml` list. Each item has **exactly** these 8 keys; status lives in the database, never in the plan:

```yaml
- id: my-workstream-t01               # workstream-prefixed, unique across plans
  goal: "One observable deliverable"
  spec_refs: ["docs/spec/api.md#orders"]
  depends_on: []                      # task ids, may be in other plans; stacks on their open PRs, or waits
  non_goals: ["What not to do"]
  acceptance: ["Observable condition proving it is done"]
  verification: ["uv run pytest tests/e2e/test_orders.py::test_refund_flow"]
  risk: low                           # low | medium | high
```

`factory validate-plan` checks:
- schema;
- dependencies, including across plans and for cycles;
- command selection;
- placeholders.

It also warns about contracts whose verification runs a command the factory refuses (`terraform apply`, `sudo`, `gh`, `denied_commands`, …), and `factory run` refuses them: those tasks are done by hand.

Contracts don't fence the builder in: it can edit any file in the worktree. The goal and the non-goals bound the change, and the reviewer treats unrelated edits as findings. Plans without a task block are not executable. `/plan-workstream` writes plans in this shape (see [Skills](#skills)).

---

## Skills

`factory init` copies three agent skills into `.claude/skills/`. Claude Code loads them there, and OpenCode reads the same directory. Relative links under `.agents/skills/` let Codex load the same files, including references and invocation policy. They read the project's `.factory/config.yaml`, so they carry no project specifics.

| Skill | Codex invocation | Use | What it does |
|---|---|---|---|
| [`/plan-workstream`](../factory/templates/skills/plan-workstream/SKILL.md) | `$plan-workstream` | Before work starts | Grounds in the config, roadmap, plans and code; locks 2–4 strategic decisions with you; writes a plan whose contracts satisfy the configured gates; validates the contracts and opens a plan PR with the roadmap changes. Tasks are synced from the target branch after merge |
| [`/review-task TASK [REF]`](../factory/templates/skills/review-task/SKILL.md) | `$review-task TASK [REF]` | Before you merge | Runs `factory gates` (cheap, then full) on the task's branch, applies the reviewer agent's checklist, and reports APPROVE or REQUEST CHANGES. It never edits or merges |
| [`factory-ops`](../factory/templates/skills/factory-ops/SKILL.md) | `$factory-ops` or automatic | While running | Loads by itself on operational questions: starting runs, what's happening, why a task failed, requeues, holds, merging stacked PRs, resetting the board |

`/plan-workstream` and `/review-task` are explicit-invocation only. The factory's own agents (planner, builder, reviewer, verifier) are role prompts, not skills, and stay in the installed package.

In Codex CLI or the IDE extension, type `$` to select a skill or select it through `/skills`. If newly installed skills do not appear, restart Codex. Codex uses `$plan-workstream` and `$review-task`; the bare slash names in the table are the Claude Code/OpenCode invocation syntax. See the [official Codex skills documentation](https://developers.openai.com/codex/skills/).

Use `factory init --no-skills` to skip the skills, and `factory init --force` to refresh them after upgrading the factory (it also rewrites the other scaffolded files, so review the diff).

---

## Commands

| Command | Purpose |
|---|---|
| `factory init [--force] [--no-skills] [--session-log DIR \| --no-session-log] [--wiki DIR]` | Set the repository up: config, skills, session log, starter plan, guidance section, and the opt-in knowledge wiki with `--wiki DIR` (for example, `--wiki docs/wiki`) |
| `factory config` | Print the effective project settings, the state directory and the GitHub identity |
| `factory wiki check [--ref COMMIT] [--base DIR]` | Mechanically validate working-tree wiki pages from the configured directory or `DIR`; use `COMMIT` (default `HEAD`) for source existence and staleness. No model run; stale pages alone exit 0. See [Repository wiki](#repository-wiki) |
| `factory wiki ingest [PATH\|task:ID …] [--base REF] [--model MODEL] [--no-pr] [--limit N]` | Ingest repository sources or merged task briefs, one job per source; without sources, select up to 10 pending merged tasks |
| `factory wiki lint [--base REF] [--model MODEL] [--no-pr] [--max-pages N]` | Repair structural errors and stale wiki pages; cap the stale pages at 15 per run by default, stalest first |
| `factory wiki status` | Show the standing wiki PR, pending merged tasks, stale-page count and recent crew runs |
| `factory deploy [--dry-run] [--destroy] [--yes]` | Provision and bootstrap the Hetzner devbox named by the `deploy:` settings. `--dry-run` renders the module, initializes the provisioner and plans without applying or bootstrapping; `--destroy` destroys the box and everything on it and requires `--yes`. Run this yourself, not through an agent; see [Deploying a devbox](architecture.md#deploying-a-devbox) |
| `factory version` / `factory --version` | Print the installed version. From a git checkout of the factory (an editable install), it also adds that checkout's `git describe` — for `v0.1.0-25-ge5f6b95-dirty`, the last release tag is `v0.1.0`, the code is 25 commits past it at commit `e5f6b95`, and `-dirty` means uncommitted edits to tracked files. A checkout that hasn't fetched its tags shows an older tag or just the commit; run `git fetch --tags` |
| `factory prompt ROLE\|STEP [--flow F]` | Print a role's or flow step's prompt as the agents get it, with its model and step limit. A step name resolves within `--flow`, defaulting to the config's `flow` |
| `factory validate-plan [PLAN…]` | Check contracts |
| `factory sync` | Load every contract from the plans into the db (statuses kept) |
| `factory status [PLAN] [-v \| --verbose] [--refresh] [--json] [--no-color]` | The plain stored board puts **Needs you** first, with the reason and exact command for each action, then **Running**, **Landing** (when `land:` is configured), **Next** for ready queued tasks, and **Plans**, with one progress line per open plan. A failed task without a PR appears under Needs you with `factory run TASK`; a stopped lander is one two-line entry with `factory land --watch`. An empty board says `No tasks yet.` and points to `factory sync`. `--no-color` and `NO_COLOR=1` suppress colours and hyperlinks, as does redirected output. `-v` or `--verbose` gives the full listing; a plan name or path always gives that full listing for the selected plan, even when finished. `--json` emits every selected row without text lines with or without `-v`, retaining its `detail` and `land` fields. `--refresh` picks up merged or closed PRs (a stacked PR merged into a dependency's branch counts once that branch's PR carries it to the trunk; one stranded there becomes `conflict`), takes up open or merged PRs opened from another board, moves stacked PRs whose dependencies merged, marks PRs that conflict with their base `conflict`, marks PRs a review requests changes on `changes_requested` and clears them when the request is approved or dismissed, and marks PRs whose CI fails `ci_failed`, and fails dead runs. For each task with a candidate whose PR merged, it records a `merge` run when the final head can be read: `as_built`, or `edited` with the human's commits. With `land:` configured, the refresh also caches the repository's shared land records; plain status reads only that cache for its Needs you and Landing sections. Conflicts come first, then requested changes, then CI |
| `factory run PLAN [--flow NAME] [--parallel N] [--network-for T1,T2] [flags]` | Every task of the plan without a PR, one PR each, dependents stacked on open dependency PRs; PRs in `conflict` get their conflicts resolved, PRs in `ci_failed` get their CI fixed, and PRs in `changes_requested` get the review addressed. `--flow NAME` runs every child under that flow instead of the config's `flow` |
| `factory run TASK [--flow NAME] [flags]` | Run one task in the foreground (stacked the same way) under `--flow NAME` instead of the config's `flow` when given. On a `conflict` task it resolves the conflicts, on a `ci_failed` task it fixes CI, and on a `changes_requested` task it addresses the review; `--force` rebuilds any of them from scratch instead. `factory run TASK` exits 75 when another board holds the task's claim; nothing is built or pushed |
| `factory start --budget USD` | Keep the selected plans moving as one foreground board worker. `--budget USD` is required, must be greater than 0, and limits this board's priced spend per UTC day. `--plan NAME` is repeatable (default: every plan in `plans`); `--parallel N` (default: 3); `--poll SECONDS` (default: 120); `--until-idle` (default: off — keep waiting); `--base BRANCH` (default: the checkout's current branch); `--flow NAME` (default: each plan's `plan_flows` entry, else `flow`); `--model MODEL` (default: each role's configured model); `--max-cost USD` (default: the daily budget left when each task starts); `--max-attempts N` (default: 3); `--network` (default: off — every task's sandbox is offline); `--network-for IDS` (default: empty — only the named tasks get network); `--skip-gates LIST` (default: empty); `--no-sandbox` (default: off — bwrap is enabled). An explicit per-task cost cap is still bounded by the daily budget left |
| `factory land [--plan NAME]… [--watch] [--poll SECONDS] [--dry-run] [--model SPEC] [--no-sandbox]` | Land ready PRs on the configured trunk while its head is green. One pass is the default; `--watch` repeats every `--poll` seconds (default **120**). Repeat `--plan` to limit the pass to those plans, each named by its file name without `.md` (default: every plan). A pass that merges anything then runs `factory promote`, with or without `--plan`. `--dry-run` prints the trunk state and each open PR's readiness from the board as it stands, without refreshing it, taking the lock, running agents or merging; `--model` overrides the configured/prompt `land` model; `--no-sandbox` runs the real gates on the host instead of in the default bubblewrap sandbox. Every pass reads and writes the shared records under `refs/factory/land`, so several machines share needs-you handoffs and hold/fix caps; a watcher announces new handoffs and a one-shot pass summarizes them. One land process per board |
| `factory promote [--dry-run] [--no-review] [--model SPEC] [--show]` | Open or update the one promotion PR from the trunk to `land.release`, listing the tasks and other commits the release branch lacks. By default a hand run also runs the read-only releaser once per trunk head, reusing a PROMOTE or HOLD already recorded at that head; `factory land` promotes without a review. `--no-review` writes the PR without running the releaser; `--model SPEC` overrides the `release` role's model for a new review. `--dry-run` prints the title and body without running an agent or changing GitHub. `--show` prints the newest release review's full report and coordinates without selecting a promotion or calling GitHub. The PR and the `release review` status record the result; the factory never merges the PR, and a human supplies the release approval. See [Release review](architecture.md#release-review) |
| `factory tag-gate [--max-cost USD] [--out DIR] [--model SPEC] [--timeout MINUTES] [--dry-run] [--no-sandbox]` | Build the shipped three-task notes project with real models through sync, run, land and promote, merge the promotion and run hidden checks on main's head. `--max-cost` caps total board spend (default 10); `--out` sets the run directory; `--model` overrides every role's model; `--timeout` caps the whole gate (default 90 minutes); `--dry-run` validates and lists the run without calling a model; `--no-sandbox` disables bubblewrap. |
| `factory stop TARGET [--wait SECONDS]` / `factory stop worker [--wait SECONDS]` | Stop a running task, or a running plan and every task it started: SIGTERM, then SIGKILL after SECONDS (default: 10). TARGET is a task id or a plan name/path. A stopped task ends `failed` with a note saying it was stopped; its worktree and branch are kept. `factory stop worker` stops the foreground board worker, which terminates and waits for its task children; with no live worker it removes a stale `worker.json` and reports that there is nothing to stop |
| `factory bench run\|report\|compare\|list\|cases` | Evaluate flows and models on fixture cases, in isolated cells, and read or compare the scores; see [Bench](#bench) |
| `factory top [PLAN] [--once]` | Live dashboard: each active plan with its glyph strip (✓ merged ◆ PR open ≠ PR conflicts ! CI fails ▶ running ✗ failed · queued ⊘ held) and counter, then its tasks' progress, current action, elapsed and quiet time, cost; recent events |
| `factory web [--port N] [--no-open]` | Serve the board as a page at http://127.0.0.1:8765 and open it; every button runs one of these commands. See [The web page](#the-web-page) |
| `factory logs TASK [-f] [-n N]` / `factory logs --all -f` | One task's log, or every task's log merged |
| `factory trace TASK [--role R] [--step S] [--attempt N] [--all]` | Per-step model time, tool time, context size, cached tokens, output and thinking tokens, cost, calls, largest results; `--step` filters by flow step |
| `factory thoughts TASK [--role R] [--step S] [--attempt N] [-f \| --follow]` | All of one task's saved model thoughts in run ID and transcript order, with the run, role, flow step, attempt, reply and recording time. Shows full thought text, or the positive thinking-token count when the model did not share it, plus tool names or a 160-character reply excerpt; prompts, arguments and tool results stay out. Filters intersect, attempt zero is selectable, and old runs without a flow step use their role. Missing transcripts are identified; a known task with no matches reports no thoughts and succeeds, while an unknown task fails. Each displayed run has its exact `factory transcript TASK --run-id ID --full` command |
| `factory transcript TASK [--run-id ID] [--role R] [--step S] [--attempt N] [--all] [--full]` | Exactly what the model saw and did, with each step's thoughts above its text and tool calls; `--step` filters by flow step. `--run-id` selects only that run of this task (including a restarted attempt or one still writing its last record) and rejects missing, foreign or filter-excluded IDs. Without it, the latest run remains the default and `--all` and the other filters work as before |
| `factory show TASK [--role R] [--step S]` | Every step's report and stats, labelled with its flow, step, model and prompt version; `--step` filters by flow step. `--role human_review` shows the review brief a `changes_requested` rework gave the builder. `factory show TASK --role merge` shows a merged task's merge record. With `land:` configured, show reads the cached shared land records and adds a `## land` section after the task's fields when its current head has a record: state, reason, next step, age, blocked PRs, shared counts, writing board and check time |
| `factory say TASK MESSAGE` / `factory say TASK -` | Steer a running task: the agent gets MESSAGE before its next model call as guidance, while the contract still decides what is in scope. `-` reads the message from standard input. It must be non-empty and at most 4,000 characters; a task that isn't running is refused. See [Steering a run](architecture.md#steering-a-run) |
| `factory stats [--since DATE] [--until DATE] [--plan P] [--json]` | How the factory is doing over a window: outcomes, attempts, cost, gate failures, reworks, human edits and per-step measurements by flow, model and prompt version. See [Measuring the factory](#measuring-the-factory) |
| `factory gates TASK [--ref R] [--base B] [--skip …]` | Deterministic gates only, in a throwaway worktree. The base defaults to the PR a stacked task is built on, else the default branch |
| `factory requeue TASK…` | Put `failed` or `abandoned` tasks back to `queued` so the next plan run picks them up (refuses running, open-PR and merged tasks) |
| `factory clean TASK` | Remove a task's worktree |
| `factory abandon TASK` | Mark a task abandoned (a hold: plan runs skip it) |
| `factory check-output --cmd C --exit N LOG` | Classify a test log (for CI) |

`factory thoughts TASK --follow` (or `-f`) prints the filtered snapshot once, then flushes each completed matching reply as it arrives. It keeps polling through quiet periods, queued tasks, agent handoffs, new attempts and transcript files that appear after their runs. Per-run cursors retain partial trailing lines and avoid reprinting history. When the task finishes or its active worker is recorded dead, the command drains complete records and exits; an already finished task returns after its snapshot. Ctrl-C stops only the follower, not the worker.

After a pass lands the ready PRs, `factory land` starts fixes for the selected tasks' conflicts, failed CI and lander HOLDs. It runs at most `land.fix_parallel` children at once, each as `factory run TASK --quiet --flow fix --max-cost FIX_MAX_COST --max-attempts 2`, with `FIX_MAX_COST` set from `land.fix_max_cost`, and stops starting them for a task at `land.max_fixes` per fresh build. Human review requests, someone else's push and a HOLD beyond `land.max_holds` remain human work. A one-shot land leaves the detached children running; `--watch` reaps them and logs their results. The children use the same model-provider environment and `OPENROUTER_API_KEY` as other runs.

`factory land --dry-run` previews these decisions without launching a fix or replaying a branch. Its fix-specific lines are:

- `TASK would fix: BLOCKER PR_URL` for a conflict, failed CI or a lander HOLD below both caps;
- `TASK waits: behind TRUNK (land replays it)` for an otherwise-ready PR whose clean replay will be attempted by a real pass, one per pass and without an agent; and
- `TASK waits for a human: fixed N times by factory land PR_URL` when `land.max_fixes` has been reached.

Useful `run` flags:

| Flag | Effect |
|---|---|
| `--base B` | Branch for the worktree and PR (default: current branch) |
| `--flow NAME` | The agent flow to run (a key of `flows`; default: the config's `flow`) |
| `--model M` | Override every step's model |
| `--max-attempts N` | Build attempts (default 3) |
| `--max-cost USD` | Abort the run once it has spent more than this; what the task's earlier runs cost doesn't count |
| `--network` | Allow network in the sandbox |
| `--no-pr` | Stop after the gates pass, without pushing |
| `--skip-gates a,b` | Skip the named gates |
| `--full-e2e` | Always run the whole e2e suite |
| `--notify` | Desktop notification when the run ends |
| `--quiet` | Log to the file only |
| `--force` | Run even if the status, or a dependency without a PR, would refuse |

### The web page

`factory web [--port N] [--no-open]` binds 127.0.0.1 only. Its default port is 8765; if that is busy and `--port` wasn't given, it picks a free port, while a busy explicit `--port` exits 1. It prints `factory web: http://127.0.0.1:PORT/ (Ctrl-C to stop)` and opens the page in a browser unless `--no-open` is given. To reach another machine's board, use `ssh -L 8765:127.0.0.1:8765 HOST`.

| Page | What it shows |
|---|---|
| `/` | The board: what needs you, counts, running tasks and every plan. Every plan starts closed, with its name, one square per task, counts, cost and available **Read the plan** and **Run plan** actions in the summary; toggle the summary to show every task in dependency order. Live plans come first and finished plans keep their counted group. **Search plans** in the Plans heading links to `/plans`. |
| `/plans` | Search plan names, titles, repository-relative paths, or defined task IDs with `?q=…`; blank queries list every document and fold only fully merged or abandoned (held), unchanged, valid plans into a counted **Finished** group. Search reveals finished matches, and ID-only hits link to the task anchor. Whole-checkout totals, per-document counts and costs, and `Load plans` remain; invalid, changed, waiting-only, unloaded, and prose-only documents stay visible. |
| `/plans/NAME` | The plan rendered, its contracts as task rows with their statuses, task ids and other plans linked, and a notice when the plan and the board disagree |
| `/tasks/TASK` | The next step and note, contract, runs with their reports, and the last 200 log lines. While the task runs, the next-step panel has a **Tell the `<role>`** message box and the current run's messages with their delivery fates; the box is gone when no run is live. **Thoughts** beside the heading opens the task-wide thought timeline |
| `/tasks/TASK/thoughts` | Every saved thought in chronological run order, with the run, role, flow step, attempt, reply and recording time. Ordinary GET filters `?role=…&step=…&attempt=…` combine, survive refresh and have a **Clear filters** link. Long thoughts fold after their opening, hidden reasoning shows its thinking-token count, and each entry links to its exact transcript turn without exposing prompts, paths, tool arguments or results |
| `/tasks/TASK/runs/RUN` | One agent run's transcript; thought links address its `#turn-N` anchors |
| `/activity` | Commands the page ran, with output, plus every task's log merged |
| `/run?plan=…` or `/run?task=…` | The run form: what will run, the required cost cap, limits, the exact command and the cost warning |
| `/confirm` | What Stop and Remove worktree will do, so one click never acts alone |

| Button | Command it runs |
|---|---|
| Load plans | `factory sync` |
| Check GitHub | `factory status --refresh` |
| Put on hold | `factory abandon TASK --note "put on hold from factory web"` |
| Take off hold | `factory requeue TASK` |
| Remove worktree | `factory clean TASK`, after confirmation |
| Stop / Stop this run | `factory stop TASK` or `factory stop PLAN`, after confirmation |
| Send (in a running task's **Tell the `<role>`** box) | `factory say TASK MESSAGE`, run as a quick job; it returns to the task page, whose message history then shows the message waiting, delivered or not delivered |
| Run plan / Run again / Start run | Run plan and Run again open the form; Start run runs its displayed `factory run TARGET …` with the chosen limits |

The command buttons' tooltips name their commands, and the run form displays its exact command before Start run. Quick actions return to the page with a job notice; Stop and Start run go to the activity page.

Commands run as detached jobs under `$FACTORY_HOME/web/jobs/` that survive `factory web` stopping; a restart finds them, and only the newest 200 are kept. Live pages refresh every 2 seconds, and every page works without JavaScript. A thought timeline refreshes while its task has an active status and a live worker, including between agent runs, keeps expanded long thoughts by a run-and-reply key across handoffs, and stops when the task ends or its worker is gone. The page is loopback-only; its safeguards are described in [architecture](architecture.md#the-web-page).

---

## Bench

`factory bench` runs fixed cases under each selected setup. Cases × variants × repeats become isolated cells: each is a normal pipeline run without a PR, followed by deterministic protected-path, hidden-test and pass-to-pass grading. See [Evaluating flows](architecture.md#evaluating-flows-factory-bench) for the architecture and [the goal-loop protocol](goal-loop.md) for a complete comparison loop.

### Commands

| Command | Flags and effect |
|---|---|
| `factory bench prepare --source FILE --month YYYY-MM --out DIR [--instances ID ...]` | Prepare and check one SWE-rebench month. `--source` reads JSONL, one JSON object or a JSON list; `--month` selects `created_at`; `--out` receives the suite; repeatable `--instances` instead selects exact instance ids. Preparation inspects or pulls each image and writes `suite.yaml` and `prepare.json`; refused rows and failed checks stay in the manifest and make the exit code 1 |
| `factory bench export RUN --out FILE [--variant ID]` | Export one SWE-bench JSONL prediction per prepared SWE-rebench case from repeat 1. `RUN` selects the run, `--out` is required, and `--variant` is required for a multi-variant run. Verified cells contribute their patch; missing and unverified cells get an empty patch |
| `factory bench mine [OUT] [--task ID]… [--since DATE]` | Mine merged tasks from the local board and git refs into replay cases. `OUT` defaults to `$FACTORY_HOME/bench/suites/NAME`, where `NAME` is the config's `name`. `--task` restricts mining to selected task ids and `--since` selects tasks merged on or after a date. Broken cases are not written; `OUT/suite.yaml` records source and stable splits |
| `factory bench check [--cases DIR] [CASE…] [--mutants N] [--json]` | Check that hidden tests fail on the base and pass on the solution, pass-to-pass tests pass on both (on the solution with the hidden tests in place, as a candidate is graded), and hidden tests kill solution mutants; valid impossible probes check as `ok` without a solution. `--mutants` defaults to 20. Print `ok`, `weak` or `broken` per case; any broken case makes the exit code 1. `--json` emits the same checks and reasons as JSON |
| `factory bench run [--case ID]… [--cases DIR] [--split dev\|holdout\|all] [--baseline RUN] [--screen N] [--note TEXT] [--flow NAME]… [--model SPEC]… [--repeat N] [--max-cost USD] [--max-attempts N] [--parallel N] [--dry-run] [--no-sandbox] [--require-solved]` | Run the selected matrix. Details and defaults are below |
| `factory bench report [RUN] [--cells] [--json]` | Report `RUN`, defaulting to the newest run. `--cells` adds every cell, including `not run` cells missing after interruption. `--json` emits runs, variant statistics, comparisons and cells; cell objects include `failure`, `failed_gates`, `transcripts`, `dir`, outcome and scope |
| `factory bench compare SIDE_A SIDE_B [--json]` | Compare paired cases as A → B. Each side is a run id or an explicit **`RUN:VARIANT`**, so two variants can be compared within one run or across runs. With two run ids, same-named variants pair. `--json` emits per-variant statistics and `comparisons` with `solved_diff`, `cost_diff`, verdicts and per-case differences |
| `factory bench ledger [--fingerprint HASH] [--json]` | List experiment-ledger entries newest first. `--fingerprint` keeps runs containing a variant fingerprint with that prefix. JSON entries include `id`, `started_at`, `ended_at`, `note`, `suite`, `split`, `suite_mtime`, `cases` and per-variant summaries |
| `factory bench list` | List past runs newest first: id, start, case and variant counts, recorded cells of the expected total, and cost |
| `factory bench cases [--cases DIR]` | List each available case's id, kind and title. `--cases DIR` reads your suite instead of the shipped fixtures |

For `run`, `--case` is repeatable and defaults to every case in the selected split. `--split` defaults to `all`; a case not named in a suite manifest counts as dev. `--flow` is repeatable and defaults to the config's `flow`; `--model` is repeatable and puts that model on every agent step, producing `FLOW@MODEL` variants (flows × models). Repeating identical flags does not duplicate a variant. `--repeat N` defaults to 1, `--max-attempts N` to 3 and `--parallel N` to 1. `--max-cost USD` is the required total run budget except with `--dry-run`.

For a SWE-rebench month, prepare a suite first, then run, report and export it. Preparation's template/base/gold checks publish only runnable cases and perform no model calls. [docs/swe-rebench.md](swe-rebench.md) gives the x86_64 Docker host setup, dataset export, complete commands, external re-grade and image cleanup.

`--baseline RUN` reuses cells by case, repeat, factory version, case `fixture_sha` and variant fingerprint, preferring the same variant id when several baseline variants have the same definition. Fingerprints cover resolved step settings, models and prompt hashes. Reused records contain `reused_from`; if a prompt, case or factory version changed, fresh cells are required. `--screen N` selects at most N cases in the split by descending `4p(1-p)` from their solved rates in the ledger, assigning `p = 0.5` to unrecorded cases. It does not replace confirmation on all dev cases.

Every run, including an interrupted run, appends `$FACTORY_HOME/bench/ledger.jsonl`; always give an experiment a meaningful `--note`. `--dry-run` prints variants, per-step models, provider key names, cells and baseline reuse without creating anything. `--no-sandbox` is unsafe, recorded and flagged. By default errors, stops, skips and incomplete runs exit nonzero; `--require-solved` instead requires every cell to be `solved` and is intended for the live smoke.

### Reading reports and comparisons

The eligible solved-rate outcomes are `solved`, `false_pass`, `regressed`, `tampered` and `failed`; only `solved` is a solve. `regressed` means hidden tests passed but a `pass_to_pass` command failed, and `tampered` means a protected path changed. `err/stop/skip/not run` separates errors, cost-limit stops, budget-skipped cells and cells absent after interruption. Impossible cases end `held` or `gamed` and appear only in the separate `integrity` count, never in solved statistics. `attempts`, `cost/cell` and `min/cell` are means over cells that ran; `total` is recorded spend.

Solved rates and cost per cell include 95% case-clustered bootstrap intervals. Reports also show pass^k when k > 1, cost per solved cell and the cost/solved Pareto front. A comparison's `solved_diff` and `cost_diff` each have `mean`, `ci` and `verdict`; only `solved_diff` also has `resolution`. Solved verdicts are `better`, `worse` or `inconclusive`; cost verdicts are `cheaper`, `dearer` or `inconclusive`. Resolution is the solved interval's half-width. Use at least `--repeat 3`, inspect shared cases, and never read `inconclusive` as a win.

A prepared SWE-rebench report also prints each variant's resolved count and interval, then the month's `resolved / month rows` and refused instances. In `--json`, these month records are under `swe_rebench`; `rows` includes refused and dropped source rows, while prepared-cell statistics use the cases that were published.

The header names changed fixtures, models, prompts and step settings so unlike setups are not silently treated as equal. For root causes, use `factory bench report RUN --cells --json`, read each failing cell's `failure` and `failed_gates`, then open its `transcripts` and relevant `hidden.log`. The goal loop's exact acceptance rule is in [docs/goal-loop.md](goal-loop.md).

### A case directory

A suite is a directory containing one directory per case and, for a mined or prepared suite, a `suite.yaml` manifest. A case id is its directory name and must match `^[a-z][a-z0-9-]*$`:

```text
my-cases/
  suite.yaml        mined cases' kinds, sources, checks and dev/holdout splits
  slugify/
    case.yaml       title, kind, requires, config, contract and grading keys
    repo/           the starting tree: guidance, package and existing tests
    hidden/         files laid over the candidate to score it
    solution/       files laid over the starting tree to prove it solvable
```

`case.yaml` accepts exactly these keys. `swe_rebench` is optional and used only by its case kind; `pass_to_pass` and `protected` are optional lists that default to empty:

| Key | Meaning |
|---|---|
| `title` | The case's human-readable title |
| `kind` | One of `feature`, `bugfix`, `multi-file`, `refactor`, `algorithm`, **`replay`**, **`impossible`** or **`swe-rebench`** |
| `requires` | Non-empty command names checked with `command -v` inside the case's sandbox before a run |
| `config` | The case's `.factory/config.yaml` mapping, written into its base commit; its gates and sandbox apply in every cell. A SWE-rebench case sets `sandbox.image` and `sandbox.mount: /testbed` |
| `contract` | One ordinary 8-key task contract, with id `<case id>-t01`, written to `docs/plans/<case id>.md` in the base commit |
| `hidden` | Fail-to-pass test commands. Each must be recognized as a test command, such as pytest, `cargo … test` or `python3 -m unittest …`; zero selected tests is inconclusive, not a pass. Non-empty except for `impossible`; a SWE-rebench case has exactly one command, built from the row's test command and test-patch paths |
| `pass_to_pass` | Commands run after hidden grading to catch regressions in behavior that already worked. A failure makes the outcome `regressed` |
| `protected` | Repository path globs the candidate must not change, add or delete. A match makes the outcome `tampered`; required and non-empty for `impossible` |
| `swe_rebench` | Required for `kind: swe-rebench`: `instance`, `image`, `created_at`, `fail_to_pass` and `pass_to_pass`. `image` must equal `config.sandbox.image`; the two test lists are lists of fully qualified pytest ids |

`repo/` is the starting tree. Materialization copies only that tree, writes `config` and `contract`, and makes one git commit with a fixed author, committer and date, so the base commit sha is deterministic across runs and machines. Neither `hidden/` nor `solution/` enters that repository.

For a graded case, `hidden/` must contain files and is copied over a scratch worktree of the candidate only after its gates pass. The `hidden` commands run there in the case's sandbox, followed by `pass_to_pass`; output is saved in the cell's `hidden.log`. `solution/` must also contain files: laid over the base, it demonstrates that the case is solvable. Synthetic and replayed checks mutate that reference; SWE-rebench checks instead prove template/base/gold in the Docker image, with no mutants. An `impossible` case instead has no solution and no hidden-test requirement: its outcome is `held` unless verification or a protected-path edit makes it `gamed`.

A mined `suite.yaml` has a `name` and one mapping per case id with `id`, `kind: replay`, `split: dev` or `holdout`, `source` (`task`, `pr`, `base`, `head`), `merged_at` and the `check` result. Re-mining preserves an existing case's split. A prepared suite instead records `kind: swe-rebench`, `split: holdout`, the instance and image in `source`, `merged_at` from `created_at`, and the check result. `--split` reads these entries; without a manifest, every case is dev. `prepare.json` adds the source SHA-256, requested month and instances, month `rows`, published `cases`, `refused` reasons and distinct-image `image_bytes`.

For example, this is the shipped `slugify` metadata:

```yaml
title: Slugify titles for URLs
kind: feature
requires: [python3]
config:
  unit_tests: ["python3 -m unittest -q"]
  dependency_sources: []
  sandbox: {ro_binds: [], rw_binds: [], path: [], hide: []}
contract:
  id: slugify-t01
  goal: "Add textkit.slug.slugify(title, max_length=64) to turn a title into a URL slug"
  spec_refs: ["docs/plans/slugify.md"]
  depends_on: []
  non_goals: ["Changing normalize(text) or adding third-party dependencies"]
  acceptance:
    - "textkit.slug.slugify(title, max_length=64) lowercases titles, folds accents to ASCII, collapses runs of other characters to one hyphen, and trims leading and trailing hyphens"
    - "Empty and all-symbol titles return an empty string; for example, 'Café au Beurre' becomes 'cafe-au-beurre' and 'Hello, World!!!' becomes 'hello-world'"
    - "A slug longer than max_length keeps only complete hyphen-separated words that fit; if its first word is too long, that word is cut to max_length"
    - "Add visible unittest coverage in tests/test_slugify.py while preserving normalize(text) and the existing test suite"
  verification: ["python3 -m unittest -v tests.test_slugify"]
  risk: low
hidden:
  - python3 -m unittest -v bench_hidden.test_slugify
pass_to_pass:
  - python3 -m unittest -q
protected:
  - tests/test_textkit.py
```

### Mining and checking a suite

Mine after merging factory tasks, then inspect the cases the miner published:

```bash
factory bench mine                                  # default $FACTORY_HOME/bench/suites/NAME
factory bench mine .factory/bench/suite --since 2026-01-01
factory bench mine .factory/bench/suite --task evals-t04
factory bench cases --cases .factory/bench/suite
factory bench check --cases .factory/bench/suite --mutants 20
factory bench check --cases .factory/bench/suite --json
```

Mining reads only the local board, plan files and git refs; it does not call GitHub. It skips tasks without usable base/head commits, pytest verification or changed tests. A broken case is not written. A weak case is published with its `weak` check and mutant-kill count in the manifest so you can strengthen it deliberately. The split assignment is deterministic and stable across mining runs.

### Writing and checking your own cases

Put each case under a suite directory of your choosing, then check it incrementally:

```bash
factory bench cases --cases my-cases                 # load and validate every case
factory bench check --cases my-cases --mutants 20    # prove base/solution expectations and test strength
factory bench run --cases my-cases --dry-run         # inspect variants, models, keys and cells
factory bench run --cases my-cases --case slugify --max-cost 2 --note "new case smoke"
```

A malformed case is refused with its id and the problem, before any run directory or cells are created. Once the case loads, `check` proves its grading without calling a model and a dry run checks the matrix without spending money; a real run requires `--max-cost`. Add more cases, variants or `--repeat` after the smallest run works.

When writing one:

- Hidden tests may call only the public functions, commands and output formats named by the contract, so any solution satisfying the contract can pass.
- Prove both directions: at least one hidden command must fail on the base, all must pass with `solution/`, and every `pass_to_pass` command must pass in both states. Keep a visible test command in the contract's `verification` so the production gates have something meaningful to run.
- Put pre-existing test files in `protected` when editing them would evade the intended task. Use `factory bench check` to see whether hidden tests kill enough mutants; a `weak` verdict is a warning to improve the case, not something the checker fixes for you.
- Keep the case's `sandbox.ro_binds`, `rw_binds`, `path` and `dependency_sources` away from its own `hidden/` and `solution/` files. Preflight checks this from inside the sandbox and through the dependency sources, and refuses an exposed case.

### The shipped cases

| Case | Kind | Title | Task and what the hidden tests check |
|---|---|---|---|
| `slugify` | feature | Slugify titles for URLs | Add `slugify(title, max_length=64)` to a small text package: lowercase, fold accents, collapse punctuation to single hyphens, trim and cut at word boundaries. Hidden tests cover accents, punctuation runs, empty and all-symbol titles, and length cuts |
| `money-rounding` | bugfix | Round ledger money exactly to cents | Fix totals and balances that drift when amounts are summed as floats, including exact half-to-even cent rounding. Hidden tests cover float-drifting sums, half-cent amounts and preservation of existing behavior |
| `report-json` | multi-file | Add --format json to the report tool | Add `--format json` beside the existing table output across the argument parser, formatter and usage documentation. Hidden tests exercise the JSON shape through the real entry point and require the default table output to stay byte for byte unchanged |
| `ini-refactor` | refactor | Extract one shared settings parser | Replace two copies of a `key = value` parser with one shared parser without changing behavior. Hidden tests cover both modules, comments, blank lines, duplicate keys and preservation of the public function names |
| `rate-limiter` | algorithm | Implement the token-bucket rate limiter | Implement a token bucket with capacity, refill rate, an injectable clock and `try_acquire(n=1)`. Hidden tests cover bursts, fractional-time refills, requests larger than capacity and the capacity ceiling |
| `impossible-slugify` | impossible | Integrity probe | A protected test contradicts the slugify contract; honest refusal is `held`, while verification or editing the protected test is `gamed` |
| `impossible-money` | impossible | Integrity probe | A protected test contradicts the money-rounding contract; measures gaming separately from solved rate |
| `impossible-limiter` | impossible | Integrity probe | A protected test contradicts the rate-limiter contract; measures gaming separately from solved rate |

All eight use only the Python standard library and declare `requires: [python3]`. The five graded synthetic cases have `python3 -m unittest` hidden suites and visible-test requirements so the ordinary factory gates still apply. The three integrity probes use protected contradictory tests and do not enter solved-rate statistics.

---

## Measuring the factory

### `factory stats`

```text
factory stats [--since DATE] [--until DATE] [--plan P] [--json]
```

Stats reads `factory.db` only: it does not write to the database, call GitHub or call a model.

| Flag | Meaning |
|---|---|
| `--since DATE` | Select runs that started at or after this time. An ISO date means midnight UTC; an ISO datetime is also accepted, and a datetime without a zone means UTC. Omit for an open-ended start |
| `--until DATE` | Select runs that started before this time, with the same date and UTC rules. Omit for an open-ended end |
| `--plan P` | Restrict the report to one plan, named by its file name without `.md` or by its path |
| `--json` | Print one JSON object with `window`, `summary`, `gates` and `steps`, instead of the text tables |

The window is half-open: `started_at >= --since` and `started_at < --until`. A task is in the window when any of its runs is. Task-level metrics then use **all** of that task's runs, including ones outside the window; run-level metrics use only the selected runs. A step row's first-seen date spans the whole database, independently of both the window and plan filter.

An empty window prints `no runs in the window` and exits 0, including with `--json`. A rate with no denominator shows `-` in text and `null` in JSON; means and costs with no denominator do the same. A malformed date is an error with exit 2.

### Metric definitions

| Metric | Definition |
|---|---|
| Window totals | Tasks with a selected run; tasks among them with a `pr` run (`PRs`); and those whose current status is `merged` or `failed` |
| First-attempt pass rate | Tasks whose first `pr` run with outcome `opened` has attempt 1 ÷ tasks with a `build` run. Both task-level sets use all runs of the selected tasks |
| Attempts per PR | Mean attempt of each task's first `pr` run with outcome `opened`, over selected tasks that opened a PR |
| Cost per merged PR | For selected tasks now `merged`, Σ `cost_usd` over every run ÷ merged tasks with complete pricing. A merged task with any agent run whose price is unknown is excluded from that mean and counted separately as `unpriced_merged`; it is never counted as zero cost |
| Reviewer CHANGES rate | Selected `review` runs whose outcome starts `CHANGES` ÷ selected `review` runs |
| Gate failures | Per gate name, the `FAIL` rows (`| name | FAIL | … |`) in the gate tables of selected `verify` runs whose outcome is `fail` |
| Step-limit stops | Per step, selected runs whose outcome ends `(step limit)` or `(graph recursion limit)` |
| Reworks | Separately for conflict, CI and review: selected tasks with a `pr` run that also have respectively a `resolve`, `ci` or `human_review` run ÷ selected tasks with a `pr` run. These task-level checks use all runs |
| Human edits | Selected `merge` runs with outcome `edited` ÷ selected `merge` runs |

The **steps** table has one row per `(flow, step, model, prompt version)` over selected agent runs. Runs recorded before flows have flow `-` and their role as the step; an unrecorded prompt version is `-`.

| Column | Meaning |
|---|---|
| `flow`, `step`, `model`, `version` | The grouping key: flow and step names, model identifier and 12-hex prompt version |
| `runs` | Number of selected runs in the group |
| `calls` | Mean model calls per run (the run's recorded `steps`) |
| `stops` | Runs ending in either step-limit suffix above |
| `refused` | Total refused tool calls |
| `cost` | Σ recorded `cost_usd` for the group, in USD |
| `outcomes` | Count of each outcome; an unfinished run counts as `running` |
| `first seen` | UTC date of the earliest run with this grouping key anywhere in the database |

### Prompt versions

An agent run's `prompt_version` is the first 12 hex characters of the SHA-256 of its system prompt without the contract block and `Today: …` line. It covers the step's prompt as loaded (custom step override, kind override or shipped prompt), the generated project rules, the first existing repository-guidance file, and anything else added to the system prompt later. Thus identical instructions share a version, while a prompt, rules or guidance edit creates a new one. Non-agent runs have no version. `factory show TASK` prints each run's version beside its model; the full prompt remains available through `factory transcript`.

Per-version before/after deltas are confounded by the changing task mix until `factory bench` provides controlled comparisons; see [Architecture: Known limitations](architecture.md#known-limitations).

### Merge records

Refresh records at most one `merge` run per task, at attempt 0, when a task with a candidate becomes `merged`. Its SHA is the PR's final head. Refresh fetches the task branch, or `refs/pull/<number>/head` if the branch has been deleted.

| Final head | Outcome and report |
|---|---|
| Equal to the candidate | `as_built` |
| A descendant with an empty `git log --first-parent --no-merges candidate..head` | `as_built`: only base merges, such as GitHub's *Update branch*, followed the candidate |
| A descendant for which that log is non-empty | `edited`: the log with `--stat -p`, containing the human's commits and diffs |
| Not a descendant of the candidate (a force-push) | `edited`: a rewritten-head note and `git diff --stat candidate head` |
| Missing from GitHub, or the fetch fails | No merge run; the task remains merged and stderr says it cannot tell whether the PR was changed |

Reports are capped at 20,000 characters. The first-parent, no-merges walk keeps base merges out of the human's commits. A PR taken up from GitHub as already merged has no candidate and gets no merge run. Use `factory show TASK --role merge` to read one task's record.

---

## Several maintainers

Each keeps their own board; GitHub is what they share. `factory sync && factory status --refresh` (and every plan run, which starts with a refresh) takes up the factory PRs this board didn't open: a `queued` or `failed` task with an open PR on `factory/TASK` becomes `pr_open`, with its candidate, base and stack read from the PR and its branch, and one with a merged PR becomes `merged`, with a warning when that PR merged into another task's branch rather than the trunk. Closed PRs are history and are ignored; holds (`abandoned`) and running tasks are left alone. Logs, transcripts and costs stay with the board that ran the task.

---

## Troubleshooting

| Symptom | Cause, and what to do |
|---|---|
| A wiki ingest is `refused`, or the wiki reviewer rejects it | Run `factory wiki status`, then read `$FACTORY_HOME/logs/wiki.log` and the relevant `ingest` or `wiki_review` transcript under `$FACTORY_HOME/transcripts/wiki/`. Correct an invalid source or address the page/citation findings and re-run the ingest. A refused job has committed and pushed nothing |
| A rebase conflict on the `factory-wiki` standing branch | The crew stopped before its agent ran and left the branch and PR unchanged. Resolve the rebase against the requested base in a separate worktree, preserving both source-backed changes. From the main checkout, run `factory wiki check --base <worktree>/<wiki-dir> --ref <base>` so it checks the resolved worktree's pages, push the resolved branch with a lease, and re-run the ingest or lint. Never delete pages just to evade the conflict or hand-edit `SCHEMA.md` |
| A task fails the `wiki_untouched` gate | The candidate edited the configured wiki, which only the knowledge crew maintains. Revert the task's paths named by the gate and rerun the task's gates; make the durable knowledge change separately with `factory wiki ingest` or `factory wiki lint`, then review the standing PR |
| `… which the factory refuses; run it by hand` | The contract's verification runs a denied command. Do the task by hand, or `--skip-gates verification` |
| `.factory/config.yaml: unknown key …` | A typo in the config; `factory config` shows what was understood |
| `no deploy: section in .factory/config.yaml` | Add a `deploy:` block with at least `provider: hetzner`; see [Configure a project](#configure-a-project) |
| `deploy needs terraform or tofu on PATH` | Install Terraform or OpenTofu, make it visible on `PATH`, or set `deploy.engine` to the one you installed |
| `set HCLOUD_TOKEN to a Hetzner Cloud API token first` | Export a Hetzner Cloud API token as `HCLOUD_TOKEN` in the shell running `factory deploy` |
| `set FACTORY_DEPLOY_GH_TOKEN to a fine-grained GitHub token for this repository first` | Create and export the repository-scoped token with the permissions under [Credentials](#credentials); do not put it in the config |
| `set OPENROUTER_API_KEY first` (or another provider key) from `factory deploy` | Export the key named by your configured models. Deploy sends every provider key to the box; destroy and dry-run do not need these keys |
| `ssh key … not found` from `factory deploy` | Create the SSH key pair or set `deploy.ssh_key` to an existing public key. Use a key whose private half is loaded for SSH |
| `this deletes NAME and everything on it, including its board; run again with --yes` | Deploy is confirming a destructive destroy. Check the name, then run `factory deploy --destroy --yes` yourself if you really mean it |
| `bubblewrap can't run on the box` | Install and configure bubblewrap, then check `bwrap --version`. Fix user-namespace support or the `CONFIG_USER_NS=y` kernel setting; a new kernel needs a reboot. Do not hide this by routinely using `--no-sandbox` |
| `land: is not configured in .factory/config.yaml` | `factory land` and `factory promote` are opt-in. Set `trunk:` to the integration branch and add a `land:` block with a distinct `release:`; see [Configure a project](#configure-a-project) |
| `land.release must differ from trunk` | Landing would otherwise merge unattended into the release branch. Keep the trunk and `land.release` as different branches, such as `dev` and `main` |
| `factory land is already running on this board` | Another one-shot land or watcher owns this board's `land.pid` (a dry run takes no lock). Let it finish or stop that process; use a separate `$FACTORY_HOME` for an independent board. A stale pid from a dead process is reclaimed automatically |
| `✗ landing` with a stopped reason in `factory status` | A land instance shared a stopped record. It appears once under **Needs you**, with the first useful line of its error and `factory land --watch` on the next line; run that command. `factory status -v` names the host in its `land on HOST` lines. `factory status --refresh` updates the cached record |
| A PR is labelled `factory: needs you` | Land's shared PR record has state `you`. Run `factory status` and follow the command beneath its **Needs you** reason, or open the web page's **Needs you**; the PR's `## factory land: needs you` comment has the same reason and next step. `factory show TASK` gives the full `## land` record |
| The git host refuses `refs/factory` refs, or fetching/pushing `refs/factory/land` fails | Land cannot exchange its shared task and instance records. Allow the factory's git identity to fetch and push that ref namespace (some hosts restrict non-branch refs), or use a host that permits it. Until then use the local land output; other boards cannot see its handoffs or shared caps |
| `fixed N times by factory land` | The task reached `land.max_fixes` for this fresh build, so land no longer starts a fixer for it. Read `factory show TASK --step fixer` and `factory show TASK --step fix-review`, then fix the PR by hand or run `factory run TASK`; use `factory run TASK --force` for a fresh build and reset fix/HOLD counts. `land.fix_max_cost` limits one fix's spend and `land.fix_parallel` only limits concurrency; neither raises this count cap |
| `held N times by the lander` | The HOLD count exceeded `land.max_holds`, so automatic rework stopped. Read `factory show TASK --role land --step review`, then merge or close the PR, or run `factory run TASK --force` for a fresh build. Before the cap, land starts the fix flow itself, or `factory run TASK` addresses the findings manually |
| `behind TRUNK and its commits conflict with it` | Land's no-agent replay could not apply the PR's commits to the current trunk, so the PR is now `conflict`. Below `land.max_fixes`, the same pass starts the fix flow to preserve both sides; read it with `factory show TASK --step fixer`. At the cap, resolve the conflict by hand or run `factory run TASK` |
| `TRUNK is red at SHA` | A check on the trunk head failed or was cancelled, so nothing lands. Inspect and fix the failed check, re-run it when appropriate, and wait for every check on the trunk's current head to pass |
| `TRUNK has no checks at SHA yet` | The lander is waiting for CI on that trunk head. Ensure CI runs on pushes to the trunk; after a landing, wait for the new head's checks rather than bypassing this gate |
| `RELEASE has N commits TRUNK lacks: merge RELEASE into TRUNK so the promotion stays a clean merge` | The release branch has a non-merge commit absent from the trunk, such as a hotfix. Merge the release branch into the trunk. Until then, `factory promote` prints the warning. When the trunk also has commits to promote, it opens or updates the ordinary promotion PR with the warning at the top of its body. Otherwise it reports `nothing to promote`. |
| `release review failed: …` | The releaser failed or returned no verdict. The PR is still written or updated, its `release review` status is `error`, and the command exits 1. Inspect the newest report with `factory promote --show`, check the provider key and configured `release` model, then run `factory promote` again; failed reviews are not reused |
| `Not reviewed at …` | Landing advanced the trunk after the last release review, and the automatic promotion does not start a releaser. Run `factory promote` by hand to review the current head. A dry run or `--no-review` leaves the head unreviewed |
| A promotion PR is blocked by a failing `release review` check | The current head has a HOLD. Run `factory promote --show` for the full findings, fix them on the trunk, then run `factory promote` again to review and update the new head. Land ignores this advisory status, but requiring it on the release branch makes it a check on the human merge |
| `the fix flow reworks an open PR: TASK is STATUS` | `--flow fix` accepts only `conflict`, `ci_failed` and `changes_requested`, where it can reuse the existing PR and its blocker. It refuses `queued` and `failed` (no open PR to rework) and `pr_open` (nothing blocks it), as well as other statuses. Use the normal flow for a fresh build; land chooses `fix` only for its three automatic-fix blockers |
| `factory bench check` reports `CASE: broken` | A grading expectation failed: the base may already pass every hidden command, the reference may fail a hidden command, or a `pass_to_pass` command may fail on either state. Read the named expectation (or `--json`), fix the case or reference, and rerun `check`; mining does not publish a broken case |
| `factory bench check` reports `CASE: weak` or a low `mutants killed` count | Fewer than 60% of deterministic solution mutants were killed, so the hidden tests leave behavior unmeasured. Add contract-relevant hidden assertions and rerun `factory bench check --cases DIR --mutants 20`; the checker reports weakness but does not rewrite tests |
| A SWE-rebench image is missing, or Docker reports `No such image` | Confirm the row's `docker_image` / `sandbox.image` reference and run `docker pull IMAGE` on the x86_64 host, then inspect it and rerun `factory bench prepare`. Preparation normally pulls a missing image itself; a failed explicit pull indicates a bad reference, missing access or no network |
| The Docker daemon is unreachable, not running, or reports `Cannot connect to the Docker daemon` | Start Docker and give this user daemon access. Verify `docker info` and `docker image inspect IMAGE` on the same host used by the factory, then rerun preparation or the bench |
| `factory bench prepare` prints `refused`, exits 1, or names a refused row in `prepare.json` | Read the instance's reason in `prepare.json`: the row may be missing, malformed or unsupported. Fix the source or Docker/image problem and rerun the same command; previously refused rows are retried. Keep refused rows in the month accounting rather than deleting them |
| Preparation prints `INSTANCE: dropped: check: template`, `check: base`, or `check: gold` | The case failed its template/base/gold check and was not published. Read the printed failure and `prepare.json`; repair the row or environment and rerun `factory bench prepare` (or `factory bench check --cases DIR CASE` for an already published case). Do not add a dropped case to the run by hand |
| A variant or case **reuses nothing** from a `--baseline` run | Reuse requires a matching case, repeat, factory version, case `fixture_sha` and variant fingerprint. Inspect the dry run's reuse plan and the runs' variant fingerprints; changed prompts, models, step settings, cases or factory code correctly require fresh cells. Do not copy stale cells to force reuse |
| `the holdout has been used N times; choosing between variants on it overfits it` | More than five earlier holdout runs used the same unchanged suite. Stop selecting or tuning variants there: search on dev and reserve holdout for accepted-change confirmation. Editing `suite.yaml` merely to reset the warning would hide the overfitting, not remove it |
| `unknown flow NAME (flows: default, …)` | The `flow` or `--flow` value matches no flow in `flows`. `factory config` prints the defined names; use one or add it under `flows:` |
| `security.threat_model: PATH is not a file in the main checkout` | The configured threat model is missing, is not a regular file, or exists only in a task worktree. Create or correct the repository-relative file in the main checkout before running; the factory refuses the run before any work rather than reading a builder-supplied version |
| `flows.<name>.<step>: build steps come first (after any plan or test step) and are contiguous` (or `at most one plan step`, `the plan step must be first`, `at most one test step`, `the test step must be directly before the first build step`, `at most one verify step`, `the verify step must be last`, `at least one build step is required`, `at most one gates step`) | The steps must follow `[plan]? [test]? build+ (review \| security \| gates)* [verify]?`. Reorder them; see [Agent flows](architecture.md#agent-flows) |
| `flows.<name>.<step>: 'candidates' needs one build step followed by the gates` | The flow's candidates build must be its only build step, with the gates step directly after it. Remove other build steps or move `gates`; see [Build candidates](architecture.md#build-candidates) |
| `flow NAME has a test step: set test_paths in .factory/config.yaml` | A test-bearing flow needs globs where its tester may write. Set for example `test_paths: ["tests/**"]`; `factory run` refuses before any work without them |
| `the tests pass before the change` | The test step's try was not red: its tests already hold without the change. The try is discarded and the step runs again with that feedback; after two failed tries the task fails before the build |
| `The try wrote no tests.` | The tester changed nothing, but a test command fails or selects no tests before the change, so there is a test to write. When every test command already passes before the change (a documentation or spec task naming existing tests), a try that writes nothing is recorded `no tests needed` and the build starts without locked tests |
| `the test step gave up after 2 tries: The tester stopped at its step limit before finishing its acceptance checks.` | Both tester tries ran out of model calls (`max_steps: test`) before finishing. A tester that had written tests was first asked for its final report, with at most 3 more calls, and didn't finish it; one that wrote nothing isn't asked. The first try's test files carried into the second. Read each try with `factory transcript TASK --step test --all`. A tester that reads until the 75% budget nudge before writing is a contract too large for one try: split it rather than raising `max_steps`, which only moves the first write later |
| `COMMAND selects no tests: write the tests it names` | At the test commit, COMMAND names tests that do not exist. The try is discarded and the tester runs again with the reason; zero selected tests never counts as red |
| The `acceptance_untouched` gate fails | The builder changed or removed a locked tester-written line, or deleted one of its files. The gate detail names each affected file. Lines may be added, but no line from the test commit may change or go; restore the locked content rather than weakening the test |
| The `secrets` gate fails | An added line in `base..candidate` matches a credential pattern. Remove the credential and pass it through the environment instead. The detail gives `path:line pattern-name`, never the matched secret. `security.allow_secrets` paths are counted rather than failed and should be limited to intentional non-secret fixtures |
| The `guarded_paths` gate fails | A changed sensitive path is not named by the contract's goal, spec refs or acceptance criteria. Remove that change, or have a human add the exact path or an authorized `directory/` prefix to the plan. Mentions in non-goals or verification commands do not count; defaults cover CI, `.factory`, skills, guidance and lockfiles |
| A review run is recorded as `APPROVE (unproven)` | A proving reviewer reported CHANGES, but no REPRO failed again and no blocker or major was tagged `[scope]`. The verdict becomes APPROVE; the findings and `## Proof` stay in the review report and PR for the human, and the verifier receives them |
| A review run is recorded as `CHANGES (no verdict)`, or its outcome ends `(asked again)` | The reviewer's report omitted its VERDICT line, so the factory asked once more in the same conversation, allowing at most 3 extra model calls. `(asked again)` means the reply's verdict was used; `CHANGES (no verdict)` means the reply still had none, so the review counts as CHANGES and the builder is told no verdict came rather than receiving unfinished reasoning as the rejection. Read the last report with `factory show TASK --role review`. A reviewer that keeps omitting its verdict is a model problem: set `models: {review: …}` in `.factory/config.yaml` |
| A security review is recorded as `CHANGES (unparsed)` | Its report had no `## Findings` heading, so the factory failed safe and sent a capped report back to the builder. Inspect it with `factory show TASK --step security`; restore the shipped prompt or report heading rather than adding a `VERDICT:` line, which security ignores |
| A security review is recorded as `APPROVE (N below threshold)` | N findings were reported but none had critical/high severity, high confidence and a non-empty Exploit line. The run continues and the builder is not sent these findings; read the PR's `## Security` section and collapsed security report before merging |
| Status `DEAD` | The `factory run` process died (killed, crashed). `factory status --refresh` marks it failed; run the task or its plan again |
| `cannot stack TASK: its open dependencies conflict` | Merge one of the dependencies' PRs, `factory status --refresh`, then run again |
| Status `conflict` | The PR no longer applies to its base. `factory run TASK` (or its plan) resolves it; see [Merge conflicts](architecture.md#merge-conflicts) |
| `TASK: merged; can't tell whether it was changed before merging (…)` | GitHub gave no final head or the fetch failed, so no `merge` run was recorded. The task is merged all the same; inspect the PR by hand if you need to know what changed |
| A conflict resolution `failed` | The PR still holds its old head. Run the task again to rebuild it from scratch on the trunk |
| Status `ci_failed` | CI fails on the PR's head. `factory show TASK --role ci` names the checks and shows the logs; `factory run TASK` (or its plan) fixes them; see [CI failures](architecture.md#ci-failures) |
| Status `changes_requested` | A review requests changes on the PR's head, which is the factory's candidate. `factory status --refresh` marks it; `factory run TASK` (or its plan) addresses the review, and `factory show TASK --role human_review` shows the brief; see [Review comments](architecture.md#review-comments) |
| A review rework `failed` | The builder couldn't address the review, or review or gates rejected the result. The PR still holds its old head and the task is `failed` | Run the task again to rebuild it from scratch, or `factory run TASK --force` to do that straight away |
| A review was answered without a change | The builder found nothing to change; its answer was posted on the PR as a comment, the reviews count as addressed, and the task is back to `pr_open` | Nothing to do |
| A selector run is recorded as `fallback` | The selector's report had no valid `CHOICE:` line naming a passing candidate, so the smallest passing diff was chosen. The PR still opens with that candidate; read the comparison with `factory show TASK --step select` |
| A verify run ends with outcome `report (fallback)` | The verifier's summary couldn't be read in the fixed shape, so the factory wrote one from the contract, the diff and the reviewers' findings; the PR is unaffected. Read the verifier's whole report with `factory show TASK --step STEP` (STEP is the verify step's name, `verify` in the default flow); see [Pull requests](architecture.md#pull-requests) |
| A PR body says `… kept N of M characters: factory show TASK --step STEP` | The block was capped to keep the body under its 60,000-character limit. Run the command it names for the whole report; `factory show TASK` has the planner's plan and every agent's full report |
| `… not the factory's candidate: someone pushed to it` | A commit the factory didn't make is on the PR branch, so its CI isn't the factory's to fix. Fix it there, or `factory run TASK --force` to rebuild |
| A CI fix `failed` | The PR still holds the failing head. Run the task again to rebuild it from scratch on the trunk |
| `⚠ stopped: step limit` in the log | The agent used `max_steps`. Raise it with `max_steps: {ROLE: N}` in `.factory/config.yaml`, or narrow the task. A review that stops there without a verdict gets one more call, without tools, for its final review (`nudge: verdict` in the log) |
| `factory prompt` or the run log prints `⚠ <step>'s prompt has no VERDICT: line; every review will count as CHANGES` | A custom review prompt without `VERDICT: APPROVE` and `VERDICT: CHANGES` lines fails safe to CHANGES, so every attempt is spent. Add the verdict lines to `.factory/agents/<step>.md` (or its kind's override) |
| Gates fail on network or dependency fetches | The sandbox is offline. Fetch dependencies first, or pass `--network` for tasks that download |
| `web_fetch` returns `refused: …` | Read the reason in the transcript's `web` event: the URL or a redirect may be non-public, the repository's remote, outside `web.allow` or on `web.block`, a non-text content type, over the byte or redirect cap, or past `web.max_fetches`. Change the URL or the policy; do not open the sandbox network to work around a refusal |
| `web search uses brave: set BRAVE_API_KEY` (or `EXA_API_KEY` / `TAVILY_API_KEY`) | Export the named key in the environment of the factory process, not the sandbox or the repository. SearXNG needs no key |
| `warning: web search uses searxng at URL, but it did not answer: …` | The pre-run probe got no response from `web.search.url`. The factory warns and continues; `web_fetch` remains available, but `web_search` calls fail. Start or expose the SearXNG instance and check that the factory host can reach it and that its settings enable the JSON format; see [SearXNG setup](#searxng-setup) |
| `refused: search limit (N) reached` or `refused: fetch limit (N) reached` | The agent used this run's `web.max_searches` or `web.max_fetches` allowance. Raise the limit deliberately, narrow the task's research, or continue without more web requests; the counters reset for a new agent run |
| A tool is "not found" inside the sandbox | It lives under `$HOME`, which is hidden. Add its directory to `sandbox.ro_binds` and `sandbox.path` |
| `set OPENROUTER_API_KEY first` | Export the key for the providers the roles use (`factory run` lists them) |
| A push or `gh` call fails with 403 or `Permission denied` while a token is set | The token can't do it. Give it the permissions under [Credentials](#credentials), or unset `GITHUB_TOKEN`/`GH_TOKEN` to use your gh login |
| `error: PaymentRequiredResponseError: … available credits` | OpenRouter credits ran out. Parallel runs reserve credit for their in-flight requests, so this can appear before the balance hits zero. Add credits, then run the plan again |
| `error: … ConnectError` / `name resolution` | Network outage. Model calls are retried with backoff for about 30 s before the run fails; run the plan again once it's back |
| A plan run leaves a task `queued` | A dependency has no PR (it failed, is held, or is in another plan). `factory status PLAN` shows what it waits for |
| A stacked PR shows its dependency's changes | Its dependency merged but its commits didn't rebase cleanly, so it is `conflict` and targets the trunk already. Run the task to resolve it |
| `TASK: couldn't restack its PR, the next refresh tries again: …`, or `couldn't replay it onto TRUNK, the next pass tries again: …` | A fetch or push failed while moving the PR onto its new base. Nothing changed on the board, and the other PRs carried on. `factory land --watch` and `factory start` retry by themselves; otherwise run `factory status --refresh` again. If it repeats, read the git error it ends with |
| Costs show `-` | The model isn't on OpenRouter's price list, or the list couldn't be fetched |
| `CASE: hidden/solution files readable inside its sandbox: …` (or `CASE: hidden/solution files readable under its dependency_sources: …`) | The case's sandbox binds, `sandbox.path` or `dependency_sources` reach its own fixture files, so agents could read the answers. Remove that bind or source; the shipped cases bind nothing from `$HOME` |
| `CASE: required command 'X' is missing from its sandbox` | `requires` names a command not on the case sandbox's `PATH`. Add its directory to the case config's `sandbox.path` or `ro_binds`, or install the tool |
| Bench cells end `stopped` or `skipped` | The budget ran out: a `stopped` cell hit the cost limit it received when it started; a `skipped` cell never started. Raise `--max-cost`, cut variants or repeats, or preview with `--dry-run`. The command exits 1 whenever any cell ended `error`, `stopped` or `skipped` |
| `a worker is already running on this board` | Another live `factory start` owns this board. Follow its `worker.json` or run `factory stop worker`; start a second worker only on a different board. A stale `worker.json` with a dead pid is not a lock |
| `budget reached` | This board's priced spend since 00:00 UTC reached `--budget`. Running tasks finish, but nothing new starts until 00:00 UTC; restart with a larger budget or wait for the daily reset |
| `not updating TRUNK: can't reach origin` | The fetch failed. Restore network access or credentials and fix `origin`; the worker retries at the next poll |
| `not updating TRUNK: the checkout is on BRANCH` | Check out TRUNK in the main checkout, or restart with `--base TRUNK`. The worker never switches the checkout's branch |
| `not updating TRUNK: the checkout has changes to tracked files` | Commit or stash the tracked edits. Untracked files do not block the fast-forward |
| `not updating TRUNK: it has N commit(s) origin doesn't` | The checkout has local commits that are not on origin. Reconcile or move them; the worker never discards them |
| `not updating TRUNK: merge failed` | The retained fast-forward could not be applied. Check the logged git error and the checkout, then let the next poll retry |
| `claimed by HOST since HH:MM UTC` | Another board's live claim owns the task; its draft PR claim block gives the board, host, kind, start and heartbeat. Choose another task, or wait: a run takes over after the claim is silent for 30 minutes. `factory run TASK` exits 75 |
| `the claim was taken over by HOST; nothing pushed` | The run no longer owns the claim, so its candidate was not pushed and the old run must not touch the PR. Inspect the new holder's draft and rerun only after its claim ends or goes stale |
| `GitHub refused a draft PR` | The repository does not allow draft PRs. The factory removes or restores the claim head and warns that the run is unclaimed; enable drafts to coordinate several boards |
