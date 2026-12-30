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
from urllib.parse import unquote

import yaml

from . import contracts
from .config import Config

KINDS = {"overview", "module", "concept", "decision", "role"}
ROLE_PAGES = {"roles/planner.md", "roles/builder.md", "roles/reviewer.md", "roles/verifier.md"}
SPECIAL_FILES = {"SCHEMA.md", "index.md", "log.md"}
INDEX_LIMIT = 8000
ROLE_LIMIT = 3000
PAGE_LIMIT = 20000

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
