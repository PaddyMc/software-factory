"""Scratch (deleted after use): prove the tag-gate-t05 acceptance test passes on a faithful rendering
of the plan's design, by building a fake repo tree and running the test against it.

Run against today's docs it simulates the task; run again once the task is done, the shipped docs
already describe the gate and the tree it builds is the docs as they are."""
import importlib.util
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("tt", REPO / "tests" / "test_templates.py")
tt = importlib.util.module_from_spec(spec)
sys.modules["tt"] = tt
spec.loader.exec_module(tt)


def once(text, marker, addition, guard, label):
    """Put `addition` where `marker` is, unless the docs already say it (`guard`)."""
    if guard in text:
        print(f"{label}: already in the docs")
        return text
    assert marker in text, label
    assert addition in text.replace(marker, addition, 1), label
    print(f"{label}: simulated")
    return text.replace(marker, addition, 1)


tmp = Path(tempfile.mkdtemp())
(tmp / "docs" / "sessions").mkdir(parents=True)
(tmp / "factory" / "templates" / "skills" / "factory-ops").mkdir(parents=True)
(tmp / ".claude" / "skills" / "factory-ops").mkdir(parents=True)

# ------------------------------------------------------------------------- README.md
run_section = """## Run the tag gate

Before you tag a release, check that the factory can still build working software with real models.
The **tag gate** ships a small notes project - a three-task plan: a REST backend in the Python
standard library, a plain-JavaScript frontend, and a task that serves the frontend from the backend -
and takes it through a whole release in a disposable directory: `factory sync`, `factory run`,
`factory land` (the real lander), `factory promote`, then the gate merges the promotion PR and runs
hidden checks on `main` that the agents never see.

A run needs the configured models' key (`OPENROUTER_API_KEY` on this repository), plus `git`,
`python3`, `bwrap` and `node`:

```sh
export OPENROUTER_API_KEY=...
uv run --locked factory tag-gate
```

It stops at a spend cap of **$10** by default: raise or lower it with `--max-cost USD`, and
`--timeout` bounds the whole run (90 minutes by default). `--dry-run` materializes and validates the
project and lists the run without calling a model. Everything the run produced stays in its run
directory (`--out DIR`, by default `$FACTORY_HOME/tag-gate/<UTC timestamp>`): `summary.md` and
`summary.json` record the result, each task's builds and cost and the failed step, and `logs/` holds
every step's output.

On GitHub the same gate runs on every push to main and by hand on any branch:

```sh
gh workflow run tag-gate.yml --ref dev -f max_cost=10
```

The job summary repeats `summary.md` and the `tag-gate` artifact carries the whole run directory.
When the gate fails, read the failed step in the summary, fix the trunk and start it again.

Release in this order: merge the promotion PR into `main`, wait for the `tag gate` check to pass on
main's head, then tag that commit and push the tag. If the tag was pushed before the gate passed,
re-run the release workflow once `tag gate` is green. The live smoke differs: it is started by hand
on one bench case and never lands or promotes.

"""
readme = (REPO / "README.md").read_text()
readme = once(readme, "\n## Where things live\n", run_section + "## Where things live\n",
              "## Run the tag gate", "the README's `Run the tag gate` section")
(tmp / "README.md").write_text(readme)

# ------------------------------------------------------------------ docs/reference.md
gate_row = ("| `factory tag-gate [--max-cost USD] [--out DIR] [--model SPEC] "
            "[--timeout MINUTES] [--dry-run] [--no-sandbox]` | Build, land and score the shipped "
            "notes project in a disposable run directory: `factory sync`, `factory run`, "
            "`factory land`, `factory promote`, the promotion merge and the hidden checks, with the "
            "configured models. `--max-cost` (default $10) caps the whole board's spend and "
            "`--timeout` (default 90 minutes) the whole run; `--dry-run` materializes and lists the "
            "run without calling a model; the summary and logs stay in the run directory |\n")
ref = (REPO / "docs" / "reference.md").read_text()
ref = once(ref, "\n| `factory stop TARGET", "\n" + gate_row + "| `factory stop TARGET",
           "`factory tag-gate", "the reference's `factory tag-gate` row")
(tmp / "docs" / "reference.md").write_text(ref)

# -------------------------------------------------------------- docs/architecture.md
gate_section = """## The tag gate

`factory tag-gate` checks that a release still works end to end with real models. It materializes
the shipped notes project - three tasks: a REST backend, a plain-JavaScript frontend and a task that
serves it - into a run directory (default `$FACTORY_HOME/tag-gate/<UTC timestamp>`, or `--out DIR`),
which holds a bare `origin.git`, a checkout of the project on the trunk, the run's own
`$FACTORY_HOME` board, and everything the run writes: `summary.md`, `summary.json` and `logs/`.

The factory's GitHub calls go to a stand-in: a shipped `gh` that answers the same commands and API
paths as the real one, reading PRs, commits, merges and checks from the run's own origin instead of
GitHub. A call it does not know exits 2 and is recorded in the summary, so a new `gh` call in the
factory fails the gate before it reaches a release.

The gate runs the real commands, one child process per step: `factory sync`, `factory run`,
`factory land` (repeating passes until the trunk has every PR), `factory promote`, then the gate
merges the promotion PR with a merge commit, and finally the hidden checks run on the origin's
`main`, in the sandbox, from files the agents never saw.

A watcher sums the board's spend every few seconds: past `--max-cost` (default $10) the run stops
and the summary's failed step is `over_budget`; past `--timeout` (default 90 minutes) it is
`timed_out`. The gate passes only when every step succeeds and every hidden check passes; the
summary names the failed step and each task's builds and cost.

On GitHub, `tag-gate.yml` runs the same command on every push to main. `release.yml` publishes a
`v*` tag only when its commit has a passing `tag gate` check run: merge the promotion PR, wait for
the gate, then tag.

"""
arch = (REPO / "docs" / "architecture.md").read_text()
arch = once(arch, "\n## Gates\n", gate_section + "## Gates\n", "## The tag gate",
            "the architecture's `## The tag gate` section")
