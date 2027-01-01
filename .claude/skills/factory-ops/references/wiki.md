# Repository wiki operations

The optional knowledge crew maintains durable pages under `wiki:` in `.factory/config.yaml`. Ordinary task agents read the base commit's `index.md` and role page but cannot edit the wiki. Give the user these commands rather than starting model runs yourself: ingests and lints spend money and push the standing branch unless `--no-pr` is set.

## Start it

```bash
factory init --wiki docs/wiki       # conventional location
factory init --wiki knowledge       # another repository-relative directory
```

`--wiki DIR` requires the directory argument. It sets `wiki:` to `DIR` and writes `SCHEMA.md`, `index.md` and `log.md`, keeping existing files unless `--force` is supplied. Plain `factory init` leaves the wiki disabled. `factory config` prints the effective setting.

## Ingest sources and maintain pages

```bash
factory wiki ingest [PATH|task:ID ...] [--base REF] [--model MODEL] [--no-pr] [--limit N]
factory wiki lint [--base REF] [--model MODEL] [--no-pr] [--max-pages N]
factory wiki check [--ref COMMIT] [--base DIR]
factory wiki status
```

- **Ingest** handles one source per job. A `PATH` must exist at the base; `task:ID` names a merged task. With no sources it selects the oldest merged, uningested tasks, up to `--limit` (default 10). `--base` defaults to `trunk:` when configured, otherwise the current branch (using origin's tip when available); `--model` overrides only the ingester, leaving the reviewer on `models.wiki_review`; `--no-pr` commits locally without pushing or opening a PR.
- **Lint** checks the whole wiki and gives the linter structural errors and stale pages, stalest first. `--max-pages` caps only the stale pages (default 15); structural errors are not capped. A clean lint starts no agent. `--base` and `--no-pr` have the same meaning as for ingest, while `--model` overrides only the linter, leaving the reviewer on `models.wiki_review`.
- **Check** runs no model and reads pages from the working tree's configured wiki directory, or from `DIR` with `--base DIR`. `--ref COMMIT` (default `HEAD`) bounds source existence and staleness; it does not load pages from that commit. The command exits 0 with no errors, even when stale pages are reported; 1 on any error, including an unreadable ref; and 2 only when no wiki is configured.
- **Status** prints the standing PR, merged tasks still awaiting ingestion, the stale-page count and the last ten crew runs. Use it after every ingest or lint and before telling the user the wiki is current.

The ingester and linter can write only inside the wiki and cannot change `SCHEMA.md`. A mechanical check and read-only wiki reviewer must pass before a commit. Transcripts are under `$FACTORY_HOME/transcripts/wiki/`; `logs/wiki.log` and `factory wiki status` record the run outcomes.

## Review the standing PR

Accepted work is pushed with a lease to `factory-wiki`. One standing PR accumulates ingests and lints until a human merges it; each later job rebases that branch onto the requested base and updates the same PR.

1. Run `factory wiki status` and open its PR URL.
2. Read **Updates** and **Stale pages**, then inspect the complete page diff. Check that claims follow the cited sources, `verified` names the checked commit, the index links every page exactly once, and `log.md` records the operation.
3. Have the human merge the PR when it is sound. Agents never merge it or record the human's approval.

Task agents do not see this unmerged work: their prompts use the wiki at their own base commit. The `wiki_untouched` gate rejects any task-side wiki edit; revert that edit and make the knowledge change through the crew instead.

## Refusals and conflicts

- **Refused or rejected ingest:** run `factory wiki status`, then read `logs/wiki.log` and the relevant `ingest`/`wiki_review` transcript under `transcripts/wiki/`. An invalid source must be corrected; reviewer findings must be addressed in the pages and citations. Re-run the same ingest. A refused job commits and pushes nothing.
- **Rebase conflict on `factory-wiki`:** the command stops before the agent and leaves the branch and PR unchanged. Resolve the rebase against the requested base in a separate worktree, preserving source-backed changes. From the main checkout, run `factory wiki check --base <worktree>/<wiki-dir> --ref <base>` to check the resolved worktree's pages, push the resolved branch with a lease, then re-run the ingest or lint. Never delete pages merely to make the conflict disappear or hand-edit `SCHEMA.md`.
- **Structural or stale pages:** run `factory wiki check --ref REF` to reproduce the report, then `factory wiki lint --base REF` to repair them. Remember that stale pages alone do not make check exit nonzero.
