"""Scratch for external-evals-t05: prove the acceptance tests pass on a faithful rendering of the
plan's design, by building a fake repo tree and running the tests against it.

Run against today's docs it simulates the task; run again once the task is done, the runbook and
session log are copied from the shipped docs and every inserted marker is already there, so the
tree it builds is the shipped docs as they are."""
import importlib.util
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("t05docs", REPO / "tests" / "test_swe_rebench_docs.py")
t05 = importlib.util.module_from_spec(spec)
sys.modules["t05docs"] = t05
spec.loader.exec_module(t05)


def once(text, old, new, label):
    """Replace the first occurrence of `old`, or report that the docs already cover it."""
    if old not in text:
        print(f"{label}: marker gone, the docs already describe the SWE-rebench month")
        return text
    assert new in text.replace(old, new, 1), label
    print(f"{label}: simulated")
    return text.replace(old, new, 1)


def add(text, marker, insert, anchor, label):
    """Put `insert` before `anchor`, unless `marker` — a word of `insert` — is already in the text."""
    if marker in text:
        print(f"{label}: already covered")
        return text
    assert anchor in text, f"{label}: no {anchor!r} anchor"
    out = text.replace(anchor, insert + anchor, 1)
    assert marker in out, label
    print(f"{label}: simulated")
    return out


tmp = Path(tempfile.mkdtemp())
(tmp / "docs" / "sessions").mkdir(parents=True)
(tmp / "factory" / "templates" / "skills" / "factory-ops").mkdir(parents=True)
(tmp / ".claude" / "skills" / "factory-ops").mkdir(parents=True)

# ------------------------------------------------------------------ docs/swe-rebench.md
runbook = """# SWE-rebench

SWE-rebench measures whether an agent's patch resolves a real GitHub issue: every month its
collector gathers fresh Python issues and PRs, and the [leaderboard](https://swe-rebench.com)
scores bare models on the same months. It was chosen because the newest month postdates every
model's training data, so the tasks can't be contaminated; every task ships a prebuilt public
image, so a run needs no setup; and Python is where the factory works.

This runbook takes a host from empty to a re-graded run of one month, 2026-03.

## The host it needs

An x86_64 Linux host with Docker. A month of images is roughly 300 GB of disk: check `df -h
/var/lib/docker` before preparing. The sandbox refuses to pull images itself, so a month's images
are pulled by hand (below).

## Export one month of the leaderboard

With the `datasets` library, export the month to JSONL:

```python
from datasets import load_dataset
load_dataset("nebius/SWE-rebench-leaderboard", split="2026_03").to_json("2026-03.jsonl")
```

## Prepare the month

```bash
factory bench prepare --source 2026-03.jsonl --month 2026-03 \
    --out ~/.factory/bench/suites/rebench-2026-03
```

Prepare writes one case per usable instance and a `prepare.json` beside them. Read prepare.json
before running: it lists every refused row with its reason and every dropped case, plus the
month's totals. `--instances ID` (repeatable) prepares exactly that instance.

## A dry run

```bash
factory bench run --dry-run
```

prints every variant, key and cell it would run, and runs nothing.

## The run

```bash
factory bench run --max-cost 300
```

runs every case in its own Docker container of its task's image; the cost cap ends the run when
it is reached.

## Report

```bash
factory bench report
```

ends with a line like `swe-rebench · strict resolved 31/104 (30%) · refused 6 · dropped 3`;
`--cells` adds every cell.

## Export, and re-grade with SWE-rebench's SWE-bench fork

```bash
factory bench export RUN --out predictions.jsonl --variant strict
```

writes the SWE-bench predictions file of a finished run. Re-grade it with SWE-rebench's fork of
SWE-bench, [SWE-rebench/SWE-bench-fork](https://github.com/SWE-rebench/SWE-bench-fork), which
grades a prediction `resolved` only when every fail-to-pass and pass-to-pass test passes.

## Removing the month's images

When the month is done, free the disk:

```bash
docker rmi $(docker images --filter=reference='swerebench/*' --quiet)
```

## What the number can and can't be compared with

The rate can be compared in method with the leaderboard's bare-model cells on the same month —
same images, same grading. It can't be compared cell for cell with the leaderboard (the factory
runs an agent flow, not a bare model), nor with SWE-bench Verified, nor with another month: every
month is a different set of tasks.
"""
real_runbook = REPO / "docs" / "swe-rebench.md"
if real_runbook.is_file():
    shutil.copy(real_runbook, tmp / "docs" / "swe-rebench.md")
    print("the runbook: shipped, copied")
else:
    (tmp / "docs" / "swe-rebench.md").write_text(runbook)
    print("the runbook: simulated")

