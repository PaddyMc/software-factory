# thought-timeline-t03

- Added the **Thoughts** task-heading link and a read-only `/tasks/TASK/thoughts` route using the shared `observe.thought_timeline` reader.
- Rendered chronological run and turn context, intersecting GET filters with clearable selections, escaped thought text and tool/reply context, empty and missing-transcript states, and exact `#turn-N` transcript links.
- Added run-and-reply thought fold IDs, preserved transcript folds, and made live refresh adopt the fetched page's polling setting so finished timelines stop refreshing.
- Kept refresh tied to task and worker liveness through the gap between agent runs, bounded openings with a whitespace or hard cut when no suitable newline exists, and covered both cases with request regressions.
- Updated the README, reference and architecture documentation, plus timeline styling, and aligned the polling prose with active-status/live-worker behavior through handoffs and after worker loss.

Files: `factory/web/views.py`, `factory/web/server.py`, `factory/web/static/app.js`, `factory/web/static/app.css`, `tests/test_web.py`, `README.md`, `docs/reference.md`, `docs/architecture.md`, this session log.

Commands run:

- `uv run --offline pytest -q tests/test_web.py::test_task_links_to_filterable_thought_timeline tests/test_web.py::test_thought_links_open_the_exact_turn_and_escape_text tests/test_web.py::test_thought_timeline_refreshes_across_runs_and_stops` — 3 passed.
- `uv run --offline pytest -q tests/test_web.py::test_long_thoughts_fold_after_their_opening tests/test_web.py::test_a_half_written_transcript_line_is_skipped` — 2 passed.
- `uv run --offline pytest -q tests/test_web.py` — 76 passed.
- `uv run pytest -q` — 1160 passed.
- `git diff --check` — passed.
