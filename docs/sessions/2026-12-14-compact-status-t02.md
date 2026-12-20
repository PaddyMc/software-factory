# compact-status-t02

Date: 2026-12-14

## What changed

- Added no-JavaScript `/plans?q=…` search over plan file stems, titles, repository-relative paths, and parsed task IDs. Queries use the first trimmed `q` value, match case-insensitively, and preserve their encoded return path through **Load plans**. ID-only results link to the first matching task anchor.
- Added the visible search label, field hint, submit button, active-query **Clear** link, match totals, and empty-result message while retaining escaped plan metadata, cached discovery, two-second refresh, and existing focus protection.
- Grouped board rows once per request by relative plan path. Ordinary browsing now folds only unchanged, valid plans with nonempty, fully merged or abandoned board rows into a closed, counted **Finished** group; searching reveals all matches.
- Tightened Plans row spacing and added Plans-scoped wrapping and responsive layouts for long names, titles, paths, counts, status strips, and search controls. Updated the Plans design mockup and reference documentation.

## Files

- `factory/web/server.py`
- `factory/web/plans.py`
- `factory/web/static/app.css`
- `docs/design/webui/plans.html`
- `docs/reference.md`
- `docs/sessions/2026-12-14-compact-status-t02.md`

No JavaScript, dependencies, tests, discovery rules, database code, or action routes changed. The locked acceptance tests were left untouched.

## Verification

- `uv run pytest -q tests/test_web.py::test_plans_search_matches_metadata_and_defined_task_ids tests/test_web.py::test_plans_fold_only_finished_synced_documents tests/test_web.py::test_plans_search_reveals_finished_matches_and_clears tests/test_web.py::test_plans_search_escapes_and_keeps_the_query` — 4 passed.
- `uv run pytest -q tests/test_web.py tests/test_web_markdown.py tests/test_templates.py::test_the_docs_describe_the_plan_pages` — 78 passed.
- `uv run pytest -q` — 890 passed.
- `uv run python -m py_compile factory/web/plans.py factory/web/server.py` — passed.
- `git diff --check` — passed.
