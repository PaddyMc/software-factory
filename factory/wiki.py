"""Structural and freshness checks for the repository wiki.

Pages are read from the worktree so the knowledge crew can check uncommitted edits. Git is
used only for facts about commits: source existence at the requested ref and source history
between a page's verified commit and that ref.
"""

from __future__ import annotations

import datetime as dt
import posixpath
import re
import subprocess
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING
from urllib.parse import unquote

import yaml

from . import contracts
from .config import Config

if TYPE_CHECKING:
    from .db import DB

KINDS = {"overview", "module", "concept", "decision", "role"}
ROLE_PAGES = {"roles/planner.md", "roles/builder.md", "roles/reviewer.md", "roles/verifier.md"}
SPECIAL_FILES = {"SCHEMA.md", "index.md", "log.md"}
INDEX_LIMIT = 8000
ROLE_LIMIT = 3000
PAGE_LIMIT = 20000
PATCH_LIMIT = 20_000
BRIEF_LIMIT = 60_000

_FRONTMATTER = re.compile(r"\A---[ \t]*\n(.*?)^---[ \t]*(?:\n|$)", re.S | re.M)
_LINK = re.compile(r"!?\[[^\]\n]*\]\(\s*(?:<([^>\n]+)>|([^\s)]+))(?:\s+[^)]*)?\)")
_LOG_HEADING = re.compile(r"## \[(\d{4}-\d{2}-\d{2})\] (ingest|lint) \| (\S.*)")
_HEADING = re.compile(r"^ {0,3}#{1,6}(?:[ \t]|$)")
_EXTERNAL = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


@dataclass
class Report:
    errors: list[str] = field(default_factory=list)
    stale: dict[str, list[str]] = field(default_factory=dict)


@dataclass
class Page:
    path: str                 # repository-relative, used in reports
    wiki_path: str            # wiki-relative, used for role rules
    title: str = ""
    kind: str = ""
    sources: list[str] = field(default_factory=list)
    verified: str | None = None
    body: str = ""


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)


def _commit(root: Path, value: str) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    p = _git(root, "rev-parse", "--verify", "--end-of-options", f"{value.strip()}^{{commit}}")
    return p.stdout.strip() if p.returncode == 0 else None


def _source_path(source: str) -> str | None:
    """A normalized repository path, or None for an absolute/escaping source."""
    if not source or "\0" in source or PurePosixPath(source).is_absolute():
        return None
    if ".." in PurePosixPath(source).parts:
        return None
    normalized = posixpath.normpath(source)
    if normalized in ("", "..") or normalized.startswith("../"):
        return None
    return normalized


def _parse_page(path: Path, root: Path, wiki_root: Path, errors: list[str]) -> tuple[Page, str]:
    page = Page(path=path.relative_to(root).as_posix(), wiki_path=path.relative_to(wiki_root).as_posix())
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as e:
        errors.append(f"{page.path}: cannot read page: {e}")
        return page, ""

    match = _FRONTMATTER.match(text)
    if not match:
        errors.append(f"{page.path}: missing or invalid YAML frontmatter")
        return page, text
    page.body = text[match.end():]
    try:
        metadata = yaml.safe_load(match.group(1))
    except yaml.YAMLError as e:
        errors.append(f"{page.path}: invalid YAML frontmatter: {e}")
        return page, text
    if not isinstance(metadata, dict):
        errors.append(f"{page.path}: invalid frontmatter: expected a mapping")
        return page, text

    title = metadata.get("title")
    if isinstance(title, str) and title.strip():
        page.title = title.strip()
    else:
        errors.append(f"{page.path}: invalid frontmatter: title must be a non-empty string")

    kind = metadata.get("kind")
    if isinstance(kind, str) and kind in KINDS:
        page.kind = kind
    else:
        errors.append(f"{page.path}: invalid frontmatter: kind must be one of {', '.join(sorted(KINDS))}")
    if page.kind:
        if page.wiki_path in ROLE_PAGES and page.kind != "role":
            errors.append(f"{page.path}: invalid frontmatter: this role page must have kind role")
        elif page.kind == "role" and page.wiki_path not in ROLE_PAGES:
            errors.append(f"{page.path}: invalid frontmatter: role pages are {', '.join(sorted(ROLE_PAGES))}")

    sources = metadata.get("sources")
    if not isinstance(sources, list) or not sources:
        errors.append(f"{page.path}: invalid frontmatter: sources must be a non-empty list")
    else:
        for source in sources:
            if isinstance(source, str) and source.strip():
                page.sources.append(source.strip())
            else:
                errors.append(f"{page.path}: invalid frontmatter: every source must be a non-empty string")

    verified = metadata.get("verified")
    if isinstance(verified, str) and verified.strip():
        page.verified = verified.strip()
    else:
        errors.append(f"{page.path}: invalid frontmatter: verified must be a commit")
    return page, text


