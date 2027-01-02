# This repository's bench suite

`factory bench` can replay tasks this factory has already merged, so flows, models and prompts can be compared on the same work. This page records the suite, how it was checked, and each baseline. [docs/goal-loop.md](goal-loop.md) is the protocol for using it, and `factory bench ledger` lists every run.

The suite and its runs are on the machine that made them, not in git. Below, `BENCH` is `$FACTORY_HOME/bench` there.

## 2027-01-02

**`default` and `gates-first` did equally well, at the same cost and speed.** Each got 21 of 24 tries right once unclear tasks are allowed for. `strict`, tried once per case, got 7 of 8 right and took 45–50% longer. Only large differences would show in a suite this small.

### Baseline: `default` and `gates-first`

Run `20270102-122637`: 8 dev cases, 3 tries each, factory `0.1.0 (v0.1.0-217-g3670c78)`. Eight of its 48 cells are reused from `20270102-101253`.

| | `default` | `gates-first` |
|---|---|---|
| Solved, as the bench scored it | 17/24, 71% [46–92] | 21/24, 88% [67–100] |
| **Solved, after checking each failure** | **21/24, 88%** | **21/24, 88%** |
| pass^3 (as scored / checked) | 38% / 75% | 75% / 75% |
| Recorded cost per cell | $1.33 | $1.35 |
| Recorded cost per solved cell (as scored) | $1.36 | $1.35 |
| Minutes per cell | 20.6 | 21.1 |
| False passes (as scored) | 7 | 3 |
| Regressions, tampered | 0, 0 | 0, 0 |

The bench's comparison, on its own scores:

```
gates-first vs default: solved +17 pts [−8, +42] inconclusive · cost +$0.02/cell [−$0.16, +$0.17] inconclusive
```

| Case | `default` scored | checked | `gates-first` scored | checked |
|---|---|---|---|---|
| `pr-descriptions-t03` | 1/3 | 3/3 | 3/3 | 3/3 |
| `strict-flow-t01` | 3/3 | 3/3 | 3/3 | 3/3 |
| `strict-flow-t02` | 2/3 | 3/3 | 3/3 | 3/3 |
| `strict-flow-t03` | 1/3 | 1/3 | 2/3 | 2/3 |
| `strict-flow-t04` | 2/3 | 3/3 | 3/3 | 3/3 |
| `strict-flow-t06` | 2/3 | 2/3 | 1/3 | 1/3 |
| `strict-flow-t07` | 3/3 | 3/3 | 3/3 | 3/3 |
| `webui-t02` | 3/3 | 3/3 | 3/3 | 3/3 |

Both flows are below 90% on either count, so `suite.yaml` has no `saturated` list. There is little room above 88%, though: the suite will show a flow getting worse, or cheaper, more easily than one getting better.

### Every failure in the baseline

A failure is *disputed* when the task doesn't state what the hidden test wants, or can be read two ways. Each disputed answer was marked again on a copy with only that check relaxed, and counts as solved only if every other hidden and existing test passed. All four did. The judgement was made by hand, by the same agent that wrote the interface notes below.

| Flow, case, try | What happened | Counted as |
|---|---|---|
| `default` `strict-flow-t03` #1 | After a crash, the next attempt starts fresh but isn't given the plan | Failed |
| `default` `strict-flow-t03` #2 | An attempt after a conflict resolution resumes the old conversation; the task says it starts fresh | Failed |
| `gates-first` `strict-flow-t03` #2 | The same mistake | Failed |
| `default` `strict-flow-t06` #2 | Resets the worktree correctly, but the log line isn't the exact text the task gives | Failed |
| `gates-first` `strict-flow-t06` #2 | The same slip | Failed |
| `gates-first` `strict-flow-t06` #3 | Accepts `prove: null`; the task says anything but a boolean is an error | Failed |
| `default` `pr-descriptions-t03` #1, #3 | Counts a skipped gate as not passed when another gate fails; the task only says how to count it when all pass. #1 also leaves no blank line after the rule | Disputed, solved |
| `default` `strict-flow-t02` #3 | Counts only a directory's direct files; the task says "its tracked-file count" | Disputed, solved |
| `default` `strict-flow-t04` #3 | Rejects a flow that breaks two rules by naming the other rule | Disputed, solved |

Every one of these answers had passed its flow's own gates and review. Across both flows' 48 tries, a reviewer asked for changes once.

### `strict`, one try per case

Run `20270102-101253`: all three flows, once per dev case, before the last four wording fixes below. `strict` wasn't part of the three-try baseline, so its numbers are rougher.

| | `default` | `gates-first` | `strict` |
|---|---|---|---|
| Solved, as the bench scored it | 7/8 | 5/8 | 3/8 |
| **Solved, after checking each failure** | **7/8** | **8/8** | **7/8** |
| Recorded cost per cell | $1.26 | $1.38 | $1.56 |
| Minutes per cell | 19.3 | 20.4 | 29.3 |

- `strict` cost more than `default`: +$0.30 per cell [+$0.11, +$0.50].
- Its one counted failure is `pr-descriptions-t03`, where the tester removed a check from an existing test that the task says must pass unmodified.
- Its `strict-flow-t04` was scored `tampered` because it edited `tests/conftest.py`. The task never says that file is protected, and every test passes with the original put back.
- **Don't quote this run's scores as the bench gives them.** The wording that tripped `default` had already been fixed by then, and the wording that tripped the other two had not.

### The suite

`BENCH/suites/software-factory`: 13 cases, all of kind `replay`, 8 dev and 5 holdout. The holdout has not been run.

