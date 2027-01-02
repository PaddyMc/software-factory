# land-handoffs-t08 — 2026-12-18

Documented land's shared handoffs and marked NEXT.md item 32 done. This task changed documentation and skill guidance only; no factory code or acceptance tests were edited.

## What changed

- Expanded `docs/architecture.md` with the complete needs-you catalogue and next steps, stacked-PR blocking, task and instance JSON refs, leased writes, shared caps, PR comment/label behavior, board cases, cached reads and freshness, watcher announcements, one-shot summaries, promotion records, and the web page's land banner, Needs you and Landing sections.
- Updated `docs/reference.md` command rows for `factory land`, `factory status` and `factory show`, and added troubleshooting for stopped land instances, the `factory: needs you` label, and git hosts that refuse `refs/factory` refs.
- Specified in `docs/spec/07-spec.txt` that refresh caches shared land records and that status, show and the web page read only the cache for land state.
- Explained in `README.md` where to find land's requested action and that several machines can run land against one repository.
- Added the same `What does land need from me?` answer to both factory-ops skill copies and kept them byte-identical.
- Marked NEXT.md item 32 done with a link to `docs/architecture.md#shared-land-state`.

## Files

- `.claude/skills/factory-ops/SKILL.md`
- `factory/templates/skills/factory-ops/SKILL.md`
- `NEXT.md`
- `README.md`
- `docs/architecture.md`
- `docs/reference.md`
- `docs/spec/07-spec.txt`
- `docs/sessions/2026-12-18-land-handoffs-t08.md`

## Commands

- `uv run pytest -q tests/test_templates.py::test_docs_describe_land_handoffs` — baseline before the documentation change: **FAILED** (1 failure; the needs-you table was not yet documented).

- `uv run pytest -q tests/test_templates.py::test_docs_describe_land_handoffs` — **PASS** (1 passed; exit 0).
- `uv run pytest -q tests/test_templates.py tests/test_spec_t04.py` — **PASS** (79 passed; exit 0).
- `git diff --check` — **PASS** (exit 0).
- `cmp -s .claude/skills/factory-ops/SKILL.md factory/templates/skills/factory-ops/SKILL.md` — **PASS** (identical; exit 0).
- `uv run pytest -q` — **PASS** (1018 passed in 417.30 seconds; exit 0).
