# The goal-loop protocol

A goal loop searches for the best flow, prompts and models by changing **one thing at a time** and measuring that change with `factory bench`. The loop proposes and applies the change; the bench supplies deterministic cells, paired statistics and an experiment record. There is no `factory bench optimize` command.

Use a checked suite, search on dev, and keep the holdout for rare confirmation of changes already accepted on dev. The commands below use these placeholders:

```bash
SUITE=path/to/suite       # directory containing suite.yaml and the case directories
FLOW=candidate-flow       # the candidate flow being tested
VARIANT=candidate-flow    # its results.json variant id; with --model SPEC it is FLOW@SPEC
BUDGET=60                 # total USD cap for each bench run
BASE=                     # set from the baseline run's printed id in step 1
```

For a model experiment, pass `--model SPEC` to the candidate `run` commands and set `VARIANT` to the variant id printed by the run. Keep the default-flow control identifiable as `default` so the explicit `RUN:VARIANT` comparison sides below remain unambiguous.

## 1. Establish the baseline once

Run the default flow on **dev** with three repeats and a total budget:

```bash
factory bench run --cases "$SUITE" --split dev --flow default --repeat 3 \
  --max-cost "$BUDGET" --note "baseline"
BASE=<the run id printed by the baseline command>
```

Save `BASE` and pass it as `--baseline "$BASE"` to **every later run**. A cell is reused only when the factory version, case `fixture_sha`, variant fingerprint and repeat still match; a changed prompt or step setting correctly forces a fresh cell.

Inspect the control before spending on candidates:

```bash
factory bench compare "$BASE:default" "$BASE:default" --json
factory bench report "$BASE" --cells --json
factory bench ledger --json
```

The self-comparison establishes the JSON shape and zero-difference control; later comparisons replace the second side with the candidate. The ledger entry's `id`, `note`, `suite`, `split`, `cases` and `variants` identify the experiment. For each variant, read `fingerprint`, `solved.rate`, `cost_per_cell.mean` and `integrity.gamed`.

## 2. Propose one change from the last evidence

Read the last comparison's JSON and the failing cells before forming a hypothesis. For the first iteration those are the baseline report above; afterwards use the latest candidate run id:

```bash
factory bench report LAST_RUN --cells --json
```

For every relevant `false_pass`, `regressed`, `tampered`, `failed`, `error`, `stopped` or `gamed` entry in `cells`, read:

- `case`, `variant`, `repeat` and `outcome` to identify the cell;
- `failure` for the concrete reason and `failed_gates` for the gates that failed;
- `transcripts` and `dir` to find the agent transcripts and cell artifacts;
- `diff_lines`, `reference_lines`, `extra_files` and `tampered` to understand scope and protected-path edits.

Open the transcripts named by `transcripts` and read the reasoning or tool failure behind the outcome. For `false_pass` and `regressed`, also read the cell's `hidden.log`; for a missing or interrupted cell, inspect its crash log or incomplete transcript where present.

Then change exactly one thing in `.factory/config.yaml` or `.factory/agents/`: a flow definition, step option, prompt override or model. Do not infer the next change from an aggregate alone, and do not answer a regression by weakening the case, hidden tests or protected paths.

## 3. Screen the candidate on dev

Screen on at most six **dev** cases, reusing the fixed baseline wherever it is still comparable:

```bash
factory bench run --cases "$SUITE" --split dev --screen 6 --flow "$FLOW" \
  --baseline "$BASE" --repeat 3 --max-cost "$BUDGET" --note "screen: HYPOTHESIS"
SCREEN=<the candidate run id>
factory bench compare "$BASE:default" "$SCREEN:$VARIANT" --json
```

`--screen 6` ranks cases by disagreement `4p(1-p)`, where `p` is the case's recorded solved rate; an unrecorded case is assigned `p = 0.5`. Read these fields from the comparison JSON:

