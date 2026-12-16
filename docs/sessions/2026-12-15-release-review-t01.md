## [23:33] release-review-t01: add the read-only releaser role

- Added the shipped `factory/prompts/releaser.md` prompt with its model and step-limit defaults, release-wide review checklist, release-notes/findings report format, and PROMOTE/HOLD verdict.
- Registered `release`/`releaser` with agent prompts, configuration, and reserved flow names. Added release-verdict and release-notes parsers, model/frontmatter overrides, and prompt aliases.
- Added read-only release steps that diff against `ctx.base_sha`, require no task contract or gate rules, and use the lander's closing call and single verdict reask behavior without changing lander behavior.
- Files: `factory/agents.py`, `factory/config.py`, `factory/flows.py`, `factory/prompts/releaser.md`, and this session log. The locked acceptance tests were already present and were not changed.
- Commands:
  - `uv run pytest -q tests/test_releaser.py::test_releaser_prompt_matches_the_release_verdict_parser tests/test_releaser.py::test_the_release_role_can_be_configured_overridden_and_printed tests/test_releaser.py::test_a_release_step_reads_the_diff_without_a_task_contract tests/test_releaser.py::test_a_missing_release_verdict_is_asked_for_once` — 4 passed;
  - `uv run pytest -q tests/test_releaser.py tests/test_lander.py tests/test_config.py tests/test_flows.py tests/test_agent_loop.py` — 77 passed;
  - `uv run pytest -q` — 966 passed;
  - `git diff --check` — exit 0.