# ------------------------------------------------------------------ docs/reference.md
ref = (REPO / "docs" / "reference.md").read_text()
ref = add(ref, "`sandbox.image`",
          "| `sandbox.image` | — | For a case that runs in Docker: the image its container runs. "
          "The sandbox never pulls an image, so run `docker pull` on it by hand — a swe-rebench "
          "month's images are pulled before the run |\n"
          "| `sandbox.mount` | — | Where the task's worktree is mounted inside the Docker "
          "container; swe-rebench tasks expect it at `/testbed` |\n",
          "| `sandbox.hide` |", "the sandbox key rows")
ref = add(ref, "`factory bench prepare --source",
          "| `factory bench prepare --source FILE --month YYYY-MM --out DIR [--instances ID]…` | "
          "Build the suite for one month of SWE-rebench from a JSONL export of "
          "`nebius/SWE-rebench-leaderboard`, filtered on `--month`; `--instances ID` (repeatable) "
          "prepares exactly that instance. Writes the cases and a `prepare.json` listing every "
          "refused row and dropped case |\n"
          "| `factory bench export RUN --out FILE [--variant ID]` | Write the SWE-bench "
          "predictions file of a finished run's variant, for re-grading with SWE-rebench's "
          "SWE-bench fork; see [SWE-rebench](swe-rebench.md) |\n",
          "| `factory bench list` |", "the prepare and export rows")
ref = once(ref, "| `kind` | One of `feature`, `bugfix`, `multi-file`, `refactor`, `algorithm`, "
                "**`replay`** or **`impossible`** |",
           "| `kind` | One of `feature`, `bugfix`, `multi-file`, `refactor`, `algorithm`, "
           "**`replay`**, **`impossible`** or **`swe-rebench`** |", "the kind row")
ref = add(ref, "`swe_rebench`",
          "| `swe_rebench` | The instance a `swe-rebench` case was prepared from: `instance_id`, "
          "the image, the task and test patches, and its fail-to-pass and pass-to-pass test "
          "lists |\n",
          "| `pass_to_pass` | Commands run after hidden grading", "the swe_rebench key row")
ref = add(ref, "Docker daemon",
          "| `Docker image '…' is not present locally; run docker pull … first` | The sandbox "
          "never pulls an image. Pull it by hand, then rerun; a swe-rebench month's images are "
          "listed by `factory bench cases` |\n"
          "| `Docker daemon is unreachable: …` | The Docker daemon isn't running, or the docker "
          "command is missing. Start it, check `docker info`, then rerun |\n"
          "| `INSTANCE: refused: …` | A dataset row `factory bench prepare` refused; the reason "
          "is in the message and in the suite's `prepare.json`. Unusable rows are skipped, not "
          "retried |\n"
          "| `INSTANCE: dropped: check: gold` | A case the checks dropped — its gold patch didn't "
          "resolve. The case is left out of the suite, and the reason is in `prepare.json` |\n",
          "| `… which the factory refuses; run it by hand` |", "the troubleshooting rows")
(tmp / "docs" / "reference.md").write_text(ref)

# ------------------------------------------------------------------ docs/architecture.md
arch = (REPO / "docs" / "architecture.md").read_text()
arch = add(arch, "`swe-rebench`",
           "- **`swe-rebench`:** `factory bench prepare` builds it from one month of the "
           "`nebius/SWE-rebench-leaderboard` dataset. The case runs in a Docker container of the "
           "task's own prebuilt image — the sandbox's `sandbox.image` key names it, "
           "`sandbox.mount` is where the worktree is mounted inside it, and the sandbox never "
           "pulls an image, so a month's images are pulled by hand. Its cell is graded as "
           "SWE-bench grades: the test patch's files are laid over the candidate, the task's test "
           "command runs, and the cell is `resolved` only when every fail-to-pass and "
           "pass-to-pass test passes. The template, base and gold checks drop a case whose gold "
           "patch doesn't resolve, so a suite holds only cases a patch can win. The runbook for a "
           "month is [SWE-rebench](swe-rebench.md).\n",
           "It may have empty `hidden` and no reference solution, but must declare `protected` "
           "paths.\n", "the architecture's swe-rebench bullet")
(tmp / "docs" / "architecture.md").write_text(arch)

# ------------------------------------------------------------------------- NEXT.md
nxt = (REPO / "NEXT.md").read_text()
nxt = once(nxt, "| 21 | Nothing measures the factory against an outside benchmark, and the "
                "SWE-bench Verified target is retired. Planned: "
                "[external-evals](docs/plans/external-evals.md) | medium | 19 |",
           "| ✓ | 21. Nothing measures the factory against an outside benchmark. Done: measured "
           "on SWE-rebench — [the runbook](docs/swe-rebench.md) | — | — |",
           "NEXT.md's item 21 row")
