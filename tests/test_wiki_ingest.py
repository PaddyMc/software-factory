"""The knowledge crew's ingest loop (wiki-t03).

`factory wiki ingest PATH…` runs the ingester over the repository's code paths and docs. It works in
a standing worktree on the `factory-wiki` branch — never in the checkout it was run from — where the
ingester may write only wiki pages (never SCHEMA.md), and each PATH is one ingest: the change must
pass the wiki check and the loop's own conditions before it is committed as `wiki: ingest <path>` and
pushed to one standing PR against the base. A failure goes back to the ingester with the errors, at
most three times, and every ingest is recorded in the `wiki_runs` table with its outcome, sha, PR and
cost, its transcript under $FACTORY_HOME/transcripts/wiki/ and the run's log in logs/wiki.log.
"""

import datetime as dt
import json
import re
import sqlite3
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

import factory
from conftest import DEMO_CONFIG, git
from fake_model import ScriptedModel, call
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from factory import agents, wiki
from factory import config as C
from factory.cli import main
from factory.db import open_db

WIKI = "docs/wiki"
TODAY = dt.date.today().isoformat()
FACTORY = Path(factory.__file__).resolve().parent
COLUMNS = ("id", "op", "source", "started_at", "ended_at", "outcome", "attempts", "sha", "branch",
           "pr_url", "report", "steps", "tokens_in", "tokens_out", "cost_usd")

# The wiki the crew keeps, and the page it files for each source it is given: (page, title, kind).
SCHEMA = "# Wiki schema\n\nEvery page carries the frontmatter the check asks for.\n"
BASE_ENTRY = "## [2026-11-05] ingest | src/legacy.md\n"       # an earlier entry every ingest must keep
PAGES = {"src/thing.py": ("modules/thing.md", "Thing", "module"),
         "src/other.py": ("modules/other.md", "Other", "module")}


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


def _index(sources: list[str]) -> str:
    """index.md: the overview page, then one line per page the crew filed for `sources`."""
    lines = ["# The repository wiki", "", "- [Overview](overview.md)"]
    lines += [f"- [{PAGES[s][1]}]({PAGES[s][0]})" for s in sources]
    return "\n".join(lines) + "\n"


def _log(sources: list[str]) -> str:
    """log.md: the earlier entry, then one `## [<today>] ingest | <path>` entry per ingest, in order."""
    return BASE_ENTRY + "".join(f"## [{TODAY}] ingest | {s}\n" for s in sources)


def _ingest_script(source: str, tip: str, done: list[str] = ()) -> list:
    """The INGESTER's script for one source: read the index, file a page grounded in the source and
    verified at the base's tip, link it from the index, and append the day's log entry."""
    rel, title, kind = PAGES[source]
    page = _page(title, kind, [source], tip, f"The {title} module. See [the overview](../overview.md).\n")
    return [call("read_file", path=f"{WIKI}/index.md"),
            call("write_file", path=f"{WIKI}/{rel}", content=page),
            call("write_file", path=f"{WIKI}/index.md", content=_index([*done, source])),
            call("write_file", path=f"{WIKI}/log.md", content=_log([*done, source])),
            AIMessage(f"Filed {WIKI}/{rel} from {source}.")]


@dataclass
class Crew:
    """A repository whose wiki the crew keeps, its bare `origin`, the fake gh's state file, and the
    base commit its standing branch grows from."""

    repo: Path
    origin: Path
    gh: Path
    base: str

    def state(self) -> dict:
        """The fake gh's state: its recorded calls, PRs and labels. It writes the state file on its
        first call, so a run that never called gh has none — and so no PR."""
        if not self.gh.exists():
            return {}
        return json.loads(self.gh.read_text())

    def prs(self) -> dict:
        return self.state().get("prs", {})

    def calls(self) -> list:
        return self.state().get("calls", [])

    def fetch(self) -> None:
        git(self.repo, "fetch", "-q", "origin")

    def ref(self, name: str) -> str | None:
        """The sha `name` resolves to in the repository (origin/… after a fetch), or None."""
        p = subprocess.run(["git", "rev-parse", "--verify", "--quiet", name], cwd=self.repo,
                           capture_output=True, text=True)
        return p.stdout.strip() or None

    def at(self, ref: str, path: str) -> str:
        """A file's content as it is in `ref` (origin/factory-wiki for what the crew pushed)."""
        p = subprocess.run(["git", "show", f"{ref}:{path}"], cwd=self.repo, capture_output=True, text=True)
        assert p.returncode == 0, f"{path} is not in {ref}: {p.stderr}"
        return p.stdout

    def subjects(self, ref: str, since: str | None = None) -> list[str]:
        """The commit subjects `ref` holds, newest first, optionally only those `since` doesn't."""
        p = subprocess.run(["git", "log", "--format=%s", ref] + ([f"^{since}"] if since else []),
                           cwd=self.repo, capture_output=True, text=True)
        assert p.returncode == 0, p.stderr
        return p.stdout.splitlines()

    def changed(self, since: str, ref: str = "origin/factory-wiki") -> list[str]:
        """The files `ref` changed since `since`."""
        p = subprocess.run(["git", "diff", "--name-only", f"{since}..{ref}"], cwd=self.repo,
                           capture_output=True, text=True)
        assert p.returncode == 0, p.stderr
        return p.stdout.split()


