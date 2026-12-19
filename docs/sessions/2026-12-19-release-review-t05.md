# release-review-t05

## What changed

- Documented the read-only releaser and release-review lifecycle in the architecture: manual once-per-head reviews, PR notes and findings, stale heads, all four status states, and why landing ignores this advisory check.
- Documented every `factory promote` flag, the `release` model and step-budget keys, and troubleshooting for failed, missing and HOLD reviews in the reference.
- Added `release review` to main's required contexts and explained the releaser's credentials, spend and pre-merge reading in the README.
- Added the HOLD recovery request to both identical factory-ops skill copies and marked NEXT.md item 26 done with an architecture link.
- No code or locked acceptance test was changed.

## Files

- `docs/architecture.md`
- `docs/reference.md`
- `README.md`
- `.claude/skills/factory-ops/SKILL.md`
- `factory/templates/skills/factory-ops/SKILL.md`
- `NEXT.md`
- `docs/sessions/2026-12-19-release-review-t05.md`

## Commands run

- `uv run pytest -q tests/test_templates.py::test_the_docs_describe_the_release_review` — exit 0; 1 passed. The first pre-log run exited 1 only because this session file did not yet exist.
- `uv run pytest -q tests/test_templates.py` — exit 0; 60 passed.
- `uv run pytest -q` — exit 0; 1029 passed.
- `git diff --check` — exit 0.
- `cmp -s .claude/skills/factory-ops/SKILL.md factory/templates/skills/factory-ops/SKILL.md` — exit 0; the installed and shipped skill copies are identical.