(tmp / "NEXT.md").write_text(nxt)

# ---------------------------------------------------------------- the factory-ops skill
skill = (REPO / "factory" / "templates" / "skills" / "factory-ops" / "SKILL.md").read_text()
skill = add(skill, "SWE-rebench month",
            "| Prepare and run a SWE-rebench month | `factory bench prepare --source MONTH.jsonl "
            "--month YYYY-MM --out DIR` builds the suite — read its `prepare.json` for refused "
            "rows and dropped cases — then `factory bench run --max-cost USD` runs it, "
            "`factory bench report` reads it and `factory bench export RUN --out FILE` writes the "
            "predictions for re-grading. The month's Docker images are pulled by hand. See "
            "`docs/swe-rebench.md` |\n",
            "| Compare flows or models |", "the factory-ops answer")
for path in (tmp / "factory" / "templates" / "skills" / "factory-ops" / "SKILL.md",
             tmp / ".claude" / "skills" / "factory-ops" / "SKILL.md"):
    path.write_text(skill)

# ------------------------------------------------------------------ the session log
real_log = sorted((REPO / "docs" / "sessions").glob("*-external-evals-t05.md"))
if real_log:
    shutil.copy(real_log[0], tmp / "docs" / "sessions" / real_log[0].name)
    session_log = tmp / "docs" / "sessions" / real_log[0].name
    print(f"the session log: shipped, copied ({real_log[0].name})")
else:
    session_log = tmp / "docs" / "sessions" / "2026-12-28-external-evals-t05.md"
    session_log.write_text(
        "# external-evals-t05: the SWE-rebench docs\n\n"
        "- Wrote docs/swe-rebench.md, the swe-rebench parts of the architecture and reference, "
        "marked NEXT.md item 21 done and extended the factory-ops skill.\n")
    print("the session log: simulated")

# -------------------------------------------- the simulated edits changed the intended bytes
for path, needle in (
        (tmp / "docs" / "swe-rebench.md", "--instances"),
        (tmp / "docs" / "swe-rebench.md", "prepare.json"),
        (tmp / "docs" / "swe-rebench.md", "nebius/SWE-rebench-leaderboard"),
        (tmp / "docs" / "reference.md", "`sandbox.image`"),
        (tmp / "docs" / "reference.md", "`sandbox.mount`"),
        (tmp / "docs" / "reference.md", "`factory bench prepare --source"),
        (tmp / "docs" / "reference.md", "`factory bench export RUN"),
        (tmp / "docs" / "reference.md", "`swe_rebench`"),
        (tmp / "docs" / "reference.md", "Docker daemon"),
        (tmp / "docs" / "architecture.md", "`swe-rebench`"),
        (tmp / "docs" / "architecture.md", "swe-rebench.md"),
        (tmp / "NEXT.md", "| ✓ |"),
        (tmp / "NEXT.md", "docs/swe-rebench.md"),
        (tmp / "factory" / "templates" / "skills" / "factory-ops" / "SKILL.md",
         "factory bench prepare"),
        (tmp / ".claude" / "skills" / "factory-ops" / "SKILL.md", "factory bench prepare"),
        (session_log, "external-evals-t05")):
    assert needle in path.read_text(), f"the simulated edit of {path.name} didn't reach {needle!r}"

# ------------------------------------------------------------------ run the tests on the tree
t05.REPO = tmp
t05.PACKAGE = tmp / "factory"
monkeypatch = pytest.MonkeyPatch()
try:
    t05.test_the_runbook_names_every_prepare_and_export_option(monkeypatch)
    print("PASS on simulated docs: test_the_runbook_names_every_prepare_and_export_option")
    t05.test_the_reference_names_the_docker_sandbox_keys()
    print("PASS on simulated docs: test_the_reference_names_the_docker_sandbox_keys")
    t05.test_the_runbook_covers_the_month_in_order()
    print("PASS on simulated docs: test_the_runbook_covers_the_month_in_order")
    t05.test_the_architecture_describes_swe_rebench_cases()
    print("PASS on simulated docs: test_the_architecture_describes_swe_rebench_cases")
    t05.test_the_reference_documents_the_swe_rebench_month(monkeypatch)
    print("PASS on simulated docs: test_the_reference_documents_the_swe_rebench_month")
finally:
    monkeypatch.undo()
t05.test_next_marks_item_21_done()
print("PASS on simulated docs: test_next_marks_item_21_done")
t05.test_the_factory_ops_skill_covers_a_swe_rebench_month()
print("PASS on simulated docs: test_the_factory_ops_skill_covers_a_swe_rebench_month")
t05.test_the_session_log_has_an_entry_for_this_task()
print("PASS on simulated docs: test_the_session_log_has_an_entry_for_this_task")
