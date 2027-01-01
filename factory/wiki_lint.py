"""Re-check wiki errors and stale pages against the code on the standing wiki branch."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

from . import agents, stack, wiki
from .config import Config, ConfigError, load
from .db import DB, now
from .log import RunLog
from .pipeline import PipelineError, git, remove_worktree
from .wiki_ingest import (ATTEMPTS, BRANCH, WikiIngestError, _accumulate, _base_tip, _changed, _create_pr,
                          _open_pr, _pr_body, _prepare, _push, _reset, _run, _show)

_TRUNCATED = "\n\n… evidence truncated to fit the 40,000-character lint brief …"


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    if limit <= len(_TRUNCATED):
        return text[:max(0, limit)]
    return text[:limit - len(_TRUNCATED)] + _TRUNCATED


def _stalest_first(wt: Path, report: wiki.Report, base_sha: str, sources: list[str]) -> list[str]:
    """Order pages by the first source commit after verification, then by path for a stable tie."""
    if not report.stale:
        return []
    history = _run(wt, "git", "rev-list", "--reverse", "--topo-order", base_sha, "--", *sources)
    rank = {sha: n for n, sha in enumerate(history.stdout.splitlines())}

    def key(path: str) -> tuple[int, str]:
        commits = report.stale[path]
        oldest = commits[-1] if commits else ""
        return rank.get(oldest, len(rank)), path

    return sorted(report.stale, key=key)


def _page_evidence(wt: Path, cfg: Config, base_sha: str, path: str) -> str:
    """One stale page and the source commits and diffs since its own verified commit."""
    wiki_root = wt / cfg.wiki
    page, errors = wiki.parse_page(wt / path, wt, wiki_root, [])
    lines = [f"### `{path}`", f"verified: `{page.verified}`", f"sources: {page.sources!r}"]
    if errors:
        lines.extend(f"- {error}" for error in errors)
    for source in page.sources:
        if source.startswith("task:"):
            continue
        lines.extend(["", f"#### Source `{source}`",
                      "Commits and their diffs since `verified` (oldest first):", "```diff"])
        commits = _run(wt, "git", "log", "--reverse", "--format=commit %H%nsubject: %s", "--patch",
                       "--no-ext-diff", "--no-color", f"{page.verified}..{base_sha}", "--", source)
        lines.extend([commits.stdout.rstrip() if commits.returncode == 0 and commits.stdout.strip() else
                      "(none)" if commits.returncode == 0 else commits.stderr.strip(), "```"])
    return "\n".join(lines)


def _brief(wt: Path, cfg: Config, base_sha: str, report: wiki.Report,
           max_pages: int) -> tuple[str, list[str]]:
    """Build the complete lint work queue, retaining the errors and every selected page under the cap."""
    sources = sorted({source for path in report.stale
                      for source in wiki.parse_page(wt / path, wt, wt / cfg.wiki, [])[0].sources
                      if not source.startswith("task:")})
    stale = _stalest_first(wt, report, base_sha, sources)[:max_pages]
    expected = f"## [{dt.date.today().isoformat()}] lint | {len(stale)} pages"
    errors = "\n".join(f"- {error}" for error in report.errors) or "- None"
    header = (
        f"Lint `{cfg.wiki}/` against the base tip `{base_sha}`.\n\n"
        f"Re-check every stale page below against its cited sources. Set `verified` to `{base_sha}` on every "
        f"page you change or re-check, or delete an unsupported page and its index link. Fix every check error. "
        f"Keep every earlier log entry and append exactly one `{expected}` heading. Only `{cfg.wiki}/` may "
        f"change, and `SCHEMA.md` is read-only.\n\n"
        f"## Wiki check errors\n\n{errors}\n\n"
        f"## Stale pages (stalest first; {len(stale)} selected)"
    )
    # Errors are the non-negotiable part of the brief. Evidence shares the remaining space so one
    # enormous diff cannot push the errors or all the other selected pages out of the message.
    header = _clip(header, 12_000)
    if not stale:
        return _clip(header + "\n\n- None selected.", agents.LINT_MESSAGE_LIMIT), stale
    remaining = agents.LINT_MESSAGE_LIMIT - len(header) - 2 * len(stale) - 2
    share = max(1, remaining // len(stale))
    sections = [_clip(_page_evidence(wt, cfg, base_sha, path), share) for path in stale]
    message = header + "\n\n" + "\n\n".join(sections)
    return _clip(message, agents.LINT_MESSAGE_LIMIT), stale


def _validate(wt: Path, cfg: Config, base_sha: str, baseline: str, rechecked: list[str],
              original_errors: list[str]) -> list[str]:
    """The wiki check plus the lint run's scope, log, freshness, and original-error conditions."""
    changed = _changed(wt, baseline)
    report = wiki.check(wt, cfg, base_sha)
    errors = list(report.errors)
    wiki_rel = cfg.wiki.rstrip("/")
    wiki_root = wt / wiki_rel

    for path in changed:
        if path != wiki_rel and not path.startswith(wiki_rel + "/"):
            errors.append(f"{path}: only files under {wiki_rel}/ may change")
        elif path == f"{wiki_rel}/SCHEMA.md":
            errors.append(f"{path}: SCHEMA.md is read-only")

    log_rel = f"{wiki_rel}/log.md"
    old_log = _show(wt, baseline, log_rel)
    try:
        new_log = (wt / log_rel).read_text()
    except (OSError, UnicodeError) as e:
        errors.append(f"{log_rel}: cannot read log: {e}")
    else:
        kept = new_log.startswith(old_log)
        if not kept:
            errors.append(f"{log_rel}: every earlier entry must be kept unchanged")
        added = new_log[len(old_log):] if kept else ""
        headings = re.findall(r"(?m)^## \[[^\n]*$", added)
        expected = f"## [{dt.date.today().isoformat()}] lint | {len(rechecked)} pages"
        if headings != [expected]:
            errors.append(f"{log_rel}: expected exactly one new heading {expected!r}")

    # Selected stale pages count as re-checked even if the agent only changed their verified field.
    # Structural-error pages count when the agent actually changed them; merely fixing index.md does
    # not require rewriting an otherwise current, unlinked page.
    for path in sorted(set(changed) | set(rechecked)):
        if not path.startswith(wiki_rel + "/") or not path.endswith(".md"):
            continue
        wiki_path = path[len(wiki_rel) + 1:]
        if wiki_path in wiki.SPECIAL_FILES or not (wt / path).is_file():
            continue
        page, _ = wiki.parse_page(wt / path, wt, wiki_root, [])
        if page.verified != base_sha:
            errors.append(f"{path}: verified must be the base tip {base_sha}")

    for error in original_errors:
        if error in report.errors:
            errors.append(f"an error given to the linter remains: {error}")
    return list(dict.fromkeys(errors))


