# external-evals-t05 — 2026-12-28

## What changed

- Added the end-to-end SWE-rebench runbook: benchmark rationale, x86_64/Docker host and disk setup, monthly JSONL export, preparation and `prepare.json`, dry run, capped strict run, reports, prediction export, external re-grade, targeted image cleanup and comparability limits.
- Documented `swe-rebench` cases, template/base/gold checks, SWE-bench grading and Docker execution in the architecture and reference. Added all prepare/export options, `swe_rebench`, `sandbox.image` / `sandbox.mount`, and preparation/Docker troubleshooting.
- Marked NEXT item 21 done and added the monthly prepare/run/report/export workflow to the factory-ops skill, mirrored into `.claude/skills`.
- Review follow-up corrected the optional Docker mount semantics and noted that the first t06 measurement remains manual.

## Files

- `docs/swe-rebench.md`
- `docs/architecture.md`
- `docs/reference.md`
- `NEXT.md`
- `factory/templates/skills/factory-ops/SKILL.md`
- `.claude/skills/factory-ops/SKILL.md`
- `tests/test_swe_rebench_docs.py` (acceptance test supplied by the test step)
- `tests/_sim_external_evals_t05_docs.py` (test-step artifact retained unchanged because its lines are locked)
- `docs/sessions/2026-12-28-external-evals-t05.md`

## Commands run

- `uv run pytest -q tests/test_swe_rebench_docs.py tests/test_templates.py` — initial run: 70 passed, 1 failed because this session file had not yet been created.
- `uv run pytest -q tests/test_swe_rebench_docs.py::test_the_runbook_names_every_prepare_and_export_option tests/test_swe_rebench_docs.py::test_the_reference_names_the_docker_sandbox_keys` — passed (2 tests).
- `uv run pytest -q tests/test_templates.py` — passed (63 tests).
- `grep -q 'docs/swe-rebench.md' NEXT.md` — exit 0.
- `uv run pytest -q tests/test_swe_rebench_docs.py` — passed (8 tests).
- `git diff --check` — exit 0.
- `uv run pytest -q` — passed (1149 tests in 714.22s).

## Review follow-up verification

- Docker mount/default and NEXT.md review assertions — passed.
- The two contract-named documentation tests — passed (2 tests).
- `uv run pytest -q tests/test_templates.py` — passed (63 tests).
- `grep -q 'docs/swe-rebench.md' NEXT.md` — exit 0.
- `git diff --exit-code -- tests/test_swe_rebench_docs.py tests/_sim_external_evals_t05_docs.py` — exit 0; both locked files are unchanged.
- `uv run pytest -q` — passed (1149 tests in 701.22s).