def parse_page(path: Path, root: Path, wiki_root: Path, errors: list[str]) -> tuple[Page, str]:
    """Parse one wiki page for callers that need its metadata as well as validation errors."""
    return _parse_page(path, root, wiki_root, errors)


def _inline_links(text: str) -> list[str]:
    """Local inline Markdown targets; external URLs and pure fragments are not repository links."""
    targets = []
    for match in _LINK.finditer(text):
        target = (match.group(1) or match.group(2)).strip()
        if _EXTERNAL.match(target) or target.startswith("//"):
            continue
        target = unquote(re.split(r"[?#]", target, maxsplit=1)[0])
        if target:
            targets.append(target)
    return targets


def _resolve_link(source_path: str, target: str) -> str | None:
    if target.startswith("/"):
        resolved = posixpath.normpath(target.lstrip("/"))
    else:
        resolved = posixpath.normpath(posixpath.join(posixpath.dirname(source_path), target))
    if resolved == ".." or resolved.startswith("../"):
        return None
    return resolved


def _check_links(text: str, source_path: str, root: Path, page_paths: set[str],
                 errors: list[str]) -> list[str]:
    resolved_links = []
    for target in _inline_links(text):
        resolved = _resolve_link(source_path, target)
        if resolved is None or resolved not in page_paths and not (root / resolved).is_file():
            errors.append(f"{source_path}: broken link {target!r}")
        else:
            resolved_links.append(resolved)
    return resolved_links


def _check_log(text: str, path: str, errors: list[str]) -> None:
    fenced = False
    for line in text.splitlines():
        if re.match(r"^ {0,3}(```|~~~)", line):
            fenced = not fenced
            continue
        if fenced or not _HEADING.match(line):
            continue
        match = _LOG_HEADING.fullmatch(line)
        try:
            valid_date = bool(match) and bool(dt.date.fromisoformat(match.group(1)))
        except ValueError:
            valid_date = False
        if not match or not valid_date:
            errors.append(f"{path}: invalid heading {line!r}; expected "
                          "## [YYYY-MM-DD] ingest | … or ## [YYYY-MM-DD] lint | …")


