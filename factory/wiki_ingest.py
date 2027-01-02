"""The knowledge crew's ingester and its standing wiki branch."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

from . import agents, stack, wiki
from .config import Config, ConfigError, load
from .db import DB, now
from .log import RunLog
from .pipeline import PipelineError, git, remove_worktree, trunk_tip

BRANCH = "factory-wiki"
ATTEMPTS = 3


class WikiIngestError(Exception):
    pass


def _run(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(list(args), cwd=cwd, capture_output=True, text=True)


def _base_tip(root: Path, base: str) -> str:
    if re.fullmatch(r"[0-9a-fA-F]{40,64}", base):
        return git(root, "rev-parse", "--verify", f"{base}^{{commit}}")
    try:
        return trunk_tip(root, base)
    except PipelineError:
        print(f"warning: cannot fetch origin/{base}; using the local ref", file=sys.stderr)
        return git(root, "rev-parse", "--verify", f"{base}^{{commit}}")


def _source_exists(root: Path, sha: str, source: str) -> bool:
    path = PurePosixPath(source)
    if not source or path.is_absolute() or ".." in path.parts or "\0" in source:
        return False
    normalized = path.as_posix().removeprefix("./")
    return _run(root, "git", "cat-file", "-e", f"{sha}:{normalized}").returncode == 0


def _open_pr(root: Path) -> dict | None:
    p = _run(root, "gh", "pr", "list", "--head", BRANCH, "--state", "open", "--json",
             "url,headRefOid,baseRefName", "--limit", "1")
    if p.returncode:
        raise WikiIngestError(f"cannot read the standing wiki PR: {p.stderr.strip()}")
    try:
        found = json.loads(p.stdout or "[]")
    except json.JSONDecodeError as e:
        raise WikiIngestError(f"cannot read the standing wiki PR: {e}") from e
    return found[0] if found else None


def _remote_head(root: Path) -> str | None:
    git(root, "fetch", "-q", "origin", BRANCH, check=False)
    p = _run(root, "git", "rev-parse", "--verify", f"origin/{BRANCH}^{{commit}}")
    return p.stdout.strip() if p.returncode == 0 else None


def _push(wt: Path, remote_head: str | None) -> str:
    lease = (f"--force-with-lease=refs/heads/{BRANCH}:{remote_head}" if remote_head else None)
    args = ["push", "-q"] + ([lease] if lease else []) + ["origin", f"HEAD:refs/heads/{BRANCH}"]
    git(wt, *args)
    return git(wt, "rev-parse", "HEAD")


def _prepare(root: Path, home: Path, base_sha: str, open_pr: dict | None,
             no_pr: bool) -> tuple[Path, str | None]:
    wt = home / "worktrees" / BRANCH
    remove_worktree(wt, root)
    wt.parent.mkdir(parents=True, exist_ok=True)
    remote_head = None if no_pr else _remote_head(root)
    if open_pr and remote_head is None:
        raise WikiIngestError(f"the standing PR is open but origin/{BRANCH} does not exist")
    start = remote_head if open_pr else base_sha
    git(root, "worktree", "add", "-q", "-B", BRANCH, str(wt), start)
    if open_pr:
        old_head = git(wt, "rev-parse", "HEAD")
        rebased = _run(wt, "git", "rebase", base_sha)
        if rebased.returncode:
            conflicts = sorted({line.split("\t")[-1] for line in
                                _run(wt, "git", "ls-files", "-u").stdout.splitlines()})
            if not conflicts:
                conflicts = _run(wt, "git", "diff", "--name-only", "--diff-filter=U").stdout.splitlines()
            _run(wt, "git", "rebase", "--abort")
            names = ", ".join(conflicts) or "unknown files"
            raise WikiIngestError(f"rebase onto {base_sha} conflicts in: {names}; nothing was changed")
        if not no_pr:
            remote_head = _push(wt, old_head)
    return wt, remote_head


def _show(wt: Path, rev: str, path: str) -> str:
    p = _run(wt, "git", "show", f"{rev}:{path}")
    return p.stdout if p.returncode == 0 else ""


def _changed(wt: Path, baseline: str) -> list[str]:
    tracked = git(wt, "diff", "--name-only", baseline, "--").splitlines()
    untracked = git(wt, "ls-files", "--others", "--exclude-standard").splitlines()
    return sorted(set(tracked + untracked))


def _validate(wt: Path, cfg: Config, base_sha: str, baseline: str, source: str) -> list[str]:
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
        expected = f"## [{dt.date.today().isoformat()}] ingest | {source}"
        if headings != [expected]:
            errors.append(f"{log_rel}: expected exactly one new heading {expected!r}")

    for path in changed:
        if not path.startswith(wiki_rel + "/") or not path.endswith(".md"):
            continue
        wiki_path = path[len(wiki_rel) + 1:]
        if wiki_path in wiki.SPECIAL_FILES:
            continue
        page_path = wt / path
        if not page_path.is_file():
            continue                         # deleting a page needs no new verified field
        page, _ = wiki.parse_page(page_path, wt, wiki_root, [])
        if page.verified != base_sha:
            errors.append(f"{path}: verified must be the base tip {base_sha}")
        if _run(wt, "git", "cat-file", "-e", f"{baseline}:{path}").returncode != 0:
            if source not in page.sources:
                errors.append(f"{path}: new page sources must include {source!r}")
    return list(dict.fromkeys(errors))


def _reset(wt: Path, baseline: str) -> None:
    git(wt, "reset", "--hard", baseline)
    git(wt, "clean", "-fd")


def _commit(wt: Path, source: str, report: str, ingester_report: str = "") -> str:
    if ingester_report.strip() and report.strip():
        review_summary = report.strip().splitlines()[0]
        ingest_summary = ingester_report.strip().splitlines()[0]
        report = f"{review_summary} — {ingest_summary}\n\n{report}"
    git(wt, "add", "-A", "--", ".")
    git(wt, "commit", "-q", "-m", f"wiki: ingest {source}", "-m", report.strip())
    return git(wt, "rev-parse", "HEAD")


def _accumulate(totals: dict, out: agents.Output) -> None:
    totals["steps"] += out.steps
    totals["tokens_in"] += out.tokens_in
    totals["tokens_out"] += out.tokens_out
    if out.cost_usd is not None:
        totals["cost_usd"] = (totals["cost_usd"] or 0.0) + out.cost_usd


def _branch_commits(wt: Path, base_sha: str) -> list[dict[str, str]]:
    lines = git(wt, "log", "--reverse", "--format=%H%x09%s", f"{base_sha}..HEAD").splitlines()
    commits = []
    for line in lines:
        sha, _, subject = line.partition("\t")
        match = re.fullmatch(r"wiki:\s+(\w+)\s+(.+)", subject)
        op, source = (match.group(1), match.group(2)) if match else ("update", subject)
        message = _run(wt, "git", "show", "-s", "--format=%B", sha).stdout.splitlines()
        first = next((line.strip() for line in message[1:] if line.strip()), "(no agent report)")
        commits.append({"sha": sha, "op": op, "source": source, "report": first})
    return commits


def _pr_body(wt: Path, cfg: Config, base_sha: str) -> tuple[str, str]:
    commits = _branch_commits(wt, base_sha)
    updates = [f"- **{c['op']}** `{c['source']}` (`{c['sha'][:12]}`): {c['report']}" for c in commits]
    stale = wiki.check(wt, cfg, base_sha).stale
    stale_lines = [f"- `{page}`" for page in sorted(stale)] or ["- None"]
    body = ("\n".join(["## Updates", *(updates or ["- None"]), "", "## Stale pages", *stale_lines])
            + "\n\nMerging publishes the wiki to task agents.\n")
    return f"factory wiki: {len(commits)} updates", body


def _create_pr(wt: Path, base: str, title: str, body: str) -> str:
    p = _run(wt, "gh", "pr", "create", "--base", base, "--head", BRANCH,
             "--title", title, "--body", body)
    if p.returncode:
        raise WikiIngestError(f"gh pr create failed: {p.stderr.strip()}")
    return p.stdout.strip().splitlines()[-1]


def ingest(root: Path, home: Path, paths: list[str], base: str | None = None,
           model: str | None = None, no_pr: bool = False, limit: int = 10) -> int:
    try:
        cfg = load(root)
    except ConfigError as e:
        print(f"wiki ingest: {e}", file=sys.stderr)
        return 2
    if not cfg.wiki:
        print("wiki ingest: no wiki is configured (set `wiki:` in .factory/config.yaml)", file=sys.stderr)
        return 2
    if limit < 0:
        print("wiki ingest: --limit must not be negative", file=sys.stderr)
        return 2

    automatic = not paths
    briefs: dict[str, str] = {}
    selection_db = DB(home / "factory.db")
    try:
        # Refuse bad explicit task sources before creating a worktree or contacting GitHub.
        for source in paths:
            if not source.startswith("task:"):
                continue
            task_id = source.removeprefix("task:")
            row = selection_db.task(task_id) if task_id else None
            if row is None:
                print(f"wiki ingest: unknown task source {source!r}", file=sys.stderr)
                return 2
            if row["status"] != "merged":
                print(f"wiki ingest: {source} is not merged (board status: {row['status']})", file=sys.stderr)
                return 2

        base = base or cfg.trunk or git(root, "symbolic-ref", "--quiet", "--short", "HEAD")
        pr_base = base
        if not no_pr and re.fullmatch(r"[0-9a-fA-F]{40,64}", base):
            pr_base = cfg.trunk or git(root, "symbolic-ref", "--quiet", "--short", "HEAD")
        base_sha = _base_tip(root, base)

        if automatic:
            # A complete base log needs no PR lookup, model, or worktree at all.
            if not wiki.pending_tasks(selection_db, wiki.log_at(root, cfg, base_sha)) or limit == 0:
                print("nothing to ingest")
                return 0

        missing = [source for source in paths if not source.startswith("task:")
                   and not _source_exists(root, base_sha, source)]
        if missing:
            for source in missing:
                print(f"wiki ingest: {source}: does not exist at {base} tip {base_sha}", file=sys.stderr)
            return 2

        open_pr = None if no_pr else _open_pr(root)
        if automatic:
            if open_pr:
                standing = _remote_head(root) or open_pr.get("headRefOid")
                if not standing:
                    raise WikiIngestError(f"the standing PR is open but origin/{BRANCH} does not exist")
                log_text = wiki.log_at(root, cfg, standing)
            else:
                log_text = wiki.log_at(root, cfg, base_sha)
            pending = wiki.pending_tasks(selection_db, log_text)[:limit]
            if not pending:
                print("nothing to ingest")
                return 0
            paths = [f"task:{row['id']}" for row in pending]

        for source in paths:
            if source.startswith("task:"):
                briefs[source] = wiki.task_brief(
                    root, selection_db, source.removeprefix("task:"),
                    wiki_base=base_sha, wiki_dir=cfg.wiki)
    except wiki.TaskBriefError as e:
        print(f"wiki ingest: {e}", file=sys.stderr)
        return 2
    except (PipelineError, WikiIngestError, OSError) as e:
        print(f"wiki ingest: {e}", file=sys.stderr)
        return 1
    finally:
        selection_db.close()

    resolved_models = {"ingest": agents.role_model(root, "ingest", cfg, model),
                       "wiki_review": agents.role_model(root, "wiki_review", cfg)}
    if keys := agents.missing_keys(resolved_models, os.environ):
        print("wiki ingest: missing provider key(s): " + ", ".join(keys), file=sys.stderr)
        return 1

    log = RunLog(home / "logs" / "wiki.log")
    wt = home / "worktrees" / BRANCH
    run_ids: list[int] = []
    refused = False
    try:
        wt, remote_head = _prepare(root, home, base_sha, open_pr, no_pr)
        roles = agents.LangChainRoles(root, cfg=cfg)
        committed = []
        db = DB(home / "factory.db")
        active_run = None
        try:
            for source in paths:
                baseline = git(wt, "rev-parse", "HEAD")
                run_id = db.start_wiki_run("ingest", source, BRANCH)
                run_ids.append(run_id)
                feedback = ""
                totals = {"steps": 0, "tokens_in": 0, "tokens_out": 0, "cost_usd": None}
                active_run = {"id": run_id, "baseline": baseline, "attempts": 0, "totals": totals}
                final_report = ""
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
                        out = roles.ingest(ctx, source, model=resolved_models["ingest"], brief=briefs.get(source))
                    final_report = out.text
                    _accumulate(totals, out)
                    if not _changed(wt, baseline):
                        db.update_wiki_run(run_id, ended_at=now(), outcome="no_change", attempts=attempt,
                                           report=final_report, **totals)
                        active_run = None
                        log("wiki", f"{source}: no change")
                        break
                    errors = _validate(wt, cfg, base_sha, baseline, source)
                    if errors:
                        feedback = "\n".join(f"- {error}" for error in errors)
                        log("wiki", f"{source}: attempt {attempt} failed the wiki check")
                        if attempt == ATTEMPTS:
                            _reset(wt, baseline)
                            report = final_report + "\n\nRefused by the wiki check:\n" + feedback
                            db.update_wiki_run(run_id, ended_at=now(), outcome="refused", attempts=attempt,
                                               report=report, **totals)
                            active_run = None
                            refused = True
                            log("wiki", f"{source}: refused")
                        continue

                    with transcript.open("a") as stream:
                        def record(event: dict) -> None:
                            stream.write(json.dumps(event, default=str) + "\n")
                        ctx.record = record
                        review = roles.wiki_review(ctx, source, baseline, model=resolved_models["wiki_review"],
                                                   brief=briefs.get(source))
                    final_report = review.text
                    _accumulate(totals, review)
                    if agents.parse_verdict(review.text) == "APPROVE":
                        sha = _commit(wt, source, review.text, out.text)
                        committed.append(sha)
                        db.update_wiki_run(run_id, ended_at=now(), outcome="committed", attempts=attempt,
                                           sha=sha, report=review.text, **totals)
                        active_run = None
                        log("wiki", f"{source}: committed {sha[:12]}")
                        break

                    feedback = review.text
                    log("wiki", f"{source}: attempt {attempt} requested wiki changes")
                    if attempt == ATTEMPTS:
                        _reset(wt, baseline)
                        summary = review.text.strip()
                        report = f"Rejected by the wiki reviewer: {summary[:1].lower()}{summary[1:]}"
                        db.update_wiki_run(run_id, ended_at=now(), outcome="rejected", attempts=attempt,
                                           report=report, **totals)
                        active_run = None
                        refused = True
                        log("wiki", f"{source}: rejected")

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
                for run_id in run_ids:
                    db.update_wiki_run(run_id, pr_url=pr_url)
                log("wiki", pr_url)
        except Exception as e:
            if active_run is not None:
                db.update_wiki_run(active_run["id"], ended_at=now(), outcome="error",
                                   attempts=active_run["attempts"], report=f"{type(e).__name__}: {e}",
                                   **active_run["totals"])
                _reset(wt, active_run["baseline"])
            raise
        finally:
            db.close()
    except (PipelineError, WikiIngestError, OSError) as e:
        print(f"wiki ingest: {e}", file=sys.stderr)
        return 1
    except Exception as e:
        print(f"wiki ingest: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    finally:
        remove_worktree(wt, root)
        log.close()
    return 1 if refused else 0


def status(root: Path, home: Path) -> int:
    try:
        cfg = load(root)
    except ConfigError as e:
        print(f"wiki status: {e}", file=sys.stderr)
        return 2
    if not cfg.wiki:
        print("wiki status: no wiki is configured (set `wiki:` in .factory/config.yaml)", file=sys.stderr)
        return 2

    db = DB(home / "factory.db")
    try:
        base = cfg.trunk or git(root, "symbolic-ref", "--quiet", "--short", "HEAD")
        base_sha = _base_tip(root, base)
        open_pr = _open_pr(root)
        if open_pr:
            ref = _remote_head(root) or open_pr.get("headRefOid")
            if not ref:
                raise WikiIngestError(f"the standing PR is open but origin/{BRANCH} does not exist")
            pr_text = f"{open_pr['url']} ({BRANCH} → {open_pr.get('baseRefName') or base})"
        else:
            ref = base_sha
            pr_text = "none"
        pending = wiki.pending_tasks(db, wiki.log_at(root, cfg, ref))
        stale = len(wiki.check(root, cfg, base_sha).stale)
        runs = list(reversed(db.wiki_runs()[-10:]))
    except (PipelineError, WikiIngestError, wiki.TaskBriefError, OSError) as e:
        print(f"wiki status: {e}", file=sys.stderr)
        return 1
    finally:
        db.close()

    print(f"standing PR: {pr_text}")
    print(f"pending merged tasks ({len(pending)}):")
    for row in pending:
        print(f"- task:{row['id']}")
    if not pending:
        print("- none")
    print(f"stale pages: {stale}")
    print("wiki runs (last 10):")
    if not runs:
        print("- none")
    for run in runs:
        cost = "cost unknown" if run["cost_usd"] is None else f"${run['cost_usd']:.4f}"
        outcome = run["outcome"] or "running"
        print(f"- {run['started_at']} {run['op']} {run['source']}: {outcome} · {cost}")
    return 0
