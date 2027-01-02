# Session: security-review-t02 — opt-in secrets gate

## What changed

- Added `SecurityConfig` and strict parsing/validation for the optional `security:` mapping, including path globs and the repository-relative threat model. The effective configuration now prints these settings through the existing `factory config` command.
- Added high-precision credential patterns and a unified-diff scanner that examines added lines only, tracks new-file line numbers, and skips binary files.
- Added the opt-in `secrets` gate after `plan_untouched` or `acceptance_untouched`. It reports safe locations and pattern names, caps locations at 20, counts allowed-path matches without failing them, and never includes the matched credential in its detail.
- Left behavior without `security:` unchanged and did not modify the locked acceptance tests.

## Files changed

- `factory/config.py`
- `factory/gates.py`
- `factory/security.py` (new)
- `docs/sessions/2026-12-16-security-review-t02.md` (new)

## Commands run

- `uv run pytest -q tests/test_security_gates.py::test_security_config_parses_and_rejects_unknown_keys tests/test_security_gates.py::test_secrets_gate_fails_on_an_added_key_and_does_not_repeat_it tests/test_security_gates.py::test_secrets_gate_reports_the_new_files_line_numbers tests/test_security_gates.py::test_allow_secrets_paths_are_counted_not_failed tests/test_security_gates.py::test_without_security_there_is_no_secrets_gate tests/test_security_gates.py::test_no_tracked_file_holds_a_literal_secret` — exit 0, **6 passed**.
- `uv run pytest -q tests/test_gates.py tests/test_config.py` — exit 0, **37 passed**.
- `uv run pytest -q` — exit 0, **987 passed**.
- `git diff --check` and `python3 -m py_compile factory/config.py factory/gates.py factory/security.py` — exit 0.