def check(root: Path, cfg: Config, ref: str = "HEAD") -> Report:
    """Return structure errors and source-changing commits for each stale wiki page."""
    report = Report()
    if not cfg.wiki:
        report.errors.append("no wiki configured")
        return report

    root = Path(root)
    wiki_root = root / cfg.wiki
    wiki_rel = wiki_root.relative_to(root).as_posix()
    texts: dict[str, str] = {}
    for name in sorted(SPECIAL_FILES):
        path = wiki_root / name
        try:
            texts[name] = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            report.errors.append(f"{wiki_rel}/{name}: missing")
        except (OSError, UnicodeError) as e:
            report.errors.append(f"{wiki_rel}/{name}: cannot read file: {e}")

    page_files = sorted(
        (p for p in wiki_root.rglob("*.md")
         if p.is_file() and p.relative_to(wiki_root).as_posix() not in SPECIAL_FILES),
        key=lambda p: p.relative_to(wiki_root).as_posix(),
    )
    pages: list[Page] = []
    for path in page_files:
        page, text = _parse_page(path, root, wiki_root, report.errors)
        pages.append(page)
        limit = ROLE_LIMIT if page.wiki_path in ROLE_PAGES else PAGE_LIMIT
        if len(text) > limit:
            report.errors.append(f"{page.path}: {len(text)} characters exceeds the {limit} character cap")

    index_path = f"{wiki_rel}/index.md"
    index_text = texts.get("index.md", "")
    if len(index_text) > INDEX_LIMIT:
        report.errors.append(f"{index_path}: {len(index_text)} characters exceeds the {INDEX_LIMIT} character cap")

    page_paths = {page.path for page in pages}
    index_links = _check_links(index_text, index_path, root, page_paths, report.errors)
    index_counts = Counter(path for path in index_links if path in page_paths)
    for page in pages:
        count = index_counts[page.path]
        if count == 0:
            report.errors.append(f"{page.path}: not linked from {index_path}")
        elif count > 1:
            report.errors.append(f"{page.path}: linked from {index_path} more than once ({count} links)")
        _check_links(page.body, page.path, root, page_paths, report.errors)

    _check_log(texts.get("log.md", ""), f"{wiki_rel}/log.md", report.errors)

    ref_sha = _commit(root, ref)
    if ref_sha is None:
        report.errors.append(f"ref {ref!r} is not an existing commit")
        return report

    task_ids: set[str] = set()
    if any(source.startswith("task:") for page in pages for source in page.sources):
        try:
            plans = contracts.discover_plans(root, cfg)
            task_ids = set(contracts.load_all(root, plans))
        except (OSError, yaml.YAMLError, contracts.ContractError) as e:
            report.errors.append(f"cannot load task sources from plans: {e}")

    verified_commits: dict[str, str | None] = {}
    existing_sources: dict[str, bool] = {}
    history: dict[tuple[str, str], list[str]] = {}
    for page in pages:
        if page.verified is not None and page.verified not in verified_commits:
            verified_commits[page.verified] = _commit(root, page.verified)
        verified_sha = verified_commits.get(page.verified) if page.verified is not None else None
        if page.verified is not None and verified_sha is None:
            report.errors.append(f"{page.path}: verified commit {page.verified!r} does not exist")

        for source in page.sources:
            if source.startswith("task:"):
                if source.removeprefix("task:") not in task_ids:
                    report.errors.append(f"{page.path}: unknown task source {source!r}")
                continue
            source_path = _source_path(source)
            if source_path is None:
                report.errors.append(f"{page.path}: invalid source {source!r}: expected a repository-relative path")
                continue
            if source_path not in existing_sources:
                p = _git(root, "cat-file", "-e", f"{ref_sha}:{source_path}")
                existing_sources[source_path] = p.returncode == 0
            if not existing_sources[source_path]:
                report.errors.append(f"{page.path}: source {source!r} does not exist at {ref}")
            if verified_sha is None:
                continue
            key = (verified_sha, source_path)
            if key not in history:
                p = _git(root, "log", "--format=%H", f"{verified_sha}..{ref_sha}", "--", source_path)
                if p.returncode != 0:
                    report.errors.append(f"{page.path}: cannot check history for {source!r}: {p.stderr.strip()}")
                    history[key] = []
                else:
                    history[key] = [line for line in p.stdout.splitlines() if line]
            for sha in history[key]:
                commits = report.stale.setdefault(page.path, [])
                if sha not in commits:
                    commits.append(sha)
    return report


# ---------------------------------------------------------------------------
# Task ingest sources

_TASK_LOG_HEADING = re.compile(
    r"^## \[[^\]\n]+\] ingest \| (task:\S+)[ \t]*$", re.M)


class TaskBriefError(ValueError):
    pass


def log_at(root: Path, cfg: Config, ref: str) -> str:
    """Read log.md at a commit without materializing that revision."""
    p = _git(root, "show", f"{ref}:{cfg.wiki}/log.md")
    if p.returncode != 0:
        raise TaskBriefError(f"cannot read {cfg.wiki}/log.md at {ref}: {p.stderr.strip()}")
    return p.stdout


