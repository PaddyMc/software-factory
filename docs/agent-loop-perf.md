# Operating the agent-loop evaluation

`benchmarks/agent-loop/run.py` compares two trusted source revisions without changing the
review queue, promoting a baseline, opening a PR, or publishing a cell to the bench ledger.
It runs the native `factory.bench.run` one-cell interface with the sandbox enabled and the
global model override unset. A full window is **36 serial cells**: two arms × two flows ×
three cases × three repeats. Baseline-first and candidate-first pairs alternate.

## Prerequisites

Run the driver from a trusted checkout with Git objects for both revisions and for all three
case manifests. Each arm's locked dependencies must already be warm in the **driver's**
`$FACTORY_HOME/cache/uv`, not only in `uv`'s global default cache. Warm that cache for both
revisions before going offline. The runner snapshots `$FACTORY_HOME/cache` once, seeds both
arm state directories from that snapshot, and points each install at its own seeded `uv`
cache. The driver uses its own `benchmarks/agent-loop/cases`; it copies that suite into the
result directory before either arm can make a paid call.

Preview and run also require a cached price for every model assigned to a planning, testing,
building, review or verification role. OpenRouter prices are read from
`$FACTORY_HOME/cache/openrouter-prices-v2.json` (or the corresponding default Factory home).
Provision that cache through the normal trusted price-cache process before invoking this
offline command. An unknown model is named in the error; the runner does not fetch a price or
substitute a zero price.

Provider credentials are needed only by `run`, not by `preview`. Use a dedicated evaluation
credential and keep the candidate ref trusted: an agent evaluation executes code from the
selected revision inside the benchmark sandbox.

### Set a provider-side spending ceiling

`--max-cost` is a **shared scheduling allowance**, not a hard provider limit. Before each cell
the runner passes the remaining allowance as that cell's `--cost-limit`. The last in-flight
cell can exceed it, so the final evidence can report spend above the CLI allowance.

Before a live run:

1. Create a dedicated provider key or subaccount for this evaluation.
2. Set its provider-side hard credit/spending cap to no more than the amount approved for the
   window, including the possible overshoot from one cell. A usage alert is not a hard cap.
3. Restrict or revoke the key after the window if it is not needed for another reviewed run.
4. Set both the provider cap and `--max-cost`; neither replaces the other.

If the allowance reaches zero, no further cell is started. Unstarted cells remain in the
record as skipped, the window is marked exhausted, and its verdict cannot be `pass`. Finished
cell directories and their native `cell.json` and `factory.db` files are preserved.

## Preview the exact comparison

```sh
uv run --offline python3 benchmarks/agent-loop/run.py preview \
  --baseline-ref BASE --candidate-ref CANDIDATE
```

Preview resolves each ref once to a full commit, checks out both revisions independently,
loads every active role's model and step limit from that revision, hashes its prompt bytes,
checks cached prices, and prints the cases and 36-cell count. It performs no sandbox
provisioning, bench invocation, credential check or paid call. The two revisions may be the
same commit; they still receive separate checkouts and run identities.

`--base-ref` is accepted as an alias for `--baseline-ref`.

## Run one window

```sh
uv run --offline python3 benchmarks/agent-loop/run.py run \
  --baseline-ref BASE --candidate-ref CANDIDATE --max-cost 50.00
```

`--max-cost` must be explicitly present, finite and greater than zero. `--budget` is an alias.
Without the fixture-bench test seam, each revision is installed separately with
`uv sync --offline --frozen` and its own `.venv` runs its own bench module. Both arms receive
separate state directories populated from one cache snapshot. The frozen case directory,
attempt cap, sandbox setting and cache policy are shared.

Before scheduling, the runner preflights **every case for both arms**. This checks provider
requirements, required tools, offline dependency sources, read-only inputs, and that
hidden/solution files are not exposed inside the sandbox; it does not execute the hidden
checks. A failed preflight, unknown ref, missing price or invalid budget refuses the run
before a paid cell.

The result is printed as `evidence: PATH`. By default it is a new directory under
`$FACTORY_HOME/agent-loop/runs/`; `--out DIR` chooses a different parent and still creates a
unique directory per window. The directory contains:

- `evidence.json`: immutable source revisions, suite and case digests, per-arm run IDs,
  resolved role models/limits/prompt hashes, every planned cell, verdicts, status and spend;
