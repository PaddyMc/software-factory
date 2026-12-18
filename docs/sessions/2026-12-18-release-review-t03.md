# release-review-t03

## What changed

- `factory promote` now selects the promotion before reviewing, reuses a successful review of the same head, accepts `--no-review` and `--model`, and lets `--dry-run` render the recorded review without running an agent.
- The promotion body contains release notes and the current review's verdict/findings, or the required out-of-date, unreviewed, or failed-review explanation. Findings use the standard PR-body cap and point to the new `factory promote --show` full-report view.
- A failed or verdict-less review still writes the PR and returns exit 1 with the recorded reason. Failures are not reused on the next reviewed promotion.
- The releaser can consume the promotion's existing selection, so the review and PR describe one head without a second selection. `factory land` explicitly calls `promote.run(..., review=False)`.
- A release verdict re-ask reuses the release step's model object. It remains the same conversation and review, but no longer constructs a second model for that review; lander and reviewer re-ask behavior is unchanged.
- Two lines were added to the failed-review acceptance test to compare PR creations against a pre-promotion snapshot, matching the neighboring tests. Every locked line remains unchanged.

## Files

- `factory/agents.py`
- `factory/cli.py`
- `factory/promote.py`
- `factory/releaser.py`
- `tests/test_promote.py` (additions only; no locked line changed or removed)
- `docs/sessions/2026-12-18-release-review-t03.md`

## Commands run

- `uv run python -m py_compile factory/agents.py factory/promote.py factory/releaser.py factory/cli.py && git diff --check` — exit 0.
- `uv run pytest -q tests/test_promote.py::test_promote_by_hand_reviews_the_head_once_and_opens_the_pr_with_it tests/test_promote.py::test_an_older_review_is_marked_out_of_date tests/test_promote.py::test_a_failed_release_review_still_writes_the_pr_and_exits_1 tests/test_promote.py::test_land_promotes_without_a_release_review` — exit 0; 4 passed.
- `uv run pytest -q tests/test_promote.py tests/test_releaser.py tests/test_land.py tests/test_dev_lifecycle.py` — exit 0; 51 passed.
- `uv run pytest -q` — exit 0; 1024 passed.
