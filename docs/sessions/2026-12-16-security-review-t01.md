# security-review-t01 — 2026-12-16

## What changed

- `LangChainRoles.step` now reads repository guidance from `LangChainRoles.root`, the main checkout that also supplies the config and role prompt overrides, instead of from the task worktree.
- Guidance selection and the `# Repository guidance (NAME)` block are unchanged. The locked acceptance tests were not modified.

## Files

- `factory/agents.py`
- `docs/sessions/2026-12-16-security-review-t01.md`

## Commands run

- The three-test acceptance command initially failed with all 3 tests reading worktree guidance; after the change, `uv run pytest -q tests/test_prompt_isolation.py::test_guidance_comes_from_the_main_checkout_not_the_worktree tests/test_prompt_isolation.py::test_a_guidance_file_only_in_the_worktree_is_not_read tests/test_pipeline.py::test_a_builder_that_rewrites_agents_md_does_not_change_the_reviewers_prompt` — **3 passed**.
- `uv run pytest -q tests/test_prompt_versions.py tests/test_flows.py tests/test_agent_loop.py` — **48 passed**.
- `uv run pytest -q` — **984 passed**.
- `git diff --check` — **exit 0**.
