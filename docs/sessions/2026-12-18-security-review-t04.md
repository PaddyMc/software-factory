# Session: security-review-t04 — security reviewer agent and findings verdict

## What changed

- Shipped the `security` role prompt with the security review checklist, exploitability guidance, model, and step limit; enabled prompt overrides and role-specific model and step-limit configuration.
- Added generated Security rules and an optional main-checkout threat-model block to security-step system prompts, including guarded globs, prompt-version coverage, and the 8000-character threat-model cap.
- Added the security step's read-only and `git_diff` toolkit, exact task message, guarded-path summary, and factory-computed `Output.verdict` without review-verdict re-asks.
- Added structured finding parsing, including unrated malformed numbered lines, and the threshold-based verdict and run outcomes. Only critical or high findings with high confidence and a non-empty exploit block.
- Added the shared fake model's SECURITY script without changing its other role scripts. The locked acceptance tests were not modified.

## Files changed

- `factory/agents.py`
- `factory/config.py`
- `factory/prompts/security.md` (new)
- `factory/security.py`
- `tests/fake_model.py`
- `docs/sessions/2026-12-18-security-review-t04.md` (new)

## Commands run

- `uv run pytest -q tests/test_security_review.py::test_the_security_prompt_ships_and_can_be_overridden tests/test_security_review.py::test_security_rules_and_the_threat_model_join_the_system_prompt tests/test_security_review.py::test_a_long_threat_model_is_cut_and_says_so tests/test_security_review.py::test_the_security_step_reads_and_diffs_but_cannot_write_or_run tests/test_security_review.py::test_guarded_paths_in_the_change_are_listed_in_the_task_message tests/test_security_review.py::test_findings_are_parsed_with_severity_confidence_and_exploit tests/test_security_review.py::test_only_confident_high_findings_with_an_exploit_block tests/test_security_review.py::test_a_report_without_findings_counts_as_changes_unparsed tests/test_security_review.py::test_a_verdict_line_is_ignored` — exit 0, **21 passed**.
- `uv run pytest -q tests/test_flows.py tests/test_agent_loop.py tests/test_prompt_versions.py tests/test_config.py tests/test_templates.py` — exit 0, **131 passed**.
- `git diff --check && git status --short && git diff --stat && python3 -m py_compile factory/agents.py factory/config.py factory/security.py tests/fake_model.py` — exit 0.
- `uv run pytest -q` — exit 0, **1045 passed**.
