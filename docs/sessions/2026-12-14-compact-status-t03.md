# compact-status-t03 — 2026-12-14

## What changed

- Started every board plan card closed, including live plans, while retaining live-first ordering, the closed finished group, stable IDs and every task row in dependency order.
- Added **Search plans** to the board's Plans heading and kept plan names, status squares, accessible counts, costs and eligible actions in each closed summary.
- Added explicit open/closed indicators for board disclosures, retained keyboard-focus styling, and made names, strips, counts and actions wrap through responsive summary layouts.
- Updated the board mockup, web reference and architecture, both identical factory-ops skill copies, and NEXT.md item 30.
- Left `app.js` and the locked acceptance tests unchanged; live refresh continues to restore open and closed disclosures by ID.

## Files

- `factory/web/views.py`
- `factory/web/static/app.css`
- `docs/design/webui/board.html`
- `docs/reference.md`
- `docs/architecture.md`
- `.claude/skills/factory-ops/SKILL.md`
- `factory/templates/skills/factory-ops/SKILL.md`
- `NEXT.md`
- `docs/sessions/2026-12-14-compact-status-t03.md` (new)

## Verification

- `uv run pytest -q tests/test_web.py::test_board_starts_every_plan_closed_with_all_task_links tests/test_web.py::test_board_keeps_plan_actions_and_links_to_search` — 2 passed (exit 0).
- `uv run pytest -q tests/test_web.py tests/test_worker_status.py tests/test_templates.py` — 127 passed (exit 0).
- `uv run pytest -q` — 892 passed (exit 0).
- `git diff --check` — exit 0.
- Installed and template factory-ops skill copies compared byte-identical.
