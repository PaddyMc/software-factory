# release-review-t04

## What changed

- `factory promote` now posts a `release review` commit status on the selected trunk head after writing the promotion PR. The status targets the promotion PR and records PROMOTE as success, HOLD as failure with its blocker/major finding count, a failed or verdict-less review as error, and an unreviewed head as pending.
- Reused reviews post their status again, dry runs post nothing, and a failed status POST raises the required `couldn't set the release review status` error. The existing CLI and land error paths therefore report the failure while land continues its pass.
- `factory land` excludes every `release review` commit status when judging trunk health, without changing how any other status or check run is judged.
- The locked acceptance tests and fake GitHub/model support were left unchanged.

## Files

- `factory/promote.py`
- `factory/land.py`
- `docs/sessions/2026-12-18-release-review-t04.md`

## Commands run

- `uv run python -m py_compile factory/promote.py factory/land.py && git diff --check` — exit 0.
- `uv run pytest -q tests/test_promote.py::test_promote_sets_the_release_review_status_on_the_head tests/test_land.py::test_a_release_review_status_does_not_make_the_trunk_red tests/test_release_review.py::test_a_release_review_holds_then_promotes` — exit 0; 3 passed.
- `uv run pytest -q tests/test_promote.py tests/test_land.py tests/test_releaser.py tests/test_dev_lifecycle.py tests/test_release_review.py` — exit 0; 55 passed.
- `uv run pytest -q` — exit 0; 1028 passed.
