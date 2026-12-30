"""The repository wiki's format and its deterministic check (wiki-t01).

`wiki:` in .factory/config.yaml names the directory the knowledge crew keeps. `factory init --wiki`
scaffolds it from factory/templates/wiki/, `factory/wiki.py` parses its pages, and `wiki.check` reports
structure errors and stale pages from git and the files alone. `factory wiki check` prints them:
exit 1 on any error, 0 with only stale pages, 2 with no `wiki` configured.
"""

import re
from pathlib import Path

import pytest

from conftest import git, plan_text
from factory import config as C

WIKI = "docs/wiki"
PACKAGE = Path(__file__).resolve().parents[1] / "factory"
SCHEMA = "# Schema\n\nThe wiki's conventions, kept by hand.\n"
LOG = "## [2026-11-05] ingest | task:demo-t01\n## [2026-12-01] lint | 3 pages\n"


def _write(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _commit(repo: Path, message: str) -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def _page(title: str, kind: str, sources: list[str], verified: str, body: str = "") -> str:
    """A wiki page: YAML frontmatter (title, kind, sources, verified) over a body."""
    return (f"---\ntitle: {title}\nkind: {kind}\nsources: [{', '.join(sources)}]\n"
            f"verified: {verified}\n---\n{body}")


def _base_pages(verified: str) -> dict[str, str]:
    """A well-formed wiki's pages: an overview, a module, a concept and a decision page, and the four
    role pages, each grounded in sources that exist and in the demo plan's tasks."""
    return {
        "overview.md": _page("Overview", "overview", ["src/thing.py", "task:demo-t01"], verified,
                             "See [the thing](modules/thing.md) and [its source](../../src/thing.py)."),
        "modules/thing.md": _page("Thing", "module", ["src/thing.py"], verified,
                                  "See [the idea](../concepts/idea.md)."),
        "concepts/idea.md": _page("Idea", "concept", ["src/other.py"], verified, "An idea."),
        "decisions/choice.md": _page("Choice", "decision", ["task:demo-t01"], verified, "Why it is so."),
        "roles/planner.md": _page("Planner", "role", ["docs/plans/demo.md"], verified, "How to plan here."),
        "roles/builder.md": _page("Builder", "role", ["docs/plans/demo.md"], verified, "How to build here."),
        "roles/reviewer.md": _page("Reviewer", "role", ["docs/plans/demo.md"], verified, "How to review here."),
        "roles/verifier.md": _page("Verifier", "role", ["docs/plans/demo.md"], verified, "How to verify here."),
    }


def _index_for(pages: dict[str, str], *extra_lines: str) -> str:
    """index.md: one link per page, a link to a repository file that is no page, and any extra lines."""
    lines = ["# The repository wiki", ""]
    lines += [f"- [{Path(rel).stem}]({rel})" for rel in pages]
    lines.append("- [The plan](../plans/demo.md)")
    lines += list(extra_lines)
    return "\n".join(lines) + "\n"


def _sized(text: str, characters: int) -> str:
    """`text` padded with plain filler to exactly `characters` characters (no links, no headings)."""
    body = text.rstrip("\n")
    assert len(body) + 1 <= characters
    return body + "\n" + "x" * (characters - len(body) - 1)


def _wiki_repo(parent: Path) -> tuple[Path, str]:
    """A repository with `wiki: docs/wiki` configured, a plan holding tasks demo-t01 and demo-t02,
    sources under src/ — and a markdown file outside the wiki, so only wiki files are parsed.
    Returns (repository, the base commit's sha)."""
    repo = parent / "wrepo"
    _write(repo, "src/thing.py", "thing = 1\n")
    _write(repo, "src/other.py", "other = 1\n")
    _write(repo, "docs/notes.md", "# Notes\n\nOutside the wiki, without frontmatter.\n")
    _write(repo, "docs/plans/demo.md", plan_text())
    _write(repo, ".factory/config.yaml", f"wiki: {WIKI}\n")
    git(repo, "init", "-q", "-b", "main")
    return repo, _commit(repo, "base")


def _write_wiki(repo: Path, pages: dict[str, str], index: str | None = None, log: str = LOG) -> None:
    """The wiki directory: SCHEMA.md, index.md, log.md and `pages` ({wiki-relative path: content})."""
    _write(repo, f"{WIKI}/SCHEMA.md", SCHEMA)
    _write(repo, f"{WIKI}/index.md", index if index is not None else _index_for(pages))
    _write(repo, f"{WIKI}/log.md", log)
    for rel, text in pages.items():
        _write(repo, f"{WIKI}/{rel}", text)


def _fresh(parent: Path) -> Path:
    """An empty repository with one commit, for `factory init` to scaffold."""
    repo = parent / "fresh"
    _write(repo, "README.md", "# Fresh\n")
    git(repo, "init", "-q", "-b", "main")
    _commit(repo, "base")
    return repo


def _check(repo: Path, cfg, ref: str = "HEAD"):
    from factory import wiki                     # the module arrives with this task
    return wiki.check(repo, cfg, ref)


def _errors(report) -> list[str]:
    """The report's errors as text, whatever its entries are."""
    return [str(error) for error in report.errors]


def _stale_pages(report) -> dict[str, list[str]]:
    """The report's stale pages as {page: commits}, whether it maps pages to commits or lists them."""
    raw = report.stale
    if hasattr(raw, "items"):
        return {str(page): [str(sha) for sha in commits] for page, commits in raw.items()}
    pages: dict[str, list[str]] = {}
    for entry in raw:
        page, commits = (entry.page, entry.commits) if hasattr(entry, "page") else entry
        pages[str(page)] = [str(sha) for sha in commits]
    return pages


def _stale_commits(report, page_token: str) -> list[str]:
    """The commits reported for the stale page whose path contains `page_token`."""
    for page, commits in _stale_pages(report).items():
        if page_token in page:
            return commits
    pytest.fail(f"{page_token} is not reported stale: {_stale_pages(report)}")


def _assert_commits(commits: list[str], *expected: str) -> None:
    """The reported commits are exactly `expected` (reported shas may be short or full)."""
    assert len(commits) == len(expected), (commits, expected)
    for sha in expected:
        assert sum(c.startswith(sha[:7]) for c in commits) == 1, (commits, sha)


def test_a_well_formed_wiki_passes_the_check(tmp_path):
    """Every .md file under the wiki directory is a page except SCHEMA.md, index.md and log.md, and
    each page carries frontmatter — title, one of the five kinds, non-empty sources, a `verified`
    commit — with one index line. Nothing outside the wiki is a page, so the check reports nothing."""
    repo, base = _wiki_repo(tmp_path)
    _write_wiki(repo, _base_pages(base))
    _commit(repo, "the wiki")
    report = _check(repo, C.load(repo))
    assert _errors(report) == []
    assert _stale_pages(report) == {}


def test_pages_missing_from_the_index_and_broken_links_are_errors(tmp_path):
    """A page index.md doesn't link to, a page it links to more than once, and a link — in the index
    or in a page — that resolves to neither a wiki page nor a repository file, are errors. The check
    reads the files as they are: the crew checks before committing, so nothing here is committed."""
    repo, base = _wiki_repo(tmp_path)
    pages = _base_pages(base)
    pages["modules/unlisted.md"] = _page("Unlisted", "module", ["src/thing.py"], base, "No index line.")
    pages["modules/double.md"] = _page("Double", "module", ["src/other.py"], base, "Linked twice.")
    pages["overview.md"] = _page("Overview", "overview", ["src/thing.py", "task:demo-t01"], base,
                                 "See [nowhere](concepts/nowhere.md).")
    linked = {rel: text for rel, text in pages.items() if rel != "modules/unlisted.md"}
    _write_wiki(repo, pages,
                index=_index_for(linked, "- [Double again](modules/double.md)",
                                 "- [Ghost](modules/ghost.md)"))
    errors = _errors(_check(repo, C.load(repo)))
    assert any("unlisted" in e and "index" in e for e in errors), errors
    assert any("double" in e and re.search(r"twice|two times|2 times|more than once|multiple|duplicat"
                                           r"|repeat", e, re.I) for e in errors), errors
    assert any("ghost" in e for e in errors), errors            # a link in index.md
    assert any("nowhere" in e for e in errors), errors          # a link in a page


def test_bad_frontmatter_and_missing_sources_are_errors(tmp_path):
    """A page needs frontmatter with title, kind, sources and verified — sources that are there: a
    repository path that exists at the ref (not merely in the worktree), and a task that is in the
    plans. A `verified` commit that doesn't exist is an error too."""
    repo, base = _wiki_repo(tmp_path)
    pages = _base_pages(base)
    pages["modules/none.md"] = "# Just prose\n\nNo frontmatter at all.\n"
    pages["modules/broken-yaml.md"] = "---\ntitle: [unclosed\nkind: module\n---\nBody.\n"
    pages["modules/no-title.md"] = f"---\nkind: module\nsources: [src/thing.py]\nverified: {base}\n---\nBody.\n"
    pages["modules/no-kind.md"] = f"---\ntitle: No kind\nsources: [src/thing.py]\nverified: {base}\n---\nBody.\n"
    pages["modules/no-verified.md"] = "---\ntitle: No verified\nkind: module\nsources: [src/thing.py]\n---\nBody.\n"
    pages["modules/essay.md"] = _page("Essay", "essay", ["src/thing.py"], base, "An unknown kind.")
    pages["modules/empty-sources.md"] = _page("Empty", "module", [], base, "Nothing grounds it.")
    pages["modules/missing-source.md"] = _page("Missing", "module", ["src/nope.py"], base,
                                               "A vanished source.")
    pages["modules/worktree-only.md"] = _page("Worktree", "module", ["src/uncommitted.py"], base,
                                              "Never committed.")
    pages["modules/unknown-task.md"] = _page("Unknown task", "module", ["task:demo-t99"], base,
                                             "Not in the plans.")
    pages["modules/bad-verified.md"] = _page("Bad verified", "module", ["src/thing.py"], "deadbeef" * 5,
                                            "Nope.")
    _write_wiki(repo, pages)                 # the default index links every page exactly once
    _commit(repo, "the wiki")
    _write(repo, "src/uncommitted.py", "only in the worktree\n")     # sources are checked at the ref
    errors = _errors(_check(repo, C.load(repo)))
    for page in ("modules/none.md", "modules/broken-yaml.md"):
        assert any(page in e and "frontmatter" in e for e in errors), errors
    for page in ("modules/no-title.md", "modules/no-kind.md", "modules/no-verified.md",
                 "modules/essay.md", "modules/empty-sources.md", "modules/bad-verified.md"):
        assert any(page in e for e in errors), errors
    assert any("missing-source" in e and "nope.py" in e for e in errors), errors
    assert any("worktree-only" in e for e in errors), errors
    assert any("unknown-task" in e and "demo-t99" in e for e in errors), errors


def test_pages_whose_sources_changed_since_verified_are_stale(tmp_path):
    """A page is stale when a commit after its `verified` commit, up to the ref, changed one of its
    sources: the check names the commits, only for the pages whose sources changed. A `task:` source
    never goes stale, re-verifying against the new tip clears a page, and a page's own commit — or a
    commit touching nothing it cites — never makes it stale."""
    repo, base = _wiki_repo(tmp_path)
    _write_wiki(repo, _base_pages(base))
    wiki_sha = _commit(repo, "the wiki")
    assert _stale_pages(_check(repo, C.load(repo), wiki_sha)) == {}   # nothing changed since `verified`

    _write(repo, "src/thing.py", "thing = 2\n")
    thing_sha = _commit(repo, "touch thing")
    _write(repo, "src/other.py", "other = 2\n")
    other_sha = _commit(repo, "touch other")

    report = _check(repo, C.load(repo))                      # the default ref is HEAD
    _assert_commits(_stale_commits(report, "modules/thing.md"), thing_sha)
    _assert_commits(_stale_commits(report, "concepts/idea.md"), other_sha)
    _assert_commits(_stale_commits(report, "overview.md"), thing_sha)
    for fresh in ("decisions/choice.md", "roles/planner.md", "roles/verifier.md"):
        assert not any(fresh in page for page in _stale_pages(report)), _stale_pages(report)

    # the crew re-verifies the overview against the new tip: it stops being stale, and the pages it
    # did not re-verify stay stale
    _write(repo, f"{WIKI}/overview.md", _base_pages(other_sha)["overview.md"])
    _commit(repo, "re-verify the overview")
    report = _check(repo, C.load(repo))
    assert not any("overview" in page for page in _stale_pages(report)), _stale_pages(report)
    _assert_commits(_stale_commits(report, "modules/thing.md"), thing_sha)


def test_size_caps_and_log_heading_format(tmp_path):
    """index.md holds at most 8,000 characters, a role page 3,000, any other page 20,000 — one
    character over is an error. log.md's headings are `## [YYYY-MM-DD] ingest | …` or
    `## [YYYY-MM-DD] lint | …`, and nothing else."""
    repo, base = _wiki_repo(tmp_path)
    big = _page("Big", "concept", ["src/other.py"], base, "A long page.")
    pages = _base_pages(base)
    pages["concepts/big.md"] = _sized(big, 20_000)
    pages["roles/planner.md"] = _sized(pages["roles/planner.md"], 3_000)
    _write_wiki(repo, pages, index=_sized(_index_for(pages), 8_000))
    _commit(repo, "the wiki at its caps")
    assert _errors(_check(repo, C.load(repo))) == []          # exactly at the caps is fine

    pages["concepts/big.md"] = _sized(big, 20_001)
    pages["roles/planner.md"] = _sized(pages["roles/planner.md"], 3_001)
    _write_wiki(repo, pages, index=_sized(_index_for(pages), 8_001))
    _commit(repo, "one over the caps")
    errors = _errors(_check(repo, C.load(repo)))
    assert len(errors) == 3, errors                            # one error per oversized file
    for over in ("index.md", "planner.md", "big.md"):
        assert any(over in e for e in errors), errors

    _write(repo, f"{WIKI}/log.md",
           "## [2026-11-05] ingest | task:demo-t01\n"       # a good ingest entry
           "## [2026-12-01] lint | 3 pages\n"               # a good lint entry
           "## [2026-11-05] audit | 3 pages\n"              # an operation the log never records
           "## yesterday lint | pages\n"                     # not a bracketed date
           "## Notes on the pages\n")                       # prose, not an entry
    _commit(repo, "a bad log")
    errors = _errors(_check(repo, C.load(repo)))
    for token in ("audit", "yesterday", "Notes on"):
        assert any("log.md" in e and token in e for e in errors), errors


def test_init_with_wiki_writes_the_schema_index_log_and_config(tmp_path, monkeypatch, capsys):
    """`factory init --wiki DIR` writes DIR/SCHEMA.md, DIR/index.md and DIR/log.md from
    factory/templates/wiki/, keeping existing files unless --force, and sets `wiki: DIR` in the
    config it writes — appending the line to a config that has none. A plain `factory init` leaves
    the wiki off, and what init scaffolds passes the check it ships with."""
    from factory.cli import main

    repo = _fresh(tmp_path)
    monkeypatch.chdir(repo)
    capsys.readouterr()
    assert main(["init", "--wiki", WIKI, "--no-skills"]) == 0
    for name in ("SCHEMA.md", "index.md", "log.md"):
        shipped = PACKAGE / "templates" / "wiki" / name
        assert shipped.is_file(), f"factory/templates/wiki/{name} is missing"
        assert (repo / WIKI / name).read_text() == shipped.read_text()
    assert re.search(r"^wiki: ", (repo / C.CONFIG_PATH).read_text(), re.M)
    assert C.load(repo).wiki == WIKI
    assert _errors(_check(repo, C.load(repo))) == []

    (repo / WIKI / "index.md").write_text("ours\n")
    assert main(["init", "--wiki", WIKI, "--no-skills"]) == 0
    assert (repo / WIKI / "index.md").read_text() == "ours\n"        # kept, as init keeps every file
    assert main(["init", "--wiki", WIKI, "--no-skills", "--force"]) == 0
    assert (repo / WIKI / "index.md").read_text() == \
        (PACKAGE / "templates" / "wiki" / "index.md").read_text()
    assert C.load(repo).wiki == WIKI                                 # the config it writes keeps the key

    plain = _fresh(tmp_path / "plain")                               # a plain init: the wiki stays off
    monkeypatch.chdir(plain)
    assert main(["init", "--no-skills"]) == 0
    assert C.load(plain).wiki is None and not (plain / WIKI).exists()

    other = _fresh(tmp_path / "other")                               # a config the repository brought along
    _write(other, ".factory/config.yaml", "name: demo\n")
    monkeypatch.chdir(other)
    assert main(["init", "--wiki", "notes/wiki", "--no-skills"]) == 0
    text = (other / C.CONFIG_PATH).read_text()
    assert "name: demo" in text and re.search(r"^wiki: ", text, re.M)
    assert C.load(other).wiki == "notes/wiki"
    assert (other / "notes/wiki/log.md").is_file()


def test_wiki_check_command_exit_codes(tmp_path, repo, home, monkeypatch, capsys):
    """`factory wiki check` prints each error and each stale page with the commits that made it
    stale: exit 1 on any error, 0 when only pages are stale — stale pages alone don't fail — and 2,
    saying so, with no `wiki` configured. `--ref` moves the end of the staleness range (HEAD by
    default)."""
    from factory.cli import main

    monkeypatch.chdir(repo)                                 # the demo repository configures no wiki
    assert main(["wiki", "check"]) == 2
    said = capsys.readouterr()
    text = (said.out + said.err).lower()
    assert "wiki" in text and re.search(r"no ['\"`]?wiki|not configured|isn'?t configured|unset"
                                        r"|missing|without", text), text

    broken, base = _wiki_repo(tmp_path)
    pages = _base_pages(base)
    pages["modules/unlisted.md"] = _page("Unlisted", "module", ["src/thing.py"], base, "No index line.")
    pages["modules/bad-verified.md"] = _page("Bad", "module", ["src/thing.py"], "deadbeef" * 5, "Nope.")
    _write_wiki(broken, pages,
                index=_index_for({rel: page for rel, page in pages.items()
                                  if rel != "modules/unlisted.md"}))
    monkeypatch.chdir(broken)
    assert main(["wiki", "check"]) == 1
    out = capsys.readouterr()
    out = out.out + out.err
    assert "unlisted" in out and "bad-verified" in out          # every error is printed

    stale, base = _wiki_repo(tmp_path / "stale")
    _write_wiki(stale, _base_pages(base))
    wiki_sha = _commit(stale, "the wiki")
    _write(stale, "src/thing.py", "thing = 2\n")
    touch_sha = _commit(stale, "touch thing")
    monkeypatch.chdir(stale)
    assert main(["wiki", "check"]) == 0                          # stale pages alone don't fail
    out = capsys.readouterr()
    out = out.out + out.err
    assert "thing.md" in out and touch_sha[:7] in out           # the page, with the commit that staled it
    assert main(["wiki", "check", "--ref", wiki_sha]) == 0      # before the change, nothing is stale
    said = capsys.readouterr()
    assert touch_sha[:7] not in said.out + said.err
