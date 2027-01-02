# Plan: Every flow lives in the config

**Status:** Planned (2026-12-01). Workstream scoped; awaiting kickoff. Roadmap: [NEXT.md item 28](../../NEXT.md#28-flows-are-half-code-half-config).

## Plan at a Glance

**Problem:** A flow is the list of agent steps a task goes through. Two of them, `default` and `strict`, are written into the factory's code rather than the repository's config. A repository can name them but can't see or change their steps, so reading `.factory/config.yaml` doesn't show what a run will do.

**Goal:** When this work is complete, every flow a run can use is spelled out in `.factory/config.yaml`. A repository that defines no flows gets one simple fallback: a builder and a reviewer, then the usual checks.

**In scope:** the flow settings in the code and the config, this repository's config, the template new repositories start from, the tests and the docs that describe flows.

**Out of scope:** what any step does, the rules for ordering steps, and a command that adds flows to an existing config.

**Approach:**
1. Remove the two built-in flows from the code, keeping only the small fallback.
2. Write today's `default` and `strict` into this repository's config and offer them in the template, so nothing here runs differently.
3. Require the config to say which flow to use whenever it defines flows.

**First task:** `flows-config-t01`. It delivers the whole change in one PR, because the code and the config must change together.

> **Reading guide:** Start here for the purpose and scope. Read **Execution Plan** for sequencing and review boundaries, **Task Contracts** for factory-executable work, and **Design** plus the remaining sections for implementation detail.

---

## Execution Plan

### Locked Decisions

| Decision | Choice |
|---|---|
| Where flows come from | **Only `flows:` in `.factory/config.yaml`.** `default` and `strict` stop being built in. They become ordinary names that a config may define, change or leave out |
| A config without `flows:` | **A fallback `default`: build, then review.** The gates step is inserted after the review, as for any flow. It is the only flow the code holds, and it exists only when the config defines none |
| `flow:` | **Required whenever `flows:` is set.** Loading fails, naming the key and listing the defined flows. Without `flows:`, it may be unset or `default` |
| This repository | **Today's flows, written out.** Its config defines `default` (plan, build, review, gates, verify) and `strict` exactly as the code builds them now, beside `gates-first` and `lean`, and keeps `flow: strict`. Its runs, bench baselines and `--flow default` or `--flow strict` commands don't change |
| The shipped template | **Flows stay commented.** It says what the fallback is and that `flow:` is required once `flows:` is set, and offers `default` and `strict`, written out, to copy |
| `secure` ([security-review](security-review.md)) | **Not built in either.** `security-review-t06` now offers it in the template instead of the code, and waits for this task |
| Delivery | **One task, one PR.** This checkout's `factory` is an editable install, so code and config switch together when `dev` is pulled. Today's code refuses a config that defines `default` or `strict`, and the new code refuses `flows:` without `flow:` |

### Milestones

| # | Outcome | Exit criteria | Parallelizable with |
|---|---|---|---|
| **M1** | Every flow a run can use is in the config; only the fallback is in the code | The t01 tests in `tests/test_flows.py` and `tests/test_pipeline.py` pass, and the flow, config, pipeline, candidate, bench, template, scheduler, loop, prove and lander suites pass | — |

**Sequence:** `M1`, then `security-review-t06`.

### Task Contracts

| Milestone | Task IDs | Coverage |
|---|---|---|
| **M1** | `flows-config-t01` | Remove `DEFAULT` and `STRICT` and the built-in-name rule from `factory/flows.py`, and add `FALLBACK`. Stop `factory/config.py` adding flows, and require `flow:`. Change the `pipeline.Options.flow` default and add the fallback's run-log line. Write the flows into `.factory/config.yaml`, the template and `tests/conftest.py`'s demo config, and add `flow:` to the existing test configs. Add new tests in `tests/test_flows.py` and `tests/test_pipeline.py`. Update `docs/architecture.md`, `docs/reference.md`, `docs/spec/03-spec.txt` and the factory-ops skill |

```yaml
- id: flows-config-t01
  goal: "Every flow a run can use is read from `flows:` in .factory/config.yaml: `default` and `strict` are no longer built into factory/flows.py or factory/config.py, a config without `flows:` runs a fallback `default` of build then review (with the gates inserted after it), `flow:` is required whenever `flows:` is set, and this repository's config writes out today's default and strict so its runs don't change"
  spec_refs:
    - "docs/plans/flows-config.md#design"
    - "factory/flows.py"
    - "factory/config.py"
    - "docs/spec/03-spec.txt"
  depends_on: []
  non_goals:
    - "Changing what any step kind, loop behaviour, `prove` or `candidates` does, or the order rules a flow's steps must follow"
    - "Changing which flow this repository runs (`flow: strict`) or the steps of its default, strict, gates-first and lean flows"
    - "Adding the `secure` flow or any other part of security-review"
    - "A command that writes flows into an existing config"
    - "Changing factory/bench/"
  acceptance:
    - "factory/flows.py has no DEFAULT or STRICT flow, and factory/config.py adds no flow to a config: Config.flows holds exactly the flows under `flows:`. `default` and `strict` are ordinary names that a config may define, change or leave out, and no flow name is refused for being built in"
    - "A config without `flows:` gets exactly one flow, flows.FALLBACK: named `default`, a build step and a review step followed by the inserted gates step. It is the only Flow the code defines. `flow:` may be unset or `default`, and any other name raises ConfigError listing `default`. C.Config() made without a file has the same single flow"
    - "When the fallback runs, `factory run` writes one run-log line saying that no flows are configured and that the fallback runs build, review and gates"
    - "A config with `flows:` and no `flow:` raises ConfigError naming `flow` and listing the defined flows. A `flow:` or `plan_flows` entry naming an undefined flow is refused as today, listing only the configured flows"
    - "pipeline.Options.flow defaults to flows.FALLBACK, and no code in factory/ refers to a built-in default or strict flow"
    - "This repository's .factory/config.yaml keeps `flow: strict` and defines `default` (plan, build, review, gates, verify) and `strict` (test with loop map, trim and nudge; build with loop map, trim, nudge and resume; gates; review with prove and loop trim; verify) under `flows:` beside gates-first and lean. Parsed, each equals, step for step, the Flow the code built in before this change"
    - "factory/templates/config.yaml keeps its flow lines commented. It says that without `flows:` the factory runs build, review and the gates, and that `flow:` is required once `flows:` is set, and it offers default and strict written out as above. Uncommenting its `flow:` and `flows:` lines gives a config that parses with those flows"
    - "`factory config` prints `flow` and every flow in effect, the fallback included when it is the one in effect"
    - "tests/conftest.py's demo config defines `flow: default` and the default and strict flows above, so the existing CLI tests that run the demo repository, with or without `--flow default` or `--flow strict`, keep their flows. Existing test configs that define `flows:` without `flow:` gain a `flow:` line. Tests that assert the built-in flows are replaced by this task's tests"
    - "docs/architecture.md, docs/reference.md, docs/spec/03-spec.txt and the factory-ops skill (factory/templates/skills/factory-ops/SKILL.md and its identical copy in .claude/skills/factory-ops/SKILL.md) describe flows as configured, with the fallback, instead of built-in default and strict flows"
    - "docs/sessions/ has this task's session log entry, as the project rules require"
  verification:
    - "uv run pytest -q tests/test_flows.py::test_without_flows_the_fallback_is_build_then_review tests/test_flows.py::test_default_and_strict_are_ordinary_flow_names tests/test_flows.py::test_flows_without_flow_are_refused tests/test_flows.py::test_this_repository_writes_out_todays_default_and_strict tests/test_flows.py::test_the_template_flows_parse_when_uncommented"
    - "uv run pytest -q tests/test_pipeline.py::test_a_repository_without_flows_runs_build_review_and_gates"
    - "uv run pytest -q tests/test_flows.py tests/test_config.py tests/test_pipeline.py tests/test_candidates.py tests/test_bench.py tests/test_templates.py tests/test_scheduler.py tests/test_loop.py tests/test_prove.py tests/test_lander.py"
  risk: high
```

Planned test additions, all in `flows-config-t01`: five tests in `tests/test_flows.py` and one in `tests/test_pipeline.py`, named in the verification commands and described under [Test Plan](#test-plan). Each one fails before the change, so strict's red check has something to turn red.

### Risks

1. **A repository with no flow settings silently loses its planner and verifier.** Before, it ran the built-in five-step `default`. Now it runs the fallback: build, review and gates. **Action:** the run log says so on every fallback run, `factory config` prints the fallback, and the template and docs say what it is and offer the five-step `default` to copy.
2. **Repositories with `flows:` but no `flow:`, or with `flow: strict` and no `strict` defined, stop loading.** **Action:** the errors name the missing key or flow and list what is defined, and the template has `default` and `strict` written out to copy. This repository's config is updated in the same PR.
3. **Code and config disagree during the switch.** Today's code refuses a config that defines `default` or `strict`, and the new code refuses `flows:` without `flow:`. **Action:** one PR changes both. This checkout's `factory` is an editable install, so pulling `dev` switches both at once. A run of this task itself reads the main checkout's config and code (`Options.config`), not the worktree's, so it isn't affected. Any other machine pulls and reinstalls together.
4. **Many test configs change.** About 50 test configs define `flows:` without `flow:`, across `tests/test_flows.py`, `test_pipeline.py`, `test_candidates.py`, `test_config.py`, `test_bench.py` and others. **Action:** the edit is a mechanical `flow:` line, and the demo config in `tests/conftest.py` keeps every CLI test on its old flow. The builder's step limit is 170, and the reviewer checks that no test's assertions were weakened.
5. **Bench baselines stop matching.** **Action:** this repository's `default` and `strict` parse to the same steps as before, and an acceptance criterion checks that step for step, so the variants are unchanged.
6. **security-review-t06 would add a built-in `secure`.** **Action:** this PR rewrites that contract to offer `secure` in the template and makes it wait for `flows-config-t01`.

---

## Background and Evidence

- **`factory/flows.py:45` and `:50`** define `DEFAULT` (plan, build, review, gates, verify) and `STRICT` (test, build, gates, a proving review, verify, with their `loop` settings) as Python objects.
- **`factory/config.py`** adds both to every config. `_default_flows` (lines 34–36) does it for `Config()`, and `kw["flows"] = {**defined, "default": F.DEFAULT, "strict": F.STRICT}` (line 204) does it for every parsed config.
- **`factory/flows.py:116`** refuses a config that defines either name.
- **`flow:`** falls back to `"default"` when unset (`config.py:93`, `:205`), and `pipeline.Options.flow` defaults to `flows.DEFAULT` (`pipeline.py:167`).
- **This repository** sets `flow: strict` and defines only `gates-first` and `lean`, so the flow it actually runs is the one its config doesn't show.
- **The shipped template** (`factory/templates/config.yaml:43–60`) has every flow line commented. A new repository runs the built-in `default` without seeing it.
- **Bench** already takes its flows from the invoking repository's config (`factory/bench/run.py:98`, `:357`), so it needs no change.
- **Tests:** the pipeline tests' demo config (`tests/conftest.py:30`) declares no flows, and about 23 test lines run `--flow default` or `--flow strict`. `tests/test_flows.py` asserts the built-ins in `test_without_flows_the_default_flow_is_todays_pipeline` and `test_strict_is_built_in_and_cannot_be_redefined`.
- **Docs that call the flows built in:** `docs/spec/03-spec.txt` sections 1 and 2, `docs/architecture.md` (the Flows module row and "The strict flow"), `docs/reference.md` (strict "written out here for reference, not as a `flows:` entry to copy") and the factory-ops skill.

## Design

### Loading flows

```
flows: absent  ─────────────►  {default: FALLBACK}          flow: unset or default
flows: {a: …, b: …}  ───────►  {a, b}                       flow: required, one of a, b
```

`FALLBACK` replaces `DEFAULT` and `STRICT` in `factory/flows.py`:

```python
# Used only when a config defines no flows: build, review, then the inserted gates.
FALLBACK = Flow("default", (Step("build", "build"), Step("review", "review"), Step("gates", "gates")))
```

`validate` drops its built-in-name check. `config.parse` sets `flows` to the parsed `flows:`, or to `{"default": FALLBACK}` without it. It then requires `flow:` when `flows:` was given, and checks `flow` and `plan_flows` against the result. `Config.flows` defaults to `{"default": FALLBACK}`, and `Config.flow` to `"default"`.

### This repository's config

```yaml
flow: strict
flows:
  default: [plan, build, review, gates, verify]
  strict:
    - {kind: test, loop: [map, trim, nudge]}
    - {kind: build, loop: [map, trim, nudge, resume]}
    - gates
    - {kind: review, prove: true, loop: [trim]}
    - verify
  gates-first: …            # unchanged
  lean: …                   # unchanged
```

### The template

The flow block stays commented. It says what the fallback is, says that `flow:` is required with `flows:`, and lists `default` and `strict` as above, followed by the existing `candidate-flow`, `gates-first` and `lean` examples.

## Files Changed

| File | Change |
|---|---|
| `factory/flows.py` | Remove `DEFAULT`, `STRICT` and the built-in-name rule; add `FALLBACK`; update the module docstring |
| `factory/config.py` | Stop adding built-in flows; the fallback without `flows:`; require `flow:` with `flows:` |
| `factory/pipeline.py` | `Options.flow` defaults to `FALLBACK` |
| `factory/cli.py` | The run-log line when the fallback runs |
| `.factory/config.yaml` | `default` and `strict` written out under `flows:` |
| `factory/templates/config.yaml` | The fallback explained, `flow:` required with `flows:`, and `default` and `strict` to copy |
| `tests/conftest.py` | The demo config defines `flow: default` with `default` and `strict` |
| `tests/test_flows.py`, `tests/test_pipeline.py` | New tests (below); built-in assertions replaced |
| `tests/test_config.py`, `tests/test_candidates.py`, `tests/test_bench.py`, `tests/test_loop.py`, `tests/test_prove.py`, `tests/test_lander.py`, `tests/test_templates.py` | A `flow:` line where a test config defines `flows:` |
| `docs/architecture.md`, `docs/reference.md`, `docs/spec/03-spec.txt` | Flows are configured, with the fallback |
| `factory/templates/skills/factory-ops/SKILL.md`, `.claude/skills/factory-ops/SKILL.md` | The same, in both identical copies |
| `docs/sessions/` | The task's dated session log entry |

## Test Plan

### Unit tests

In `tests/test_flows.py`:

- `test_without_flows_the_fallback_is_build_then_review`: `C.parse({})` and `C.Config()` hold only `default`, whose steps are build, review and gates. `C.parse({"flow": "strict"})` raises ConfigError listing `default`.
- `test_default_and_strict_are_ordinary_flow_names`: a config may define `default` and `strict` with any valid steps, and `Config.flows` holds exactly the configured flows. A config defining only `lean` has no `default` or `strict`.
- `test_flows_without_flow_are_refused`: `flows:` without `flow:` raises ConfigError naming `flow` and listing the defined flows.
- `test_this_repository_writes_out_todays_default_and_strict`: this repository's `.factory/config.yaml` parses to `default` and `strict` with exactly the steps, loops and `prove` the code built in before (written out in the test).
- `test_the_template_flows_parse_when_uncommented`: uncommenting the template's `flow:` and `flows:` lines gives a config that parses, with `default` and `strict` as above.

### End-to-end tests

- `tests/test_pipeline.py::test_a_repository_without_flows_runs_build_review_and_gates` drives the real CLI on a demo repository whose config has no `flows:`. The task's runs are build, review, then the gates and the PR, with no plan or verify run, and the run log has the fallback line.

## Verification

- The three commands in the contract, then `uv run pytest -q` (the unit gate).
- By hand after merge, from an up-to-date `dev` checkout: `factory config` prints `flow: strict` and the four flows, and `factory run TASK --flow default` on any task still starts with a plan step.

## Cross-Workstream Coordination

- **Depends on:** none.
- **Required by:** [security-review](security-review.md). `security-review-t06` now waits for `flows-config-t01` and offers `secure` in the template instead of building it in, and its tests no longer update the built-in-flow tests this task replaces.
- **Overlaps without ordering:** `security-review-t01` and `t02`, `external-evals-t01` and the devbox tasks change `factory/config.py` or `factory/pipeline.py`. This task's lines there are few, and the factory's conflict rework handles whichever lands second.
- **Related:**
  - [agent-loop-perf](agent-loop-perf.md) runs `default` and `strict` by name. This repository's config keeps both, so it is unaffected.
  - [strict-flow](strict-flow.md) and [agent-flows](agent-flows.md), both merged, introduced the built-in flows this plan moves into config.

## Notes / Out of Scope

- **Adding flows to an existing config.** A `factory init --flows` or similar could write `default` and `strict` into an existing config. For now the errors and the template point at what to copy.
- **`tests/_sim_t05_docs.py`** is a script, not a collected test, and still looks for the old "second built-in" wording. It can be updated or deleted separately.