def _build_crew(where: Path) -> Crew:
    """Build the crew's repository: `wiki: docs/wiki` configured, sources under src/, a wiki whose
    overview page a later commit made stale (so the check reports a stale page), pushed to a bare
    `origin` the crew pushes the standing branch to. The standing PR's state file is left to the
    caller, who has the fake gh on its PATH."""
    repo, origin = where / "crew", where / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    _write(repo, "src/thing.py", "thing = 1\n")
    _write(repo, "src/other.py", "other = 1\n")
    _write(repo, ".factory/config.yaml", f"wiki: {WIKI}\n")
    _write(repo, f"{WIKI}/SCHEMA.md", SCHEMA)
    _write(repo, f"{WIKI}/index.md", _index([]))
    _write(repo, f"{WIKI}/log.md", _log([]))
    first = _commit(repo, "sources and the wiki")
    _write(repo, f"{WIKI}/overview.md",
           _page("Overview", "overview", ["src/thing.py"], first, "What this repository is.\n"))
    _commit(repo, "the overview page")
    _write(repo, "src/thing.py", "thing = 2\n")            # a source change: the overview page goes stale
    base = _commit(repo, "touch thing")
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-q", "-u", "origin", "main")
    return Crew(repo=repo, origin=origin, gh=Path(), base=base)


@pytest.fixture
def crew(tmp_path, home, fake_gh, monkeypatch) -> Crew:
    """The crew's repository, with the fake gh on PATH and the fake provider keyed, so the command may
    check keys for whichever model it resolves the ingester to."""
    built = _build_crew(tmp_path)
    monkeypatch.setenv("FAKE_API_KEY", "x")
    monkeypatch.setitem(agents.PROVIDER_KEYS, "fake", "FAKE_API_KEY")
    monkeypatch.setenv("OPENROUTER_API_KEY", "x")
    monkeypatch.chdir(built.repo)
    return Crew(repo=built.repo, origin=built.origin, gh=fake_gh, base=built.base)


class Ingesting(ScriptedModel):
    """The ingester's scripts keyed by source: each model call plays the script for the source the
    ingester's message names, so one `factory wiki ingest A B` answers A then B, and a retry that
    comes back with the check's errors replays the same script."""

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        text = "\n".join(str(m.content) for m in messages)
        scripts = self.plays.get("_scripts") or []
        for source, script in scripts:
            if source in text or Path(source).name in text:
                self.plays["INGESTER"] = script
                break
        else:
            self.plays["INGESTER"] = scripts[0][1] if scripts else [AIMessage("Nothing to file.")]
        return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)


def _crew_model(monkeypatch, scripts: dict[str, list]) -> dict:
    """The scripted model the crew's runs use, with one INGESTER script per source. Its `plays` sink
    records every model call (as `_calls`) and every agent's tools (as `_tools`)."""
    plays = {"_scripts": list(scripts.items()), "_calls": []}
    monkeypatch.setattr(agents, "build_model", lambda spec: Ingesting(plays=plays))
    return plays


def _ingest(monkeypatch, scripts: dict[str, list], *args: str):
    """Run `factory wiki ingest` with the ingester scripted for each source, returning its plays sink
    and the command's exit code."""
    return (_crew_model(monkeypatch, scripts),
            main(["wiki", "ingest", "--model", "fake:ingester", *args]))