def ingested_task_sources(log_text: str) -> set[str]:
    """Only ingest headings mark a task as ingested; page mentions do not."""
    return set(_TASK_LOG_HEADING.findall(log_text))


def _newest_first(runs: list) -> list:
    return sorted(runs, key=lambda r: (r["ended_at"] or r["started_at"] or "", r["id"]), reverse=True)


def pending_tasks(db: DB, log_text: str) -> list:
    """Merged tasks absent from the log, oldest merge first."""
    done = ingested_task_sources(log_text)
    rows = [row for row in db.tasks() if row["status"] == "merged" and f"task:{row['id']}" not in done]

    def merged_at(row) -> str:
        merges = [r for r in db.runs(row["id"]) if r["role"] == "merge"]
        if merges:
            run = merges[-1]
            return run["ended_at"] or run["started_at"] or row["updated_at"] or ""
        return row["updated_at"] or ""

    return sorted(rows, key=lambda row: (merged_at(row), row["id"]))


def _run_heading(run) -> str:
    when = run["ended_at"] or run["started_at"] or "unknown time"
    return f"{run['role']} run #{run['id']} ({when})"


def _failed_gate_rows(report: str) -> list[str]:
    rows = []
    for line in (report or "").splitlines():
        if not line.lstrip().startswith("|"):
            continue
        cells = re.split(r"(?<!\\)\|", line.strip())
        if len(cells) >= 4 and cells[2].strip().upper() == "FAIL":
            rows.append(line)
    return rows


def _patch(root: Path, base_sha: str, candidate_sha: str) -> tuple[str, str]:
    revision = f"{base_sha}..{candidate_sha}"
    stat = _git(root, "diff", "--no-ext-diff", "--no-color", "--stat", revision)
    patch = _git(root, "diff", "--no-ext-diff", "--no-color", revision)
    for p in (stat, patch):
        if p.returncode != 0:
            raise TaskBriefError(f"cannot build change for {revision}: {p.stderr.strip()}")
    text = patch.stdout
    if len(text) > PATCH_LIMIT:
        marker = "\n\n… [patch truncated at 20,000 characters]"
        text = text[:PATCH_LIMIT - len(marker)] + marker
    return stat.stdout.strip() or "(no changes)", text.strip() or "(empty patch)"


def _omit_line(count: int) -> str:
    noun = "item" if count == 1 else "items"
    return f"{count} {noun} omitted from the end of the brief to stay within 60,000 characters."


def _cap_brief(prefix: str, items: list[str]) -> str:
    """Keep whole feedback items in order and reserve room for the omission count."""
    full = "\n\n".join([prefix, *items]).strip()
    if len(full) <= BRIEF_LIMIT:
        return full

    kept: list[str] = []
    omitted = len(items)
    for index, item in enumerate(items):
        remaining = len(items) - index
        candidate = "\n\n".join([prefix, *kept, item]).strip()
        if len(candidate) + len("\n\n" + _omit_line(remaining)) <= BRIEF_LIMIT:
            kept.append(item)
        else:
            omitted = remaining
            break
    text = "\n\n".join([prefix, *kept]).strip()
    suffix = "\n\n" + _omit_line(omitted)
    if len(text) + len(suffix) > BRIEF_LIMIT:
        # A pathological contract or diff --stat can exceed the cap before feedback begins.
        # The normal patch and item caps keep this defensive branch out of ordinary briefs.
        text = text[:BRIEF_LIMIT - len(suffix)].rstrip()
    return text + suffix


