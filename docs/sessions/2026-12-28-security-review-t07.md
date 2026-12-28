# security-review-t07 — 2026-12-28

## What changed

Documented the security step, deterministic `secrets` and `guarded_paths` gates, findings and verdict rules, builder and PR visibility, and the configured `secure` flow. Added the repository's own threat model for `security.threat_model`, marked NEXT.md item 16 done, added the commented template settings, and updated both copies of the factory-ops skill. The active `.factory/config.yaml` received only the new prose comment: neither `security:` nor `flow: secure` was enabled.

## Files

- `docs/architecture.md`
- `docs/reference.md`
- `docs/security.md` (new)
- `NEXT.md`
- `factory/templates/config.yaml`
- `.factory/config.yaml`
- `factory/templates/skills/factory-ops/SKILL.md`
- `.claude/skills/factory-ops/SKILL.md`
- `docs/sessions/2026-12-28-security-review-t07.md` (new)

The locked acceptance tests and all Python source files were left unchanged.

## Verification

- `uv run pytest -q tests/test_templates.py::test_the_docs_describe_the_security_review` — 1 passed.
- `uv run pytest -q tests/test_templates.py` — 64 passed.
- `uv run pytest -q` — 1147 passed in 638.75s.
- All contract `grep -q` checks passed for the security-review heading, gates, configuration, outcomes, NEXT.md link, and template text.
- `test -s docs/security.md && test "$(wc -c < docs/security.md)" -lt 8000` — passed; the file is 7,846 bytes.
- `cmp -s factory/templates/skills/factory-ops/SKILL.md .claude/skills/factory-ops/SKILL.md` — passed.
- `git diff --check` — passed.
