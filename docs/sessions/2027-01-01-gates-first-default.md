# gates-first is the default flow

## What changed

- `flow:` is `gates-first` (plan → build → gates → review → verify) instead of `strict`. In November, when both ran on this board, a task took a median of 19 minutes and $1.30 under `gates-first` and 57 minutes and $2.25 under `strict` (24 and 27 tasks). The tasks were different ones, so this is evidence, not a controlled comparison.
- Since 2026-12-14 a task under `strict` takes a median of 84 minutes, 28 of them in the test step. 44 of 133 tester runs were discarded, and 22 of 147 builds, in 12 of 74 tasks, ended `RESULT: BLOCKED` because the builder reported a locked test it could not pass. These figures leave out the two by-hand tasks `land-handoffs-t09` and `tag-gate-t06`.
- The build step gains `trim`, `nudge` and `resume`, so a retry continues from the last build. The review gains `trim`. It doesn't use `prove`: a proving review records a finding without a failing command as `APPROVE (unproven)`, and now that the builder writes the tests, a weak one has to count.
- `strict` stays in the config. A plan that needs independently written tests can use `plan_flows: {PLAN: strict}`. `flow-tuning-t06` is still the controlled comparison of the flows.

## Files

- `.factory/config.yaml`, `tests/test_flows.py`
- `docs/sessions/2027-01-01-gates-first-default.md`

## Commands run

- The new flow end to end with a scripted model whose first review asks for changes: plan, build, gates, review `CHANGES`, build, gates, review `APPROVE`, verify, `pr_open`.
- `uv run pytest -q tests/test_flows.py tests/test_config.py tests/test_templates.py tests/test_loop_perf_cases.py`: 139 passed.
