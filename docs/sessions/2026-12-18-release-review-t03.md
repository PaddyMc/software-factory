# release-review-t03

## What changed

- `factory promote` now selects the promotion before reviewing, reuses a successful review of the same head, accepts `--no-review` and `--model`, and lets `--dry-run` render the recorded review without running an agent.
- The promotion body now contains release notes and the current review's verdict/findings, or the required out-of-date, unreviewed, or failed-review explanation. Findings use the standard PR-body cap and point to the new `factory promote --show` full-report view.
- A failed or verdict-less review still writes the PR and returns exit 1 with the recorded reason. Failures are not reused on the next reviewed promotion.
- The releaser can consume the promotion's existing selection, so the review and PR describe one head without a second selection. `factory land` explicitly calls `promote.run(..., review=False)`.

## Files

- `factory/cli.py`
- `factory/promote.py`
- `factory/releaser.py`
- `docs/sessions/2026-12-18-release-review-t03.md`

The locked acceptance files were not changed.

## Commands run

- `uv run python -m py_compile factory/promote.py factory/releaser.py factory/cli.py && git diff --check` — exit 0.
- `uv run pytest -q tests/test_promote.py::test_promote_by_hand_reviews_the_head_once_and_opens_the_pr_with_it tests/test_promote.py::test_an_older_review_is_marked_out_of_date tests/test_promote.py::test_a_failed_release_review_still_writes_the_pr_and_exits_1 tests/test_promote.py::test_land_promotes_without_a_release_review` — exit 1; 3 passed, 1 failed.
- `uv run pytest -q tests/test_promote.py tests/test_releaser.py tests/test_land.py tests/test_dev_lifecycle.py` — exit 1; 50 passed, 1 failed.
- `uv run pytest -q` — exit 1; 1023 passed, 1 failed.

## Locked-test contradiction

Every test run's only failure is `tests/test_promote.py:747`. Its `board` fixture records six task-PR `gh pr create` calls at lines 245-250 before the invocation under test. The failed promotion correctly adds one more create call, but line 747 asserts that the unfiltered lifetime call list has length 1, so it observes 7. The analogous assertions at lines 337 and 384 filter against a pre-invocation snapshot. Correcting this locked assertion requires a test change, which the task forbids.
