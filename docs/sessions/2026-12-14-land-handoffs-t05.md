# Session: land-handoffs-t05

## What changed

- The land-configured board now reads only the cached shared records through `landstate.cached` / `landstate.current`; it does not fetch, run `git`/`gh`, or write the board.
- Needs you renders board-level handoff cases first, then current `you` records and the existing failed/process-gone rows. Record rows show the shared reason, next step, compact needs-you duration, blocked task ids, the PR link, and only the actions already allowed for the status (plus the contract's conditional Run again link). The heading and tally use the rendered Needs you row count.
- A land banner reports each cached instance, its running/stopped state and timing, the trunk at a short SHA, any safe promotion-PR link and landed-task count, and the cache fetch age. An empty cache explains that no land has shared state yet.
- Open-PR tasks land is not handing back appear in Landing below Running, including blocked-by links and the no-current-record fallback. PR task pages use their current record's reason, `you` next step, linked Blocks, and PR link, while stale or absent records retain the existing next step.
- Projects without `land:` retain the existing board and task rendering; no actions or POST routes were added.

## Files

- `factory/web/views.py`: land banner, Needs you and Landing rows, record-backed task next steps, safe-link and escaping handling.
- `factory/web/server.py`: passes the loaded project config to task rendering so record behavior is gated by `land:`.
- `factory/db.py`, `factory/handoff.py`, `factory/landstate.py`: integrates the locally available t01/t02 prerequisite sources required by the locked tests. Two small compatibility fixes in `handoff` cover an omitted protected-path fact and canonical carried-hold ordering.
- `tests/conftest.py`: completes the prerequisite fake-GitHub behavior for issue-comment ids/PATCHes and label create/add/remove. The locked `tests/test_landstate.py` and `tests/test_web_land.py` files are unchanged.
- `docs/sessions/2026-12-14-land-handoffs-t05.md`: this log.

## Verification

- `uv run pytest -q tests/test_web_land.py::test_needs_you_lists_the_prs_that_need_you_with_next_step_and_blocks tests/test_web_land.py::test_board_level_cases_come_first_in_needs_you tests/test_web_land.py::test_prs_land_is_handling_are_listed_under_landing tests/test_web_land.py::test_the_banner_shows_each_land_and_the_trunk tests/test_web_land.py::test_a_pr_tasks_page_takes_its_next_step_from_its_record tests/test_web_land.py::test_a_board_without_land_is_unchanged` — 6 passed.
- `uv run pytest -q tests/test_web.py tests/test_landstate.py` — 74 passed.
- `uv run pytest -q` — 905 passed.
- `uv run python -m py_compile factory/web/views.py factory/web/server.py factory/handoff.py factory/landstate.py` — passed.