def _commit(wt: Path, pages: int, report: str, linter_report: str = "") -> str:
    if linter_report.strip() and report.strip():
        review_summary = report.strip().splitlines()[0]
        lint_summary = linter_report.strip().splitlines()[0]
        report = f"{review_summary} — {lint_summary}\n\n{report}"
    git(wt, "add", "-A", "--", ".")
    git(wt, "commit", "-q", "-m", f"wiki: lint {pages} pages", "-m", report.strip())
    return git(wt, "rev-parse", "HEAD")


def lint(root: Path, home: Path, base: str | None = None, model: str | None = None,
         no_pr: bool = False, max_pages: int = 15) -> int:
    try:
        cfg = load(root)
    except ConfigError as e:
        print(f"wiki lint: {e}", file=sys.stderr)
        return 2
    if not cfg.wiki:
        print("wiki lint: no wiki is configured (set `wiki:` in .factory/config.yaml)", file=sys.stderr)
        return 2
    if max_pages < 0:
        print("wiki lint: --max-pages must not be negative", file=sys.stderr)
        return 2

    try:
        base = base or cfg.trunk or git(root, "symbolic-ref", "--quiet", "--short", "HEAD")
        pr_base = base
        if not no_pr and re.fullmatch(r"[0-9a-fA-F]{40,64}", base):
            pr_base = cfg.trunk or git(root, "symbolic-ref", "--quiet", "--short", "HEAD")
        base_sha = _base_tip(root, base)
        open_pr = None if no_pr else _open_pr(root)
    except (PipelineError, WikiIngestError, OSError) as e:
        print(f"wiki lint: {e}", file=sys.stderr)
        return 1

    log = RunLog(home / "logs" / "wiki.log")
    wt = home / "worktrees" / BRANCH
    run_id = None
    refused = False
    db = None
    active_run = None
    try:
        # Preparing first means lint judges the actual standing branch, rebased on this base tip.
        wt, remote_head = _prepare(root, home, base_sha, open_pr, no_pr)
        baseline = git(wt, "rev-parse", "HEAD")
        initial = wiki.check(wt, cfg, base_sha)
        db = DB(home / "factory.db")
        run_id = db.start_wiki_run("lint", "", BRANCH)
        totals = {"steps": 0, "tokens_in": 0, "tokens_out": 0, "cost_usd": None}
        active_run = {"id": run_id, "baseline": baseline, "attempts": 0, "totals": totals}
        if not initial.errors and not initial.stale:
            db.update_wiki_run(run_id, ended_at=now(), outcome="clean", attempts=0,
                               pr_url=open_pr["url"] if open_pr else None, **totals)
            active_run = None
            print("the wiki is clean")
            log("wiki", "the wiki is clean")
            return 0

        resolved_models = {"lint": agents.role_model(root, "lint", cfg, model),
                           "wiki_review": agents.role_model(root, "wiki_review", cfg)}
        if keys := agents.missing_keys(resolved_models, os.environ):
            db.update_wiki_run(run_id, ended_at=now(), outcome="error", attempts=0,
                               report="missing provider key(s): " + ", ".join(keys), **totals)
            active_run = None
            print("wiki lint: missing provider key(s): " + ", ".join(keys), file=sys.stderr)
            return 1

        brief, rechecked = _brief(wt, cfg, base_sha, initial, max_pages)
        roles = agents.LangChainRoles(root, cfg=cfg)
        feedback = ""
        final_report = ""
        committed = False
        for attempt in range(1, ATTEMPTS + 1):
            active_run["attempts"] = attempt
            if attempt > 1:
                _reset(wt, baseline)
            transcript = home / "transcripts" / "wiki" / f"{run_id:06d}-{attempt}.jsonl"
            transcript.parent.mkdir(parents=True, exist_ok=True)
            with transcript.open("a") as stream:
                def record(event: dict) -> None:
                    stream.write(json.dumps(event, default=str) + "\n")
                ctx = agents.Ctx(task=None, worktree=wt, base_sha=base_sha, attempt=attempt,
                                 sandbox=None, feedback=feedback, log=log, record=record)
                out = roles.lint(ctx, brief, model=resolved_models["lint"])
            final_report = out.text
            _accumulate(totals, out)
            if not _changed(wt, baseline):
                db.update_wiki_run(run_id, ended_at=now(), outcome="no_change", attempts=attempt,
                                   report=final_report, **totals)
                active_run = None
                log("wiki", "lint: no change")
                break

            errors = _validate(wt, cfg, base_sha, baseline, rechecked, initial.errors)
            if errors:
                feedback = "\n".join(f"- {error}" for error in errors)
                log("wiki", f"lint: attempt {attempt} failed the wiki check")
                if attempt == ATTEMPTS:
                    _reset(wt, baseline)
                    report = final_report + "\n\nRefused by the wiki check:\n" + feedback
                    db.update_wiki_run(run_id, ended_at=now(), outcome="refused", attempts=attempt,
                                       report=report, **totals)
                    active_run = None
                    refused = True
                    log("wiki", "lint: refused")
                continue

            with transcript.open("a") as stream:
                def record(event: dict) -> None:
                    stream.write(json.dumps(event, default=str) + "\n")
                ctx.record = record
                review = roles.wiki_review(ctx, f"lint {len(rechecked)} pages", baseline,
                                           model=resolved_models["wiki_review"], brief=brief)
            final_report = review.text
            _accumulate(totals, review)
            if agents.parse_verdict(review.text) == "APPROVE":
                sha = _commit(wt, len(rechecked), review.text, out.text)
                committed = True
                db.update_wiki_run(run_id, ended_at=now(), outcome="committed", attempts=attempt,
                                   sha=sha, report=review.text, **totals)
                active_run = None
                log("wiki", f"lint: committed {sha[:12]}")
                break

            feedback = review.text
            log("wiki", f"lint: attempt {attempt} requested wiki changes")
            if attempt == ATTEMPTS:
                _reset(wt, baseline)
                summary = review.text.strip()
                report = f"Rejected by the wiki reviewer: {summary[:1].lower()}{summary[1:]}"
                db.update_wiki_run(run_id, ended_at=now(), outcome="rejected", attempts=attempt,
                                   report=report, **totals)
                active_run = None
                refused = True
                log("wiki", "lint: rejected")

        if not no_pr and (committed or open_pr):
            if committed:
                remote_head = _push(wt, remote_head)
            title, body = _pr_body(wt, cfg, base_sha)
            if open_pr:
                pr_url = open_pr["url"]
                if not stack.edit_pr(wt, pr_url, title=title, body=body, base=pr_base):
                    raise WikiIngestError(f"gh pr update failed for {pr_url}")
            else:
                pr_url = _create_pr(wt, pr_base, title, body)
            db.update_wiki_run(run_id, pr_url=pr_url)
            log("wiki", pr_url)
    except Exception as e:
        if db is not None and active_run is not None:
            db.update_wiki_run(active_run["id"], ended_at=now(), outcome="error",
                               attempts=active_run["attempts"], report=f"{type(e).__name__}: {e}",
                               **active_run["totals"])
            _reset(wt, active_run["baseline"])
        if isinstance(e, (PipelineError, WikiIngestError, OSError)):
            print(f"wiki lint: {e}", file=sys.stderr)
        else:
            print(f"wiki lint: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    finally:
        if db is not None:
            db.close()
        remove_worktree(wt, root)
        log.close()
    return 1 if refused else 0