def _runs(home) -> list:
    """The wiki_runs rows the crew's ingests recorded, oldest first."""
    return open_db(home).conn.execute("SELECT * FROM wiki_runs ORDER BY id").fetchall()


def _events(home) -> list[dict]:
    """Every recorded event of the crew's runs, from $FACTORY_HOME/transcripts/wiki/."""
    out = []
    directory = home / "transcripts" / "wiki"
    files = sorted(p for p in directory.iterdir() if p.is_file()) if directory.is_dir() else []
    for path in files:
        for line in path.read_text().splitlines():
            if not line.strip():
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                out.append({"type": "text", "content": line})
    assert out, f"no transcript recorded under {directory}"
    return out


def _shown(events, *without: str) -> str:
    """What the transcripts show the ingester was told, leaving out the event kinds named."""
    return "\n".join(str(e.get("content", "")) for e in events if e.get("type") not in without)


def _merge_pr(crew: Crew, url: str) -> None:
    """Merge a PR through the fake gh, as GitHub would: its head merges into its base in the bare
    origin, and the PR is marked merged."""
    number = url.rsplit("/", 1)[-1]
    p = subprocess.run(["gh", "api", f"repos/demo/demo/pulls/{number}/merge", "-X", "PUT",
                        "-f", "merge_method=merge"], cwd=crew.repo, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr or p.stdout
    assert "merged" in p.stdout, p.stdout


def _clone_at(crew: Crew, tmp_path: Path, ref: str) -> Path:
    """A clone of the crew's repository checked out at `ref`, to read and check what it pushed."""
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", "--no-hardlinks", str(crew.repo), str(clone)], check=True)
    subprocess.run(["git", "-C", str(clone), "checkout", "-q", ref], check=True)
    return clone


def test_ingesting_a_path_commits_wiki_pages_and_opens_the_standing_pr(crew, home, tmp_path,
                                                                      monkeypatch, capsys):
    """One PATH is one ingest: the ingester files a page for it, grounded in the source and verified at
    the base's tip, links it and appends exactly one log entry, keeping the earlier ones. The change
    passes the wiki check and touches nothing outside the wiki, so it is committed as
    `wiki: ingest <path>` on the standing branch and pushed, and one standing PR opens against the
    base — its title counting the updates, its body carrying the commit, the check's stale pages and
    what merging publishes. The ingester's system prompt carries SCHEMA.md and index.md, its message
    the source and the base's tip, and the run is recorded with its outcome, sha, PR and cost."""
    plays, code = _ingest(monkeypatch, {"src/thing.py": _ingest_script("src/thing.py", crew.base)},
                          "src/thing.py")
    assert code == 0, capsys.readouterr()
    crew.fetch()

    # the standing branch holds one commit, and it changed only wiki files
    assert crew.subjects("origin/factory-wiki", "origin/main") == ["wiki: ingest src/thing.py"]
    assert sorted(crew.changed("origin/main")) == [f"{WIKI}/index.md", f"{WIKI}/log.md",
                                                   f"{WIKI}/modules/thing.md"]
    page = crew.at("origin/factory-wiki", f"{WIKI}/modules/thing.md")
    assert "title: Thing" in page and "kind: module" in page
    assert "sources: [src/thing.py]" in page and f"verified: {crew.base}" in page
    assert "- [Thing](modules/thing.md)" in crew.at("origin/factory-wiki", f"{WIKI}/index.md")
    log = crew.at("origin/factory-wiki", f"{WIKI}/log.md")
    assert BASE_ENTRY in log and log.count(f"## [{TODAY}] ingest | src/thing.py") == 1
    assert len([line for line in log.splitlines() if line.startswith("## [")]) == 2

    # what it committed passes the check, and the stale page it reports is the one the PR names
    tree = _clone_at(crew, tmp_path, "factory-wiki")
    report = wiki.check(tree, C.load(tree))
    assert [str(e) for e in report.errors] == []
    assert any("overview.md" in str(p) for p in report.stale), report.stale

    # the standing PR: against the base, titled with the count of updates, its body carrying the
    # commit, the stale page and what merging publishes
    assert list(crew.prs()) == ["factory-wiki"]
    pr = crew.prs()["factory-wiki"]
    assert pr["base"] == "main" and pr["state"] == "OPEN"
    assert pr["title"] == "factory wiki: 1 updates"
    body = pr["body"]
    assert "ingest" in body and "src/thing.py" in body
    assert f"Filed {WIKI}/modules/thing.md" in body            # the agent's final message, first line
    assert "overview.md" in body                              # the check's stale pages
    assert "publish" in body.lower() and "task agent" in body.lower() and "merg" in body.lower()

    # the run is recorded, with its outcome, the pushed sha, the PR and its cost
    rows = _runs(home)
    assert [r["source"] for r in rows] == ["src/thing.py"]
    row = rows[0]
    assert row["op"] == "ingest" and row["branch"] == "factory-wiki" and row["attempts"] == 1
    assert row["outcome"] not in ("refused", "no_change")
    assert row["sha"] == crew.ref("origin/factory-wiki") and row["pr_url"] == pr["url"]
    assert (row["cost_usd"] or 0) == 0 and row["steps"] >= 1          # the scripted model spends nothing
    assert row["started_at"] and row["ended_at"]

    # the ingester's prompt carried SCHEMA.md and index.md, and its message the source and the tip
    events = _events(home)
    system = _shown(events, "human", "ai", "tool", "text")
    assert "You are the INGESTER" in system and "SCHEMA.md" in system and "Wiki schema" in system
    assert "index.md" in system and "# The repository wiki" in system
    told = _shown(events, "system", "ai")
    assert "src/thing.py" in told and (crew.base in told or crew.base[:7] in told)
    assert (home / "logs" / "wiki.log").is_file() and (home / "logs" / "wiki.log").stat().st_size

    # the crew worked in its own worktree, which is gone, and the checkout it ran from is untouched
    assert not (home / "worktrees" / "factory-wiki").exists()
    status = subprocess.run(["git", "status", "--porcelain"], cwd=crew.repo, capture_output=True, text=True)
    assert status.stdout == "", status.stdout
    assert not (crew.repo / WIKI / "modules").exists()


def test_a_second_ingest_adds_a_commit_to_the_open_standing_pr(crew, home, monkeypatch, capsys):
    """A second `factory wiki ingest` adds its commit to the branch and updates the PR that is already
    open: one PR, created once, carrying both ingests' commits in order, with a row per ingest."""
    assert _ingest(monkeypatch, {"src/thing.py": _ingest_script("src/thing.py", crew.base)},
                   "src/thing.py")[1] == 0
    first = crew.prs()["factory-wiki"]
    assert _ingest(monkeypatch, {"src/other.py": _ingest_script("src/other.py", crew.base,
                                                               done=["src/thing.py"])},
                   "src/other.py")[1] == 0
    crew.fetch()

    assert crew.subjects("origin/factory-wiki", "origin/main") == [
        "wiki: ingest src/other.py", "wiki: ingest src/thing.py"]
    assert "- [Other](modules/other.md)" in crew.at("origin/factory-wiki", f"{WIKI}/index.md")
    assert "sources: [src/other.py]" in crew.at("origin/factory-wiki", f"{WIKI}/modules/other.md")
    log = crew.at("origin/factory-wiki", f"{WIKI}/log.md")
    assert log.count(f"## [{TODAY}] ingest |") == 2 and BASE_ENTRY in log

    # the standing PR is updated, not opened again
    prs = crew.prs()
    assert len(prs) == 1 and prs["factory-wiki"]["url"] == first["url"]
    assert prs["factory-wiki"]["base"] == "main"
    assert re.fullmatch(r"factory wiki: \d+ updates", prs["factory-wiki"]["title"])
    creates = [c for c in crew.calls() if c[:2] == ["pr", "create"] and "factory-wiki" in c]
    assert len(creates) == 1

    rows = _runs(home)
    assert [r["source"] for r in rows] == ["src/thing.py", "src/other.py"]
    assert [r["sha"] for r in rows] == [crew.ref("origin/factory-wiki~1"), crew.ref("origin/factory-wiki")]


def test_two_paths_are_two_ingests_in_order(crew, home, monkeypatch, capsys):
    """Every PATH is one ingest, in the order given, each with its own commit and its own row, and the
    standing PR counts them all."""
    scripts = {"src/thing.py": _ingest_script("src/thing.py", crew.base),
               "src/other.py": _ingest_script("src/other.py", crew.base, done=["src/thing.py"])}
    assert _ingest(monkeypatch, scripts, "src/thing.py", "src/other.py")[1] == 0
    crew.fetch()
    assert crew.subjects("origin/factory-wiki", "origin/main") == [
        "wiki: ingest src/other.py", "wiki: ingest src/thing.py"]
    rows = _runs(home)
    assert [r["source"] for r in rows] == ["src/thing.py", "src/other.py"]
    assert all(r["op"] == "ingest" for r in rows)
    pr = crew.prs()["factory-wiki"]
    assert pr["title"] == "factory wiki: 2 updates"
    assert "src/thing.py" in pr["body"] and "src/other.py" in pr["body"] and "ingest" in pr["body"]


def test_after_the_standing_pr_merges_the_branch_starts_again_from_the_base(crew, home, monkeypatch,
                                                                           capsys):
    """Once the standing PR merges, the next ingest starts the branch again at the base's tip — the
    merged wiki comes with the base — and opens a new standing PR for what follows."""
    assert _ingest(monkeypatch, {"src/thing.py": _ingest_script("src/thing.py", crew.base)},
                   "src/thing.py")[1] == 0
    url = crew.prs()["factory-wiki"]["url"]
    _merge_pr(crew, url)
    assert crew.prs()["factory-wiki"]["state"] == "MERGED"
    git(crew.repo, "fetch", "-q", "origin")
    git(crew.repo, "merge", "-q", "--ff-only", "origin/main")     # the base moves to the merge
    tip = git(crew.repo, "rev-parse", "HEAD")

    assert _ingest(monkeypatch, {"src/other.py": _ingest_script("src/other.py", tip,
                                                               done=["src/thing.py"])},
                   "src/other.py")[1] == 0
    crew.fetch()

    assert crew.subjects("origin/factory-wiki", "origin/main") == ["wiki: ingest src/other.py"]
    assert crew.ref("origin/factory-wiki^") == crew.ref("origin/main")    # it starts at the base's tip
    assert "title: Thing" in crew.at("origin/factory-wiki", f"{WIKI}/modules/thing.md")   # merged in
    assert "title: Other" in crew.at("origin/factory-wiki", f"{WIKI}/modules/other.md")    # newly filed

    prs = crew.prs()
    assert list(prs) == ["factory-wiki"]
    assert prs["factory-wiki"]["state"] == "OPEN" and prs["factory-wiki"]["url"] != url
    assert prs["factory-wiki"]["base"] == "main"
    creates = [c for c in crew.calls() if c[:2] == ["pr", "create"] and "factory-wiki" in c]
    assert len(creates) == 2                      # the merged PR, then a new standing PR
    assert [r["source"] for r in _runs(home)] == ["src/thing.py", "src/other.py"]


def test_the_standing_branch_is_rebased_onto_the_base_first(crew, monkeypatch, capsys):
    """When the standing PR is open and the base has moved, the branch is rebased onto the base's tip
    before the ingest runs: its commits sit in order on the new tip, and the PR stays the one PR."""
    assert _ingest(monkeypatch, {"src/thing.py": _ingest_script("src/thing.py", crew.base)},
                   "src/thing.py")[1] == 0
    url = crew.prs()["factory-wiki"]["url"]
    _write(crew.repo, "src/other.py", "other = 2\n")             # the base moves on
    tip = _commit(crew.repo, "touch other")
    git(crew.repo, "push", "-q", "origin", "main")

    assert _ingest(monkeypatch, {"src/other.py": _ingest_script("src/other.py", tip,
                                                               done=["src/thing.py"])},
                   "src/other.py")[1] == 0
    crew.fetch()

    assert crew.subjects("origin/factory-wiki", "origin/main") == [
        "wiki: ingest src/other.py", "wiki: ingest src/thing.py"]
    assert crew.ref("origin/factory-wiki~2") == crew.ref("origin/main")   # rebased onto the new tip
    assert f"verified: {tip}" in crew.at("origin/factory-wiki", f"{WIKI}/modules/other.md")
    assert list(crew.prs()) == ["factory-wiki"]
    assert crew.prs()["factory-wiki"]["url"] == url      # updated, not opened again


def test_the_ingester_cannot_write_outside_the_wiki_or_edit_the_schema(crew, home, monkeypatch, capsys):
    """The ingester gets read tools over the worktree and write tools that refuse any path outside the
    wiki directory — and SCHEMA.md inside it — and no run tool. Both refusals are recorded, neither
    file changes, and the ingest that stays inside the wiki still commits."""
    script = [call("write_file", path="src/thing.py", content="hacked = 1\n"),        # outside the wiki
              call("write_file", path=f"{WIKI}/SCHEMA.md", content="# Hacked\n"),     # the schema
              call("write_file", path=f"{WIKI}/modules/thing.md",
                   content=_page("Thing", "module", ["src/thing.py"], crew.base,
                                 "The Thing module. See [the overview](../overview.md).\n")),
              call("write_file", path=f"{WIKI}/index.md", content=_index(["src/thing.py"])),
              call("write_file", path=f"{WIKI}/log.md", content=_log(["src/thing.py"])),
              AIMessage("Filed the thing page.")]
    plays, code = _ingest(monkeypatch, {"src/thing.py": script}, "src/thing.py")
    assert code == 0, capsys.readouterr()
    crew.fetch()

    # its tools: reads and writes over the worktree, and no run tool
    names = {name for bound in plays["_tools"] for name in bound}
    assert "run" not in names and {"read_file", "write_file"} <= names

    # the two writes outside its scope were refused, and neither file changed
    refused = [e for e in _events(home)
               if e.get("type") == "tool" and str(e.get("content", "")).startswith("refused")]
    said = "\n".join(str(e.get("content", "")) for e in refused)
    assert len(refused) == 2, [str(e.get("content")) for e in refused]
    assert "src/thing.py" in said and "SCHEMA" in said
    assert crew.subjects("origin/factory-wiki", "origin/main") == ["wiki: ingest src/thing.py"]
    assert sorted(crew.changed("origin/main")) == [f"{WIKI}/index.md", f"{WIKI}/log.md",
                                                   f"{WIKI}/modules/thing.md"]
    assert crew.at("origin/factory-wiki", "src/thing.py") == "thing = 2\n"
    assert crew.at("origin/factory-wiki", f"{WIKI}/SCHEMA.md") == SCHEMA


def test_an_ingest_that_keeps_failing_the_check_is_refused_and_not_committed(crew, home, monkeypatch,
                                                                            capsys):
    """A change that fails the check goes back to the ingester with the errors, for at most three
    attempts in all; then the ingest is recorded `refused` with the errors, and nothing is committed
    and no PR opened."""
    bad = _page("Bad", "module", ["src/thing.py"], "deadbeef" * 5, "A page no commit verifies.\n")
    script = [call("write_file", path=f"{WIKI}/modules/bad.md", content=bad),
              AIMessage("Filed a page the check refuses.")]
    code = _ingest(monkeypatch, {"src/thing.py": script}, "src/thing.py")[1]
    said = capsys.readouterr()
    assert code != 2, said.out + said.err                  # 2 is the no-wiki refusal

    rows = _runs(home)
    assert [r["source"] for r in rows] == ["src/thing.py"]
    row = rows[0]
    assert row["outcome"] == "refused" and row["attempts"] == 3
    assert "does not exist" in (row["report"] or "")       # the errors, recorded with the refusal
    assert row["sha"] in (None, "") and row["pr_url"] in (None, "")

    crew.fetch()
    if crew.ref("origin/factory-wiki"):
        assert crew.subjects("origin/factory-wiki", "origin/main") == []
    assert crew.prs() == {}
    assert not (home / "worktrees" / "factory-wiki").exists()

    # the check's errors went back to the ingester, once per attempt after the first
    told = _shown(_events(home), "system", "ai")
    assert "does not exist" in told


def test_an_ingest_that_changes_nothing_is_recorded_no_change(crew, home, monkeypatch, capsys):
    """An ingest whose agent files nothing changes nothing: it is recorded `no_change`, with no commit
    and no PR."""
    code = _ingest(monkeypatch, {"src/thing.py": [AIMessage("Nothing worth filing.")]},
                   "src/thing.py")[1]
    assert code != 2, capsys.readouterr()
    rows = _runs(home)
    assert [r["source"] for r in rows] == ["src/thing.py"]
    row = rows[0]
    assert row["outcome"] == "no_change" and row["attempts"] == 1
    assert row["sha"] in (None, "") and row["pr_url"] in (None, "")
    crew.fetch()
    if crew.ref("origin/factory-wiki"):
        assert crew.subjects("origin/factory-wiki", "origin/main") == []
    assert crew.prs() == {}


def test_no_pr_commits_locally_and_pushes_nothing(crew, home, monkeypatch, capsys):
    """--no-pr commits the ingest locally and pushes nothing: no branch on the origin, no PR, and the
    row records the local sha and no PR."""
    assert _ingest(monkeypatch, {"src/thing.py": _ingest_script("src/thing.py", crew.base)},
                   "--no-pr", "src/thing.py")[1] == 0
    remote = subprocess.run(["git", "ls-remote", "--heads", str(crew.origin)],
                            capture_output=True, text=True).stdout
    assert "factory-wiki" not in remote and "refs/heads/main" in remote
    assert crew.prs() == {}

    sha = crew.ref("factory-wiki")                     # the local standing branch holds the commit
    assert sha and sha != crew.base
    assert subprocess.run(["git", "log", "-1", "--format=%s", sha], cwd=crew.repo,
                          capture_output=True, text=True).stdout.strip() == "wiki: ingest src/thing.py"
    row = _runs(home)[0]
    assert row["sha"] == sha and row["pr_url"] in (None, "")


def test_ingest_refuses_a_path_that_is_not_in_the_base(crew, home, monkeypatch, capsys):
    """A PATH that does not exist at the base's tip is refused before any agent runs: the run names it,
    nothing is committed and no PR opens."""
    plays = _crew_model(monkeypatch, {"src/nope.py": [AIMessage("nothing")]})
    code = main(["wiki", "ingest", "--model", "fake:ingester", "src/nope.py"])
    said = capsys.readouterr()
    assert code != 0 and "src/nope.py" in said.out + said.err
    assert plays["_calls"] == []                       # the ingester never ran
    crew.fetch()
    assert not crew.ref("origin/factory-wiki") and crew.prs() == {}


def test_a_rebase_conflict_stops_the_run_and_names_the_files(crew, home, monkeypatch, capsys):
    """When the standing PR is open and the base changed the same wiki file the branch did, the rebase
    conflicts: the run stops, names the files, and nothing changes — no ingest runs, the branch and its
    PR stay as they were, and the worktree is cleaned up."""
    assert _ingest(monkeypatch, {"src/thing.py": _ingest_script("src/thing.py", crew.base)},
                   "src/thing.py")[1] == 0
    url = crew.prs()["factory-wiki"]["url"]
    crew.fetch()
    before = crew.ref("origin/factory-wiki")
    _write(crew.repo, f"{WIKI}/index.md", _index([]) + "Kept by hand.\n")  # the file the branch rewrote
    _commit(crew.repo, "hand-edit the index")
    git(crew.repo, "push", "-q", "origin", "main")

    plays = _crew_model(monkeypatch, {"src/other.py": _ingest_script("src/other.py", crew.base)})
    code = main(["wiki", "ingest", "--model", "fake:ingester", "src/other.py"])
    said = capsys.readouterr()
    assert code != 0 and "index.md" in said.out + said.err    # the conflicted file is named
    assert plays["_calls"] == []                              # the ingester never ran

    crew.fetch()
    assert crew.ref("origin/factory-wiki") == before          # the branch is unchanged
    assert list(crew.prs()) == ["factory-wiki"]
    assert crew.prs()["factory-wiki"]["url"] == url
    assert not (home / "worktrees" / "factory-wiki").exists()


def test_the_base_can_be_named(crew, home, monkeypatch, capsys):
    """--base B ingests against that tip: the ingester's message names it and the pages it files are
    verified there, on a branch that starts at it."""
    older = git(crew.repo, "rev-parse", "HEAD~1")
    assert _ingest(monkeypatch, {"src/thing.py": _ingest_script("src/thing.py", older)},
                   "--base", older, "src/thing.py")[1] == 0
    crew.fetch()
    assert crew.ref("origin/factory-wiki^") == older
    assert f"verified: {older}" in crew.at("origin/factory-wiki", f"{WIKI}/modules/thing.md")
    told = _shown(_events(home), "system", "ai")
    assert older in told or older[:7] in told


def test_ingest_without_a_wiki_configured_exits_two(repo, home, monkeypatch, capsys):
    """With no `wiki` configured the command says so and exits 2, running no agent and recording
    nothing."""
    monkeypatch.chdir(repo)
    plays = _crew_model(monkeypatch, {"src/thing.py": [AIMessage("nothing")]})
    capsys.readouterr()
    assert main(["wiki", "ingest", "src/thing.py"]) == 2
    said = capsys.readouterr()
    assert "wiki" in (said.out + said.err).lower()
    assert plays["_calls"] == []
    assert _runs(home) == []


def test_the_wiki_runs_table_is_created_in_older_databases(home, tmp_path):
    """The wiki_runs table carries the run's operation, source, outcome, attempts, sha, branch, PR,
    report and cost, and opening a database from before the crew creates it."""

    def columns(path: Path) -> set[str]:
        con = sqlite3.connect(path)
        names = {row[1] for row in con.execute("PRAGMA table_info(wiki_runs)")}
        con.close()
        return names

    older = tmp_path / "older"
    older.mkdir()
    con = sqlite3.connect(older / "factory.db")
    con.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, status TEXT)")     # a database from before
    con.commit()
    con.close()
    assert columns(older / "factory.db") == set()

    for path in (home / "factory.db", older / "factory.db"):
        open_db(path.parent)
        assert set(COLUMNS) <= columns(path), path