`factory bench mine` was given the 28 quickest-to-check of 90 usable merged tasks (162 had merged). It wrote 21 cases and refused 7 as broken, because the repository's own tests failed in the replay: `bench-t03`, `bench-t04`, `bench-t05`, `measure-t01`, `measure-t03`, `thoughts-t01` and `webui-t07`.

| Case | Split | PR | Check | Mutants killed |
|---|---|---|---|---|
| `pr-descriptions-t03` | dev | #39 | ok | 14/20 |
| `strict-flow-t01` | dev | #67 | ok | 14/20 |
| `strict-flow-t02` | dev | #68 | ok | 19/20 |
| `strict-flow-t03` | dev | #69 | ok | 15/20 |
| `strict-flow-t04` | dev | #70 | ok | 14/20 |
| `strict-flow-t06` | dev | #72 | ok | 18/20 |
| `strict-flow-t07` | dev | #76 | ok | 16/20 |
| `webui-t02` | dev | #30 | ok | 13/20 |
| `measure-t02` | holdout | #59 | **weak** | 9/20 |
| `pr-descriptions-t01` | holdout | #37 | ok | 14/20 |
| `pr-descriptions-t04` | holdout | #40 | ok | 14/20 |
| `version-t01` | holdout | #46 | ok | 15/20 |
| `webui-t01` | holdout | #29 | ok | 14/20 |

Eight more cases passed the check but were set aside in `BENCH/suites/software-factory-spare`, because their hidden tests can't judge another answer fairly:
- `webui-t03` to `webui-t06` and `thoughts-t03` test details of the original page or wording.
- `flow-tuning-t03` and `flow-tuning-t04` include another task's tests.
- `strict-flow-t08` has a test that passes and fails on the same code.

### What was changed by hand

`factory bench check` proves that the original answer passes. It can't show that a different, correct answer would, and many wouldn't have. So the mined cases were edited; no hidden test was changed.

1. **`test_paths: ["tests/**"]` in every case's config,** so that `strict` can run.
2. **Files the hidden tests replace are no longer `protected`.** Some tasks say to edit them. The list is in `BENCH/eval-t09-logs/unprotected-files.json`.
3. **One acceptance item in each dev case, starting "Interface the tests use".** It gives the names, formats and messages the hidden tests need. Every flow sees the same text. The holdout cases don't have one yet, and at least `version-t01` needs it before use.
4. **Wording fixes to those items after failures showed gaps.** Three after the first run of `default` (`strict-flow-t03`, `strict-flow-t06`, `webui-t02`), and four before the baseline (`pr-descriptions-t03`, `strict-flow-t01`, `strict-flow-t06`, `webui-t02`). Cells run on the old wording were not reused.

After edits 1 to 3 the dev cases were checked again, without mutants, and all eight held. The fixes in 4 changed only the task text, so they were loaded but not checked again.

The current text is in `BENCH/eval-t09-logs/interface-notes.yaml`, with earlier versions beside it. The four disputed answers above show gaps that are still there. They were left alone so the baseline stays reusable; fix them when it is next rerun.

### Cost

**The runs cost $125.90, by OpenRouter's count. The bench recorded $91.61.**

| Run | What it was | Recorded | OpenRouter charged |
|---|---|---|---|
| `20270102-001650`, `20270102-003807` | Trials; the first was stopped because of badly copied cases | $1.86 | $3.77 |
| `20270102-011805` | `default` once per case | $10.63 | $13.25 |
| `20270102-101253` | All three flows once per case, 19 new cells | $27.05 | $38.46 |
| `20270102-122637` | The baseline, 40 new cells | $52.07 | $70.42 |

Cells from the stopped trial aren't in the recorded figure. The likely cause of the rest is the price table: it holds one price per model, which for both main models matches the cheapest provider on OpenRouter, while calls also go to dearer ones. The same table prices every factory run, so `factory status`, `--max-cost` and the worker's budget probably read low too. For a bench run, allow about 1.4 times the recorded cost.

### Running it again

The baseline is reused only with the same factory version, cases, flows and models. `$FACTORY_HOME/eval-code` is a clone at `3670c78` kept for that:

```bash
cd "$FACTORY_HOME/eval-code"
.venv/bin/factory bench run --cases "$FACTORY_HOME/bench/suites/software-factory" --split dev \
  --flow CANDIDATE --repeat 3 --parallel 4 --baseline 20270102-122637 --max-cost USD --note "…"
.venv/bin/factory bench compare 20270102-122637:gates-first RUN:CANDIDATE
```

On newer factory code, or after fixing the cases, run the baseline again first. This is how it was made:

```bash
factory bench mine DIR --task TASK                 # once per task, no model calls
factory bench check --cases DIR --mutants 20       # no model calls
factory bench run --cases SUITE --split dev --flow default --flow gates-first --flow strict \
  --repeat 1 --parallel 4 --baseline 20270102-011805 --max-cost 34
factory bench run --cases SUITE --split dev --flow default --flow gates-first \
  --repeat 3 --parallel 4 --baseline 20270102-101253 --max-cost 56
```

### What this can and can't tell you

- **It supports the move from `strict` to `gates-first` as the default flow** (#290): `strict` was slower and dearer here, with no sign of better answers. That rests on one try per case.
- **It doesn't separate `default` from `gates-first`.** With 8 cases, a difference in solved rate smaller than about 25 points won't show.
- **The tasks are narrow.** All come from this repository, six of the eight from one plan (strict-flow), and quick tests were a condition for being picked. Large or slow tasks may behave differently.
- **Read every failure before believing a score.** Seven of the nine failures in the three-flow run, and four of the ten in the baseline, came from unclear tasks rather than wrong answers.
