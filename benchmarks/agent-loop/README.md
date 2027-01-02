# Agent-loop historical benchmark cases

These three native cases replay the reference tasks named by
`docs/plans/agent-loop-perf.md`. They are local fixtures for `factory bench
--cases`; they do not mine tasks, fetch datasets, call models, or depend on the
five shipped development fixtures.

| Historical task | Native case / contract | Base | Reference |
| --- | --- | --- | --- |
| `pr-descriptions-t01` | `loop-prbody` / `loop-prbody-t01` | `15df83c` | `33e7a89` |
| `loop-pytest-t01` | `loop-pytest` / `loop-pytest-t01` | `d2e5876` | `d010ab8` |
| `loop-spec-t01` | `loop-spec` / `loop-spec-t01` | `57e5ad2` | `23ec03a` |

Each reference is the first-parent child of its pinned base. `manifest.yaml`
records full commit IDs, the selected source paths and the SHA-256 of the
held-out files. `repo/` is exactly the selected base tree. `solution/` is
exactly the selected first-parent diff, excluding historical session logs;
`wrong/` is a separate plausible implementation used only for rejection
checks. Materialization creates a fresh one-commit repository, so no reference
or future commit is reachable from the agent's history. Empty sandbox binds
also keep the evaluator checkout, sibling solutions and held-out checks out of
the cell.

## Offline export

From a **full local clone** that already contains the six pinned commits:

```sh
uv run --offline python benchmarks/agent-loop/export.py . \
  benchmarks/agent-loop/cases /tmp/agent-loop-cases
uv run --offline factory bench cases --cases /tmp/agent-loop-cases
```

The destination must be empty. Export checks every required commit before
writing and names a missing object rather than attempting a fetch. The selected
project and contract checks use Python's standard library and recorded local
files only, so no package installation, dependency cache, network or model is
needed. A case that declares a locked offline dependency source is rejected by
preflight with its missing path before agent construction.

To regenerate the checked-in `repo/` and `solution/` overlays without placing
them in a temporary worktree, export to a temporary directory and compare the
complete case trees. The exporter does not mutate the source suite.
