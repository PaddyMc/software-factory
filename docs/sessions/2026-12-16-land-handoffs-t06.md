# Session: land-handoffs-t06

## What changed

- Land handoff records now distinguish reviewer change requests, two verdict-less lander reviews, repeated merge refusals, missing CI for ten minutes, failed PR tasks, and vanished worker processes. The existing land behavior remains in place: refused merges are still retried, fixes are not launched for these cases, and a head with two verdict-less reviews is not reviewed again.
- Verdict-less review and merge-refusal counts are written through the shared land record, so passes on different boards agree. Refusal counts reset for a new head. A head needing you after two verdict-less reviews gets the same one land comment and `factory: needs you` label as every other needs-you case.
- Instance records now retain red-trunk timing, link every failed check, describe the commit that turned the trunk red, and record the open promotion PR and its landed-task count. Failed promotion lookups preserve the previous values.
- PR reads include reviewer identities for the handoff reason, and missing-check PRs continue waiting rather than being reviewed or merged before CI appears. The live pass relies on readiness's existing required-check decision rather than a duplicate unreachable guard.

## Files

- `factory/land.py` — stuck-case handoff judgements, shared no-verdict/refusal counts, and failed-check links.
- `factory/cli.py` — shared-count publication, trunk timing/commit details, and promotion-PR lookup.
- `factory/handoff.py` — safe handoff formatting and refusal carry/reset semantics.
- `tests/test_land_stuck.py` — the eight stuck-case tests, including the cross-board comment and label regression.
- `tests/test_land.py` — the verdict-less retry test now expects only the required needs-you handoff comment.
- `docs/sessions/2026-12-16-land-handoffs-t06.md` — this log.

## Verification

- The contract's eight-test `tests/test_land_stuck.py` verification command — **8 passed**.
- `uv run pytest -q tests/test_land.py tests/test_land_fix.py tests/test_land_rework.py tests/test_land_handoff.py tests/test_land_shared_counts.py tests/test_dev_lifecycle.py` — **59 passed**.
- `uv run pytest -q` — **989 passed**.
- `uv run pytest -q tests/test_land.py::test_a_head_without_a_verdict_is_retried_at_most_twice tests/test_land_stuck.py::test_no_verdict_twice_needs_you_on_every_board` — **2 passed**.
- `git diff --check` — passed.
