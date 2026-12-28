# SWE-rebench: prepare, run, report and re-grade

This runbook takes one calendar month from a source export to a factory result and an independent re-grade. The commands use `2026-03` as an example; choose the newest complete monthly split available when you measure, and use that same month throughout.

## What it measures, and why this benchmark

[SWE-rebench](https://swe-rebench.com/) measures whether an agent resolves real Python GitHub issues at the recorded base commit. A candidate is resolved only when every test listed in both `FAIL_TO_PASS` and `PASS_TO_PASS` passes. The factory runs its configured agent flow on the issue, then grades the candidate with SWE-bench's pytest parsing and resolution rules.

The [leaderboard dataset](https://huggingface.co/datasets/nebius/SWE-rebench-leaderboard) was chosen because it continually collects new issues and pull requests, publishes one month per split, and supplies a prebuilt Docker image for each task. A recent month can postdate a model's training data, reducing the training-set contamination of older, static benchmarks. It is a better fit here than SWE-bench Verified, whose tasks are old enough to be contaminated; SWE-bench Pro, whose multi-language setup and much larger image footprint are outside this measurement; and PatchEval, which measures security work only.

The unit of measurement is one whole month, not a convenient sample. The factory's `strict` flow is run once per task. Keep the source export, prepared suite, run id, report, predictions and harness version together: they are the evidence behind the result.

## 1. Prepare an x86_64 host

Use an **x86_64 Linux host** with Docker. The public task images are built for that architecture; an ARM laptop or VM needs a remote x86_64 Docker host rather than emulation. Install Git, [`uv`](https://docs.astral.sh/uv/), and Docker Engine, start the daemon, and give your user permission to use it. Then install this checkout of the factory:

```bash
git clone https://github.com/PaddyMc/software-factory.git
cd software-factory
uv tool install --editable .

uname -m                         # must print x86_64
docker info >/dev/null           # the daemon must be reachable
factory version
```

Export the credentials for the models in `.factory/config.yaml`. This checkout's pinned models use OpenRouter:

```bash
export OPENROUTER_API_KEY=...
```

Images are the main disk cost. There is no safe single GB figure for every month: preparation inspects or pulls each selected row's `docker_image`, and months contain different images. Before starting, check Docker's current use and free space with `docker system df` and `df -h`. After preparation, use the manifest's `image_bytes` total to decide whether to continue, and leave additional room for shared layers, extracted worktrees, run outputs and the external grader. Do not start a month unless the disk holding Docker's data root has that room.

Set paths for the month. Keep them outside any case repository:

```bash
export MONTH=2026-03             # replace with the chosen YYYY-MM
export WORK="$PWD/swe-rebench-$MONTH"
export SOURCE="$WORK/$MONTH.jsonl"
export CASES="$WORK/cases"
mkdir -p "$WORK"
```

## 2. Export one month to JSONL

The Hugging Face split replaces the month's dash with an underscore. Use the [`datasets`](https://huggingface.co/docs/datasets/) library to download `nebius/SWE-rebench-leaderboard` and write that split as JSONL:

```bash
uv run --with datasets python - <<'PY'
import os
from datasets import load_dataset

month = os.environ["MONTH"]
split = month.replace("-", "_")
rows = load_dataset("nebius/SWE-rebench-leaderboard", split=split)
rows.to_json(os.environ["SOURCE"])
print(f"exported {len(rows)} rows from {split} to {os.environ['SOURCE']}")
PY

wc -l "$SOURCE"
```

`to_json` writes one JSON object per line. Preparation also filters `created_at` by `--month`, so a source containing several splits is valid, but exporting just the selected split makes the measurement easier to audit. Preserve this file unchanged; its SHA-256 goes into the preparation manifest.

## 3. Prepare the suite and read `prepare.json`

Run preparation from the factory checkout:

```bash
factory bench prepare --source "$SOURCE" --month "$MONTH" --out "$CASES"
```

The complete interface is `factory bench prepare --source FILE --month YYYY-MM --out DIR [--instances ID ...]`. `--source` accepts JSONL, one JSON object, or a JSON list; `--month` selects rows whose `created_at` starts with that `YYYY-MM`; `--out` is the suite directory. The optional, repeatable `--instances ID` prepares exactly those instance ids instead of every row in the month. For a one-case smoke preparation, use a different output directory, for example:

```bash
factory bench prepare --source "$SOURCE" --month "$MONTH" \
  --out "$WORK/pilot" --instances django__django-12345
```

Preparation validates the patches and test metadata, inspects or pulls the image, copies `/testbed` at `base_commit`, and separates the hidden test patch from the gold solution. It then checks each case in its own container:

1. **template:** a generated passing test passes and a failing test fails through the contract's verification command;
2. **base:** the unmodified base is not already resolved;
3. **gold:** applying the reference patch resolves both test lists.

A case that fails one of these checks is **dropped**, not published. A malformed or unsupported source row is **refused**. Both are recorded, so `factory bench prepare` exits 1 when anything was refused or dropped even though all sound cases were still written. An entirely successful rerun of the same clean invocation exits 0 without rewriting the suite.

Read `$CASES/prepare.json` before spending money:

```bash
uv run python - <<'PY'
import json
import os
from pathlib import Path

path = Path(os.environ["CASES"]) / "prepare.json"
report = json.loads(path.read_text())
print(f"month: {report['month']}")
print(f"month rows: {report['rows']}; prepared cases: {len(report['cases'])}")
print(f"reported image size: {report['image_bytes'] / 1e9:.1f} GB")
print(f"source sha256: {report['source_sha256']}")
for instance, reason in report["refused"].items():
    print(f"REFUSED {instance}: {reason}")
PY

df -h "$WORK"
docker system df
```

The fields mean:

| Field | Meaning |
|---|---|
| `month`, `instances` | The requested month and any explicit instance selection |
| `rows` | Rows in the source whose `created_at` belongs to the month; this is the full-month denominator |
| `cases` | Case ids that passed all checks and were published |
| `refused` | Instance ids (or row numbers) mapped to refusal or `check: template` / `check: base` / `check: gold` reasons |
| `image_bytes` | Sum of Docker's reported sizes for the distinct images of published cases; allow for shared layers and extra evaluation data when relating it to actual disk use |
| `source_sha256` | Identity of the exact source file used |

Every published case is in the suite's `holdout` split. Investigate every refusal or drop and keep it in the result's accounting; do not silently replace bad rows with easier tasks. A Docker or image failure can be transient: fix the cause and rerun the identical command. Previously refused rows are retried, while a clean, unchanged successful preparation short-circuits.

## 4. Dry-run the cells

Preview the exact case × variant × repeat matrix without starting agents or containers:

```bash
factory bench run --cases "$CASES" --flow strict --repeat 1 --dry-run
```

Check that the variant is `strict`, that its models and provider key names are the ones you intended, and that the cell count equals `len(prepare.json["cases"])`. The preview does not call the provider and does not perform Docker preflight, so the earlier `docker info` check still matters. An outside month is holdout data: use this run for measurement, not prompt or flow tuning.

## 5. Run once with `--max-cost`

A non-dry bench requires a dollar cap. This command runs the configured strict flow once on every prepared case, with a **300 USD total run budget**, and records the month in the ledger:

```bash
factory bench run --cases "$CASES" --flow strict --repeat 1 \
  --max-cost 300 --note "SWE-rebench $MONTH"
```

`--max-cost` is the budget for the whole run, not a per-case allowance. Remaining cells become `skipped` after it is exhausted, so a capped run is a partial measurement. Record the run id printed as `bench YYYYMMDD-HHMMSS`; run artifacts live below the factory state's `bench/` directory. Set it now for the following commands:

```bash
export RUN=20261228-120000       # replace with the id your run printed
export PREDICTIONS="$WORK/predictions-$RUN.jsonl"
```

## 6. Read the report

Print the summary and each cell, and save the machine-readable form beside the source export:

```bash
factory bench report "$RUN" --cells
factory bench report "$RUN" --json > "$WORK/report-$RUN.json"
```

For each variant, the SWE-rebench summary gives resolved cells, a case-clustered interval, false passes, regressions, mean cost and minutes per task. For a prepared suite it also prints the month and `resolved / month rows`, followed by refused instances grouped by reason. In JSON these records are under `swe_rebench`; refused and dropped source rows therefore remain visible rather than disappearing from the denominator. Inspect `false_pass`, `regressed`, `skipped` and error cells before interpreting the rate.

## 7. Export and re-grade with SWE-rebench's SWE-bench fork

Export the predictions for the variant you just reported:

```bash
factory bench export "$RUN" --out "$PREDICTIONS" --variant strict
wc -l "$PREDICTIONS"
```

The complete interface is `factory bench export RUN --out FILE [--variant ID]`. `RUN` is a run id, `--out` is required, and `--variant` is required when the run contains more than one variant. Export writes one SWE-bench prediction per prepared SWE-rebench case from repeat 1. Verified cells contribute their `patch.diff`; missing and unverified cells contribute an empty patch. Check that the line count equals the number of prepared cases.

Install [SWE-rebench's SWE-bench fork](https://github.com/SWE-rebench/SWE-bench-fork) in its own environment, record its commit, and run its evaluation harness against the same monthly split:

```bash
git clone https://github.com/SWE-rebench/SWE-bench-fork.git \
  "$WORK/SWE-bench-fork"
uv venv "$WORK/SWE-bench-fork/.venv"
uv pip install --python "$WORK/SWE-bench-fork/.venv/bin/python" \
  -e "$WORK/SWE-bench-fork"
git -C "$WORK/SWE-bench-fork" rev-parse HEAD \
  | tee "$WORK/SWE-bench-fork-commit.txt"

"$WORK/SWE-bench-fork/.venv/bin/python" -m swebench.harness.run_evaluation \
  --dataset_name nebius/SWE-rebench-leaderboard \
  --split "${MONTH/-/_}" \
  --predictions_path "$PREDICTIONS" \
  --max_workers 4 \
  --run_id "factory-$RUN"
```

Keep Docker running and leave disk room for the harness. Read the resolved count and report location printed by the harness, and retain its report and logs with `$WORK/report-$RUN.json`. This re-grade executes the exported patches with the external harness; it is not a rerun of the agents. Differences from the factory report should be investigated in the test logs, parser/harness versions, image ids and exported empty patches rather than averaged away.

## 8. Remove the month's images

After preserving the reports and logs, derive the image list from the exact source month and remove only those images. The inspection guard skips an image that preparation never pulled:

```bash
uv run python - <<'PY' | sort -u > "$WORK/images.txt"
import json
import os

with open(os.environ["SOURCE"], encoding="utf-8") as source:
    for line in source:
        if not line.strip():
            continue
        row = json.loads(line)
        if str(row.get("created_at", "")).startswith(os.environ["MONTH"]):
            image = row.get("docker_image")
            if image:
                print(image)
PY

while IFS= read -r image; do
  if docker image inspect "$image" >/dev/null 2>&1; then
    docker image rm "$image"
  fi
done < "$WORK/images.txt"
```

Do not use a broad system cleanup: another month or project may share this Docker host. If Docker says an image is still used by an evaluation container, inspect and remove that finished container first, then rerun the loop. The external harness may also create derived evaluation images; identify those by its run id before removing them.

## 9. What the number can and can't be compared with

A result **can be compared** with another factory run when both use the same source SHA, prepared case set, model and flow, repeat convention, budget policy and external-harness version. The external re-grade of the same export checks the factory's grading path. A published SWE-rebench score for the same month is useful context when its denominator, repeat aggregation and submission protocol are stated explicitly: the tasks and resolution rule are shared.

It is **not comparable** as a controlled head-to-head score merely because two percentages both say “resolved”. The public leaderboard evaluates its own fixed agent scaffold and may aggregate repeated runs; this number measures the factory's multi-step pipeline, its models and its verification policy. Do not put it beside another month, SWE-bench Verified, SWE-bench Pro, a different case subset, or a multi-repeat factory rate without naming those differences.

The denominator needs special care:

- The factory's prepared-cell rate uses planned prepared cases, including cells skipped by the budget. Its additional month rate uses `prepare.json.rows`, so refused and dropped rows stay in the denominator as unresolved.
- The export contains only prepared cases and only repeat 1. Refused and dropped rows have no prediction; an external rate over the export therefore has a smaller denominator than the full source month. Empty patches for skipped or unverified cells score as unresolved.
- A run that reached its budget, or a suite with refusals or drops, must be reported with those counts beside the rate. It is not a clean full-month leaderboard submission.

Report the month, source SHA, prepared/refused/dropped/skipped counts, repeat, budget, factory version and fork commit alongside every percentage. Use the interval and raw counts, not a lone rounded number, when deciding whether two runs differ.
