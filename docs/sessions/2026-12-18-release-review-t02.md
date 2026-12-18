# release-review-t02

## What changed

- Added the `release_reviews` board table and queries for the newest review of a promotion or head.
- Factored promotion selection out of `factory promote` so the release brief uses the same tasks and other commits without changing the promotion PR.
- Added the release brief and review runner: a detached throwaway worktree at the fetched trunk head, merge-base diff context, release-role execution, outcome/notes/report/model/cost recording, and cleanup on success, errors, and interruptions.
- Added the one-step agent adapter used by the release review.

## Files

- `factory/db.py`
- `factory/promote.py`
- `factory/agents.py`
- `factory/releaser.py`
- `docs/sessions/2026-12-18-release-review-t02.md`

## Commands run

- `uv run pytest -q tests/test_releaser.py` — 7 passed (exit 0)
- `uv run pytest -q tests/test_releaser.py::test_the_release_brief_lists_the_tasks_commits_and_earlier_findings tests/test_releaser.py::test_a_release_review_is_recorded_on_its_head tests/test_releaser.py::test_a_failed_release_review_is_recorded_and_leaves_no_worktree` — 3 passed (exit 0)
- `uv run pytest -q tests/test_releaser.py tests/test_promote.py tests/test_db.py tests/test_lander.py` — 35 passed (exit 0)
- `uv run pytest -q` — 1020 passed (exit 0)