def task_brief(root: Path, db: DB, task_id: str, *, wiki_base: str | None = None,
               wiki_dir: str | None = None) -> str:
    """Build an ingester brief entirely from factory.db and local git objects."""
    row = db.task(task_id)
    if row is None:
        raise TaskBriefError(f"unknown task {task_id!r}: not on the factory board")
    if row["status"] != "merged":
        raise TaskBriefError(f"task:{task_id} is not merged (board status: {row['status']})")
    if not row["base_sha"] or not row["candidate_sha"]:
        raise TaskBriefError(f"task:{task_id} has no base/candidate merge record")

    task = db.contract(task_id)
    stat, patch = _patch(root, row["base_sha"], row["candidate_sha"])
    header = [f"# Task brief: task:{task_id}"]
    if wiki_base and wiki_dir:
        header.append(
            f"Ingest `task:{task_id}` into `{wiki_dir}/`. The wiki is checked at base tip "
            f"`{wiki_base}`; set `verified` to that full commit on pages you write, and include "
            f"`task:{task_id}` in every new page's `sources`. Add exactly one log heading "
            f"`## [{dt.date.today().isoformat()}] ingest | task:{task_id}`.")
    header.extend([
        "## Contract",
        f"**Plan file:** {row['plan']}\n\n**PR URL:** {row['pr_url'] or '(none recorded)'}",
        f"**Goal:** {task.goal}",
        "### Non-goals\n\n" + "\n".join(f"- {item}" for item in task.non_goals),
        "### Acceptance criteria\n\n" + "\n".join(f"- {item}" for item in task.acceptance),
        "## Change",
        f"Base: `{row['base_sha']}`\nCandidate: `{row['candidate_sha']}`",
        "### `git diff --stat`\n\n```text\n" + stat + "\n```",
        f"### Patch: `{row['base_sha']}..{row['candidate_sha']}`\n\n```diff\n{patch}\n```",
        "## Feedback",
    ])

    runs = list(db.runs(task_id))
    feedback: list[str] = []

    human_reviews = _newest_first([r for r in runs if r["role"] == "human_review"])
    for run in human_reviews:
        feedback.append(f"### Human review — {_run_heading(run)}\n\n{(run['report'] or '').strip()}")

    edited_merges = _newest_first([
        r for r in runs if r["role"] == "merge" and (r["outcome"] or "").lower() == "edited"])
    for run in edited_merges:
        feedback.append(f"### Human merge edit — {_run_heading(run)}\n\n{(run['report'] or '').strip()}")

    reviews = _newest_first([
        r for r in runs if r["role"] == "review" and (r["outcome"] or "").upper().startswith("CHANGES")])
    for run in reviews:
        feedback.append(
            f"### Review requested changes — {_run_heading(run)}\n\n"
            f"Outcome: {run['outcome']}\n\n{(run['report'] or '').strip()}")

    failed_verifies = _newest_first([
        r for r in runs if r["role"] == "verify" and (r["outcome"] or "").lower().startswith("fail")])
    for run in failed_verifies:
        rows = _failed_gate_rows(run["report"] or "")
        if rows:
            feedback.append(
                f"### Failed verify gates — {_run_heading(run)}\n\n" + "\n".join(rows))

    if row["note"] and row["note"].strip():
        feedback.append(f"### Failure note\n\n{row['note'].strip()}")

    stopped = _newest_first([
        r for r in runs if re.search(r"step[- ]limit", r["outcome"] or "", re.I)])
    for run in stopped:
        body = f"Outcome: {run['outcome']}"
        if run["report"] and run["report"].strip():
            body += f"\n\n{run['report'].strip()}"
        feedback.append(f"### Step-limit stop — {_run_heading(run)}\n\n{body}")

    refused = _newest_first([r for r in runs if (r["refused"] or 0) > 0])
    for run in refused:
        count = run["refused"]
        noun = "call" if count == 1 else "calls"
        body = f"{count} refused tool {noun}."
        if run["report"] and run["report"].strip():
            body += f"\n\n{run['report'].strip()}"
        feedback.append(f"### Refused tool calls — {_run_heading(run)}\n\n{body}")

    verifiers = _newest_first([
        r for r in runs if r["role"] == "verify" and r["step"] != "gates"
        and (r["report"] or "").strip()])
    if verifiers:
        run = verifiers[0]
        feedback.append(
            f"## Last verifier report — {_run_heading(run)}\n\n{run['report'].strip()}")

    return _cap_brief("\n\n".join(header), feedback)