(tmp / "docs" / "architecture.md").write_text(arch)

# ----------------------------------------------- the factory-ops skill, template and copy
answers = ("| Run the tag gate / Check a release before tagging | Export the configured models' key "
           "(`OPENROUTER_API_KEY` here), then the user runs `factory tag-gate` (default cap $10, "
           "`--max-cost USD` to change it, `--dry-run` to list the run without spending). On GitHub: "
           "`gh workflow run tag-gate.yml --ref dev`, optionally `-f max_cost=...`. It spends real "
           "money, so give the user the command rather than running it yourself |\n"
           "| The tag gate failed / A release waits for the tag gate | Read the run directory's "
           "`summary.md`: it names the failed step and each task's builds and cost, and `logs/` "
           "holds each step's output. `over_budget` and `timed_out` mean the cap or the timeout "
           "stopped the run; a sound release can fail on a bad draw, so fix the trunk and re-run. "
           "When `release.yml` fails because the tagged commit has no passing `tag gate` check, "
           "start the gate on the trunk, wait for it to pass and re-run the release workflow |\n")
skill = (REPO / "factory" / "templates" / "skills" / "factory-ops" / "SKILL.md").read_text()
skill = once(skill, "\n| Clean the board, start again |", "\n" + answers + "| Clean the board, start again |",
             "tag gate", "the factory-ops answers")
for path in (tmp / "factory" / "templates" / "skills" / "factory-ops" / "SKILL.md",
             tmp / ".claude" / "skills" / "factory-ops" / "SKILL.md"):
    path.write_text(skill)

# ------------------------------------------------------------------------- NEXT.md
done_row = ("| ✓ | Nothing checks a release end to end with real models before it is tagged. Done: "
            "[The tag gate](docs/architecture.md#the-tag-gate) takes the shipped notes project "
            "through a whole release with the configured models and hidden checks, and gates the "
            "tag | — | — |")
plan_para = ("**Plan.** [docs/plans/tag-gate.md](docs/plans/tag-gate.md) (planned 2026-12-14, tasks "
             "`tag-gate-t01`…`t06`; t01 and t02 are ready now):")
done_para = ("**Done.** [The tag gate](docs/architecture.md#the-tag-gate) builds and lands the shipped "
             "notes project with the configured models, runs hidden checks on `main`, and gates the "
             "tag; [docs/plans/tag-gate.md](docs/plans/tag-gate.md) (planned 2026-12-14, tasks "
             "`tag-gate-t01`…`t06`) shipped it:\n\n" + plan_para)
nxt = (REPO / "NEXT.md").read_text()
if "architecture.md#the-tag-gate" in nxt:                       # the done row is already there
    print("NEXT.md's item 31 row: already in the docs")
else:
    nxt = once(nxt, [line for line in nxt.splitlines() if line.startswith("| 31 |")][0] + "\n",
               done_row + "\n", "architecture.md#the-tag-gate", "NEXT.md's item 31 row")
nxt = once(nxt, plan_para, done_para, "**Done.** [The tag gate]", "NEXT.md's item 31 section")
(tmp / "NEXT.md").write_text(nxt)

# ------------------------------------------------------------------ the session log
(tmp / "docs" / "sessions" / "2026-12-29-tag-gate-t05.md").write_text(
    "# tag-gate-t05: the docs describe the tag gate\n\n"
    "- Documented `factory tag-gate` in the README, the reference and the architecture, answered it in\n"
    "  the factory-ops skill, and marked NEXT.md item 31 done.\n")

# -------------------------------------------- the simulated edits changed the intended bytes
for path, needle in (
        (tmp / "README.md", "## Run the tag gate"),
        (tmp / "README.md", "gh workflow run tag-gate.yml --ref dev"),
        (tmp / "docs" / "reference.md", "`factory tag-gate"),
        (tmp / "docs" / "architecture.md", "## The tag gate"),
        (tmp / "factory" / "templates" / "skills" / "factory-ops" / "SKILL.md", "tag gate"),
        (tmp / ".claude" / "skills" / "factory-ops" / "SKILL.md", "tag gate"),
        (tmp / "NEXT.md", "architecture.md#the-tag-gate"),
        (tmp / "docs" / "sessions" / "2026-12-29-tag-gate-t05.md", "tag-gate-t05")):
    assert needle in path.read_text(), f"the simulated edit of {path.name} didn't change its bytes"

# ------------------------------------------------- run the acceptance test against the tree
tt.PACKAGE = tmp / "factory"
tt.test_docs_describe_the_tag_gate()
print("PASS on simulated docs: test_docs_describe_the_tag_gate")