- `cases/`: the exact frozen suite used by both arms;
- `cells/`: separate native cell evidence for every started arm/flow/case/repeat;
- `state/`: separate arm state and equally seeded offline caches.

Outcomes and wall seconds come from the native bench's `cell.json`. The driver does not turn a
provider error or failed command into a solve. It reads only that cell's own `factory.db` to
split wall time into model steps, gates, and the remaining setup/grader interval. Per-case
solve counts and timing distributions, including outliers, remain in the saved flow verdict.

### Verdict and exit status

The command prints the overall verdict, a verdict for `default` and `strict`, changed role
configuration, a setup/model/gates timing breakdown, and total spend.

| Exit | Meaning | Operator action |
|---|---|---|
| `0` | `pass`: both flows have adequate comparable evidence and no demonstrated regression | Evidence supports review; it does **not** merge or promote anything automatically. |
| `1` | `regression`: the decision rule found a credible false pass, repeated solve loss, or confirmed slowdown | Preserve the evidence and inspect the named flow, case and role configuration. |
| `2` | Inconclusive/unusable evidence, exhaustion, interruption, setup failure, invalid arguments, or another refusal | Do not promote. An inconclusive or missing sample is not a pass. |

A solve loss or slowdown in one window is inconclusive pending a fresh comparable window.
Failed commands and provider errors stay visible as failures but make the affected evidence
inconclusive. The complete rule is in `docs/plans/agent-loop-perf.md#decision-rule`.

## Confirm a first window

```sh
uv run --offline python3 benchmarks/agent-loop/run.py run \
  --confirm /path/to/FIRST.json --max-cost 50.00
```

Confirmation re-pins the full baseline and candidate revisions recorded in `FIRST.json` and
runs 36 fresh cells with new run IDs and a separate result directory. It does not reuse a
first-window cell or overwrite the first evidence. Its evidence has `confirm_of` pointing to
the first window and its stored decision is the two-window verdict. The second window needs
its own provider allowance and provider-side ceiling.

## Rescore offline

```sh
uv run --offline python3 benchmarks/agent-loop/run.py report \
  --evidence /path/to/RESULT.json
```

Report recomputes the decision from the recorded cells; it does not trust the stored verdict,
start a bench, install anything, or call a provider. For confirmation evidence it also reads
the saved `confirm_of` first window. The command prints the recomputed result but does not
rewrite either evidence file. This is useful after fixing a reporting issue or auditing an
edited copy of a result; always preserve the original native evidence.

## Optional external scheduling

No timer is installed or enabled by this repository. Scheduling is an operator opt-in. After
previewing and approving the exact refs, an existing cron daemon or systemd timer may invoke
the same `run` command with a fixed reviewed baseline, trusted candidate, and explicit budget.
For example, the command in a reviewed timer definition could be:

```sh
cd /srv/agent-loop-driver && \
  uv run --offline python3 benchmarks/agent-loop/run.py run \
  --baseline-ref REVIEWED_BASE_SHA --candidate-ref TRUSTED_CANDIDATE_SHA \
  --max-cost 50.00
```

Use full reviewed SHAs for unattended runs; a moving branch name changes what a later timer
invocation evaluates. The runner takes a non-blocking lock scoped to the driver checkout and
Factory home. A second invocation on the same runner exits `2` before checkout, preflight or
a cell, so overlapping timer firings cannot start duplicate paid work. The lock is released
on exit or process death. Keep timer logs outside the workload sandbox and inspect every
`evidence: PATH` result; scheduling never implies automatic promotion.

## Reproduce the initial baseline independently

The three case manifests name full `base` and `reference` commits, first-parent extraction
rules and the held-out digest. The runner validates these records and hashes the frozen suite
before use. To materialize the original snapshots separately from an evaluation, use the
exporter from a full trusted clone with warm locked dependency caches:

```sh
uv run --offline python3 benchmarks/agent-loop/export.py \
  /srv/full-clone benchmarks/agent-loop/cases /secure/agent-loop-cases
```

Here `/srv/full-clone` is the full local clone containing the pinned Git objects. The exporter
checks that each `reference` merge's first parent is the declared `base`, builds only the
listed extraction paths from local Git objects, and checks the held-out files against the
manifest digest. It does not execute the hidden tests. Keep that export and its evaluator
checks outside the workload sandbox. Historical `/tmp` measurements are not a substitute for
this pinned baseline.
