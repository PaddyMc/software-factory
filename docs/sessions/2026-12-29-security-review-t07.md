# security-review-t07 CI fix — 2026-12-29

## What changed

CI exposed an intermittent failure in the two-board stale-claim race: concurrent fake `gh` processes could read or rewrite the shared JSON state while another request was writing it, making the winning run's take-over comment fail. Each fake `gh` request now holds an exclusive lock from before its state read until the process exits. The git lease still decides which run wins; production code and the task's documentation, templates, and skills are unchanged.

## Files

- `tests/conftest.py`
- `docs/sessions/2026-12-29-security-review-t07.md` (new)

## Verification

- `UV_OFFLINE=1 uv run --locked pytest -q -rs tests/test_claims.py::test_a_stale_claim_is_taken_over_by_one_run` — 1 passed; then 60 consecutive repetitions passed.
- `UV_OFFLINE=1 uv run --locked pytest -q -rs tests` — 1158 passed in 682.62s.
- `UV_OFFLINE=1 uv run pytest -q tests/test_templates.py::test_the_docs_describe_the_security_review` — 1 passed.
- `UV_OFFLINE=1 uv run pytest -q tests/test_templates.py` — 64 passed.
- All contract `grep -q` checks and the `docs/security.md` non-empty/under-8000-byte check passed.
- `git diff --check` — passed.
