# agent-loop-perf-t04 review fixes — 2026-12-16

## What changed

- Corrected the baseline exporter command in `docs/agent-loop-perf.md` to use its three
  positional arguments, and clarified that it validates the held-out digest rather than
  executing hidden tests.
- Removed the unused `agents` import and dead `_git` helper from the evaluation runner.
- Recorded each arm's own `pyproject.toml` project version in `run.factory` and its variant
  fingerprint, with the installed driver version used only by fixture-only checkouts.
- Made unexpected exceptions print a concise error and return exit `2`, so a crash cannot be
  confused with the exit `1` regression verdict. Python 3.10 uses the already locked `tomli`
  compatibility package for TOML parsing.
- Kept the December 15 implementation log unchanged and added this entry for the review round.

## Files

- `benchmarks/agent-loop/run.py`
- `docs/agent-loop-perf.md`
- `docs/sessions/2026-12-16-agent-loop-perf-t04.md` (new)

## Commands run

- `uv run --offline python3 benchmarks/agent-loop/export.py --out /tmp/agent-loop-cases-doc` —
  exporter exited 2, reproducing the review finding about the invalid option.
- The four-test acceptance command initially exited 1 after the provenance change because
  Python 3.10 has no stdlib `tomllib`; the runner now falls back to locked `tomli`.
- `uv run --offline pytest -q tests/test_loop_perf_run.py::test_preview_resolves_both_real_configurations_without_calls tests/test_loop_perf_run.py::test_run_and_report_use_the_same_recorded_cells tests/test_loop_perf_run.py::test_budget_and_interruption_cannot_turn_green tests/test_loop_perf_run.py::test_schedule_overlap_does_not_start_a_second_run` —
  final run exit 0, 4 passed.
- Unexpected-`OSError` CLI check using `--out /dev/null` — shell check exit 0; runner returned
  the required status 2 without a traceback.
- Direct differing-checkout and current-checkout `_factory_version` check — exit 0.
- `uv run --offline python3 benchmarks/agent-loop/export.py --help` — exit 0, confirmed the
  positional `repo suite destination` interface.
- `uv run pytest -q` — exit 0, 971 passed.

## Review round 3

- Resolved and expanded `--out` before creating run, case or cell paths, so relative and
  `~`-style values remain valid when a bench child changes to its arm checkout. A relative
  output regression check retained all 36 solved cells and all 36 native `cell.json` files.
- Printed the union of baseline and candidate role names, including candidate-only roles.
- Made checkout interruption cleanup cover partially created worktrees and moved both checkout
  calls inside their callers' cleanup regions.
- Corrected the guide's preflight description and documented the driver's exact
  `$FACTORY_HOME/cache/uv` warm-cache seed location.

### Additional commands run

- Relative `--out rel-results` fixture-window check — final exit 0, 36 solved cells and 36
  preserved native `cell.json` files. Two initial ad hoc harness invocations exited 1 before
  starting the runner because their own import path/`tempfile` setup was incomplete.
- Candidate-only role output and interrupted-checkout cleanup check — final exit 0.
- `uv run --offline pytest -q tests/test_loop_perf_run.py::test_preview_resolves_both_real_configurations_without_calls tests/test_loop_perf_run.py::test_run_and_report_use_the_same_recorded_cells tests/test_loop_perf_run.py::test_budget_and_interruption_cannot_turn_green tests/test_loop_perf_run.py::test_schedule_overlap_does_not_start_a_second_run` —
  exit 0, 4 passed.
- `uv run pytest -q` — exit 0, 971 passed.
