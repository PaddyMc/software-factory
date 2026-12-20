# land-handoffs-t09 — two-board live handoff run

**Status: BLOCKED — the live acceptance run was not performed.** This entry does not claim that the two-board, one-day acceptance criteria passed.

## What changed

- Added this session record to distinguish the missing live evidence from a successful handoff run.
- Made no code changes; the run did not reveal a defect that needs a follow-up task.

## Why the run is blocked

The plan designates this task as by-hand work requiring GitHub network access and paid model runs. This builder has no network access or credentials, and its command policy refuses `factory` commands, so it cannot start either `factory land --watch` instance, push or inspect GitHub's `refs/factory/land/*` refs, observe the PR comment and label, or operate two boards for a day. No terminal, status, web, GitHub, or `factory show` output from such a run was supplied with the task.

## Live-run record

The fields below are intentionally marked **not observed**; they are not zero counts or evidence that no needs-you cases occurred.

| Field | Board A | Board B |
| --- | --- | --- |
| `FACTORY_HOME` | not observed | not observed |
| Board ID | not observed | not observed |
| Host | not observed | not observed |
| `factory land --watch` start (UTC) | not started | not started |
| `factory land --watch` end (UTC) | not started | not started |
| Elapsed watch time | no day-long run | no day-long run |
| Fixes started per PR, from `factory show` | not observed | not observed |
| `land.max_fixes` limit used | not observed (repository default: 2) | not observed (repository default: 2) |

- **Run dates:** no live run dates were recorded on 2026-12-18.
- **GitHub refs:** no push was attempted and no successful `git ls-remote origin 'refs/factory/land/*'` result was available. A local `git for-each-ref` check found no cached `refs/factory/land/*` refs, which is not evidence about GitHub.
- **Needs-you cases and PRs:** none observed. In particular, there is no PR for which both terminals, both boards' `factory status` output, `factory web`, the land comment, and the `factory: needs you` label were compared.
- **Label removal:** not observed; removal within one pass after a PR stopped needing a person was not verified.
- **Disagreements:** not evaluated because there were no two-board outputs to compare. The absence of recorded disagreements is not a successful consistency check.
- **Shared fix cap:** not evaluated on either board. No claim is made that either board stayed within `land.max_fixes` during a live run.

An operator with GitHub access, credentials, two real `FACTORY_HOME`s, and permission to spend on model runs must perform the day-long run and replace this blocked record with the actual board IDs, start/end dates, per-PR needs-you observations, per-board fix counts, label-removal timing, and any disagreements.

## Files

- `docs/sessions/2026-12-18-land-handoffs-t09.md` — this blocked run record.

## Commands run

- `date -u +%Y-%m-%dT%H:%M:%SZ` — exit 0; `2026-12-18T12:46:38Z`.
- `git for-each-ref --format='%(refname) %(objectname) %(creatordate:iso8601)' 'refs/factory/land/*'` — exit 0; no local refs listed. This did not contact GitHub.
- An initial `uv run python` environment check — exit 1 before tests; `uv` attempted to fetch `hatchling` and DNS failed because the sandbox has no network access.
- `ls docs/sessions | grep -q 'land-handoffs-t09'` — exit 0; contract verification passed.
- `UV_OFFLINE=1 uv run pytest -q` — exit 0; **1018 passed in 486.28 seconds**. Offline mode used the existing lockfile and package cache; no dependency was added.