def test_the_scripted_model_plays_ingester_scripts():
    """ScriptedModel plays the INGESTER by its prompt's opening line, as it plays the task crew's
    roles, so the crew's runs can be scripted like any other."""
    plays = {"INGESTER": [AIMessage("Filed it.")], "_calls": []}
    answer = ScriptedModel(plays=plays).invoke(
        [SystemMessage("You are the INGESTER for this repository's wiki.\n"),
         HumanMessage("Ingest src/thing.py")])
    assert answer.text == "Filed it."
    assert plays["_calls"] == [("INGESTER", 0)]


def test_the_ingester_prompt_ships_and_can_be_configured(repo, monkeypatch, capsys):
    """factory/prompts/ingester.md ships as the INGESTER's prompt with the plan's rules; a repository
    overrides it with .factory/agents/ingester.md; `ingest` is a role for models and max_steps;
    `factory prompt ingest` prints the prompt in effect; and `factory run`'s model and provider-key
    checks still cover only its flow's steps."""
    shipped = FACTORY / "prompts" / "ingester.md"
    assert shipped.is_file()
    body = shipped.read_text()
    assert "You are the INGESTER" in body
    for rule in ("index.md", "SCHEMA.md", "log.md", "verified", "sources"):
        assert rule in body, rule                       # the plan's ingester rules

    monkeypatch.chdir(repo)
    assert main(["prompt", "ingest"]) == 0
    assert "You are the INGESTER" in capsys.readouterr().out

    override = repo / ".factory" / "agents" / "ingester.md"
    override.parent.mkdir(parents=True, exist_ok=True)
    override.write_text("---\nmodel: openrouter:a/ingest\nmax_steps: 9\n---\nYou are our INGESTER.\n")
    (repo / ".factory/config.yaml").write_text(DEMO_CONFIG + f"\nwiki: {WIKI}\n"
                                                "models:\n  ingest: openai:nope\nmax_steps:\n  ingest: 4\n")
    assert "ingest" in C.ROLES
    cfg = C.load(repo)
    assert cfg.models == {"ingest": "openai:nope"} and cfg.max_steps == {"ingest": 4}
    assert agents.role_model(repo, "ingest", cfg) == "openai:nope"     # the config's model over the prompt's
    assert main(["prompt", "ingest"]) == 0
    out = capsys.readouterr().out
    assert "You are our INGESTER." in out and "You are the INGESTER" not in out
    assert "openai:nope" in out

    # `factory run` checks the models and keys of its flow's steps, and never the ingester's
    flow = cfg.flow_for(None, None)
    models = agents.flow_models(repo, flow, cfg)
    assert "ingest" not in models
    assert agents.missing_keys(models, {}) == ["OPENROUTER_API_KEY"]
    assert agents.missing_keys(models, {"OPENROUTER_API_KEY": "x"}) == []