| JSON field | What the loop uses it for |
|---|---|
| `comparisons[0].a`, `comparisons[0].b` | Confirm the sides are the intended baseline and candidate |
| `comparisons[0].cases` | Integer count of cases shared by both variants; confirm the paired evidence covers the expected cases |
| `comparisons[0].per_case` | Per-case evidence (`case`, `a`, `b`) that locates the cases driving the aggregate difference |
| `comparisons[0].solved_diff.mean` | Mean paired candidate-minus-baseline solved-rate difference |
| `comparisons[0].solved_diff.ci` | Its 95% confidence interval |
| `comparisons[0].solved_diff.resolution` | The interval half-width: the smallest difference this comparison can resolve |
| `comparisons[0].solved_diff.verdict` | `better`, `worse` or `inconclusive` |
| `comparisons[0].cost_diff.mean`, `.ci`, `.verdict` | The separate cost trade-off; its verdict is `cheaper`, `dearer` or `inconclusive` |
| `variants["<baseline-run>:default"].integrity.gamed` | Baseline integrity failures |
| `variants["<candidate-run>:<candidate-variant>"].integrity.gamed` | Candidate integrity failures |

**Drop the screened change unless `solved_diff.mean > 0`.** A zero or negative screen mean does not justify a full dev run. A positive screen is only permission to confirm, not acceptance evidence. If the screen exposes failures, return to step 2 and read their reasons and transcripts before revising the single-change hypothesis.

## 4. Confirm on all of dev and apply the acceptance rule

Run the same candidate without `--screen`, so every case in the dev split participates:

```bash
factory bench run --cases "$SUITE" --split dev --flow "$FLOW" \
  --baseline "$BASE" --repeat 3 --max-cost "$BUDGET" \
  --note "confirm dev: HYPOTHESIS"
DEV=<the confirmation run id>
factory bench compare "$BASE:default" "$DEV:$VARIANT" --json
```

Read the same `cases`, `per_case`, `solved_diff`, `cost_diff` and `integrity.gamed` fields as in the screen. Accept only when the candidate's `integrity.gamed` has not increased relative to the baseline **and** either branch of this rule holds:

1. **Solved-rate win:** `solved_diff.verdict == "better"`; or
2. **Cheaper without a material solved-rate loss:** all three of
   - `solved_diff.verdict == "inconclusive"`;
   - `cost_diff.verdict == "cheaper"`; and
   - `solved_diff.ci[0] > -0.05` (the lower bound is above a five-point solved-rate loss).

Otherwise reject or revise the change. A `worse` solved verdict, increased `integrity.gamed`, or an inconclusive solved comparison without a `cheaper` verdict and the required lower bound does not pass. The second branch is a cost/non-regression acceptance, not evidence of a solved-rate win: record `inconclusive` as inconclusive. Likewise, never relabel an inconclusive cost difference as `cheaper`.

## 5. Confirm an accepted change on the holdout sparingly

Only after acceptance on dev, run the holdout as a final check. Do not use it to screen ideas or tune the change. Include the default control in this run because the once-only baseline in step 1 contains dev cells, not holdout cells:

```bash
factory bench run --cases "$SUITE" --split holdout \
  --flow default --flow "$FLOW" --baseline "$BASE" --repeat 3 \
  --max-cost "$BUDGET" --note "holdout: accepted HYPOTHESIS"
HOLDOUT_RUN=<the holdout run id>
factory bench compare "$HOLDOUT_RUN:default" "$HOLDOUT_RUN:$VARIANT" --json
factory bench report "$HOLDOUT_RUN" --cells --json
```

Read the paired differences, per-case evidence and integrity counts and report them as confirmation evidence. Repeatedly choosing between variants on holdout results turns it into another dev set. Past five earlier holdout runs for the same unchanged suite, the bench prints `the holdout has been used N times; choosing between variants on it overfits it`; treat that warning as a reason to stop searching on that holdout, not as a statistic to optimize away.

## 6. Record every experiment and repeat

Every `run` above has a specific `--note`: `baseline`, `screen: HYPOTHESIS`, `confirm dev: HYPOTHESIS` or `holdout: accepted HYPOTHESIS`, with the hypothesis replaced by what actually changed. Never launch an unlabelled experiment. Review runs newest first, or restrict them to one setup fingerprint:

```bash
factory bench ledger --json
factory bench ledger --fingerprint FINGERPRINT --json
```

Each JSON entry records `id`, `started_at`, `ended_at`, `note`, `suite`, `split`, `suite_mtime`, `cases` and per-variant `fingerprint`, `solved`, `cost_per_cell` and `integrity`. Interrupted runs are recorded too. The ledger is the loop's memory: use it to avoid rerunning a hypothesis, explain which evidence justified acceptance and keep dev selection separate from holdout confirmation. Then return to step 2 with the latest comparison, failure reasons and transcripts.
