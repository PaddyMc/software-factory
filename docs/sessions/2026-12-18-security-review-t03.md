# Session: security-review-t03 — opt-in guarded-paths gate

## What changed

- Added the default guarded globs for CI, factory configuration, and agent skills, followed by configured guidance files, lockfile names at any depth, and `security.guarded_paths` globs.
- Added contract-name matching for exact paths and directory prefixes ending in `/`, limited to the goal, spec references, and acceptance criteria.
- Added the opt-in `guarded_paths` gate directly after `secrets`. It reads changed paths with rename detection disabled, fails unnamed guarded changes with their matching glob and human-plan remediation, and reports named or absent guarded changes on success.
- Left behavior without `security:` unchanged and did not modify the locked acceptance tests.

## Files changed

- `factory/gates.py`
- `factory/security.py`
- `docs/sessions/2026-12-18-security-review-t03.md` (new)

## Commands run

- `uv run pytest -q tests/test_security_gates.py::test_guarded_globs_are_the_defaults_guidance_lockfiles_and_config tests/test_security_gates.py::test_an_unnamed_guarded_change_fails_the_gate tests/test_security_gates.py::test_a_guarded_change_the_contract_names_passes tests/test_security_gates.py::test_a_directory_prefix_names_the_files_under_it tests/test_security_gates.py::test_non_goals_and_verification_do_not_name_a_path tests/test_security_gates.py::test_a_guarded_file_deleted_or_renamed_away_counts` — exit 0, **6 passed**.
- `uv run pytest -q tests/test_security_gates.py tests/test_gates.py` — exit 0, **26 passed**.
- `uv run pytest -q` — exit 0, **1023 passed**.
- `git diff --check && python3 -m py_compile factory/gates.py factory/security.py` — exit 0.
