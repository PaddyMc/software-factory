"""The knowledge crew's linter (wiki-t06).

`factory wiki lint` keeps the wiki true to the code. It prepares the standing branch exactly as
ingest does and runs the wiki check; when the check reports errors or stale pages, one lint run
gives the linter a message holding those errors and the stale pages — the stalest first, each with
the commits and diffs to its sources since its `verified` commit, at most --max-pages of them and
40,000 characters in all. The linter has the ingester's tools and write scope: its change must fix
every error it was given, re-check the stale pages against the code and mark them verified at the
base's tip, and append exactly one lint entry to log.md — then the wiki reviewer judges it as any
ingest, within three attempts, and an approval is committed as `wiki: lint <n> pages`, pushed and
added to the standing PR. A clean wiki prints `the wiki is clean` and runs no agent at all.
"""

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import factory
import pytest
from fake_model import ScriptedModel, call
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from conftest import DEMO_CONFIG, git
from factory import agents, wiki
from factory import config as C
from factory.cli import main

from test_wiki_ingest import (BASE_ENTRY, SCHEMA, TODAY, WIKI, Crew, _clone_at, _commit, _events,
                              _page, _runs, _write)
from test_wiki_review import _agent_runs, _tool_output, _with

FACTORY = Path(factory.__file__).resolve().parent

# The wiki the crew keeps: one index line per page, in the order the crew filed them.
PAGES = {"overview.md": "Overview", "modules/thing.md": "Thing", "modules/other.md": "Other",
         "concepts/orphan.md": "Orphan"}


@dataclass
class LintCrew(Crew):
    """The crew's repository for one lint scenario, plus the sha of every commit it was built from."""
    commits: dict = field(default_factory=dict)


def _index(pages: list[str]) -> str:
    """index.md: the overview of the crew's pages, one line per page, in order."""
    return "# The repository wiki\n\n" + "".join(f"- [{PAGES[p]}]({p})\n" for p in pages)


def _build_lint_crew(where: Path, gh: Path = Path(), *, error: bool = True, changes: bool = True,
                     huge: bool = False) -> LintCrew:
    """Build the crew's repository, pushed to a bare `origin`, for a lint run. The wiki's pages are
    verified at the commit each was filed against; `changes` then moves their sources under them —
    two commits for the pages citing src/thing.py and, later, one for the page citing src/other.py,
    so those two are the stalest — and `error` adds a page the index never links, whose source never
    moves: a check error with no staleness. `huge` makes the last change a diff far past the lint
    message's 40,000 character cap."""
    repo, origin = where / "crew", where / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    repo.mkdir(parents=True, exist_ok=True)
    git(repo, "init", "-q", "-b", "main")
    commits: dict[str, str] = {}

    def commit(message: str) -> str:
        sha = _commit(repo, message)
        commits[message] = sha
        return sha

    _write(repo, "src/thing.py", "thing = 1\n")
    _write(repo, "src/other.py", "other = 1\n")
    _write(repo, "src/stable.py", "stable = 1\n")
    _write(repo, ".factory/config.yaml", f"wiki: {WIKI}\n")
    _write(repo, f"{WIKI}/SCHEMA.md", SCHEMA)
    _write(repo, f"{WIKI}/log.md", BASE_ENTRY)
    first = commit("sources and the wiki")
    _write(repo, f"{WIKI}/overview.md",
           _page("Overview", "overview", ["src/thing.py"], first, "What this repository is.\n"))
    _write(repo, f"{WIKI}/modules/thing.md",
           _page("Thing", "module", ["src/thing.py"], first, "The Thing module.\n"))
    if error:
        _write(repo, f"{WIKI}/concepts/orphan.md",
               _page("Orphan", "concept", ["src/stable.py"], first, "A page the index forgot.\n"))
    _write(repo, f"{WIKI}/index.md", _index(["overview.md", "modules/thing.md"]))
    base = commit("the wiki pages")
    if changes:
        _write(repo, "src/thing.py", "thing = 2\n")
        commit("change thing (first)")
        _write(repo, "src/thing.py", "thing = 3\n")
        commit("change thing (second)")
        _write(repo, f"{WIKI}/modules/other.md",
               _page("Other", "module", ["src/other.py"], commits["change thing (second)"],
                     "The Other module.\n"))
        _write(repo, f"{WIKI}/index.md", _index(["overview.md", "modules/thing.md", "modules/other.md"]))
        commit("add the other page")
        _write(repo, "src/other.py", "other = 2\n" + ("x" * 130_000 + "\n" if huge else ""))
        base = commit("change other")
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-q", "-u", "origin", "main")
    return LintCrew(repo=repo, origin=origin, gh=gh, base=base, commits=commits)


@pytest.fixture
def lint_crew(tmp_path, home, fake_gh, monkeypatch):
    """The crew's repository for a lint scenario, built on demand by the test that needs it, with
    the fake gh on PATH and the fake provider keyed, so the command may check keys for whichever
    models it resolves the linter and the wiki reviewer to."""
    monkeypatch.setenv("FAKE_API_KEY", "x")
    monkeypatch.setitem(agents.PROVIDER_KEYS, "fake", "FAKE_API_KEY")
    monkeypatch.setenv("OPENROUTER_API_KEY", "x")

    def build(error=True, changes=True, huge=False, name="crew"):
        crew = _build_lint_crew(tmp_path / name, fake_gh, error=error, changes=changes, huge=huge)
        monkeypatch.chdir(crew.repo)
        return crew

    return build


class Linting(ScriptedModel):
    """The crew's model on lint days: the LINTER plays one script per attempt from the `_scripts`
    queue, and the message each lint run gives it is recorded under `_lint_messages`, so a test can
    read what the linter was told whatever the transcripts call the run."""

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        system = next((m.content for m in messages if isinstance(m, SystemMessage)), "")
        if "You are the LINTER" in system and not any(isinstance(m, AIMessage) for m in messages):
            # a new linter attempt: record its message, then play the next script
            self.plays.setdefault("_lint_messages", []).append(
                next((m.content for m in messages if isinstance(m, HumanMessage)), ""))
            scripts = self.plays.get("_scripts") or []
            self.plays["LINTER"] = scripts.pop(0) if scripts else [AIMessage("Nothing to lint.")]
        return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)


def _lint(monkeypatch, scripts: list, *args: str, reports: list = ()) -> tuple[dict, int]:
    """Run `factory wiki lint` with the linter scripted for each attempt in turn and the wiki
    reviewer's reports queued per review, returning the plays sink and the command's exit code."""
    plays = {"_scripts": list(scripts), "_wiki_reports": list(reports), "_calls": []}
    monkeypatch.setattr(agents, "build_model", lambda spec: Linting(plays=plays))
    return plays, main(["wiki", "lint", "--model", "fake:linter", *args])


def _log_entry(pages: int) -> str:
    """The lint entry the linter appends to log.md: one heading, today's, over n pages."""
    return f"## [{TODAY}] lint | {pages} pages\n"


def _lint_pages(base: str) -> dict[str, str]:
    """The wiki's pages re-checked against the code, each verified at the base's tip."""
    return {
        f"{WIKI}/overview.md": _page("Overview", "overview", ["src/thing.py"], base,
                                     "What this repository is.\n"),
        f"{WIKI}/modules/thing.md": _page("Thing", "module", ["src/thing.py"], base,
                                          "The Thing module.\n"),
        f"{WIKI}/modules/other.md": _page("Other", "module", ["src/other.py"], base,
                                          "The Other module.\n"),
    }


def _recheck_script(base: str, *, link_orphan: bool = False) -> list:
    """The LINTER's script for one lint run: re-check the stale pages against the code with
    `verified` set to the base's tip, append the day's lint entry to log.md — and, when
    `link_orphan` is set, link the page the check reported unlinked, which fixes the error the
    linter was given. It is the change the lint's own conditions ask for, and no more."""
    pages = _lint_pages(base)
    linked = ["overview.md", "modules/thing.md", "modules/other.md"]
    script = [call("write_file", path=f"{WIKI}/log.md", content=BASE_ENTRY + _log_entry(len(pages)))]
    script += [call("write_file", path=path, content=content) for path, content in pages.items()]
    if link_orphan:
        linked += ["concepts/orphan.md"]
    script += [call("write_file", path=f"{WIKI}/index.md", content=_index(linked)),
               AIMessage(f"Re-checked {len(pages)} pages against the code.\nRESULT: DONE")]
    return script


def test_lint_gives_the_linter_the_errors_and_the_stale_pages_with_their_diffs(
        lint_crew, monkeypatch, capsys):
    """One lint run's message holds the wiki check's errors and the stale pages — each with the
    commits and diffs to its sources since its `verified` commit. At most --max-pages stale pages
    are given, the stalest first, and the whole message is capped at 40,000 characters, so a lint
    always hands the linter its work however large the change under the pages is."""
    crew = lint_crew()

    # the run's message: the check's errors, and every stale page with its sources' changes
    plays, _ = _lint(monkeypatch, [[AIMessage("Checked the wiki.")]])
    assert plays["_lint_messages"], "the linter was never given a message"
    message = plays["_lint_messages"][0]
    assert "concepts/orphan.md" in message and "not linked" in message   # the check's errors
    for page in ("overview.md", "modules/thing.md", "modules/other.md"):
        assert page in message, page                                  # every stale page
    assert "src/thing.py" in message                                  # each with its sources
    assert "thing = 2" in message and "other = 2" in message           # and the diffs since verified
    # the commits that made the pages stale are named, as shas or as their subjects
    assert crew.commits["change thing (first)"] in message or "change thing" in message

    # --max-pages keeps the stalest pages: two commits made the thing pages stale, one the other
    # page, so with room for two the third stays out of the message
    plays, _ = _lint(monkeypatch, [[AIMessage("Checked the wiki.")]], "--max-pages", "2")
    assert plays["_lint_messages"], "the linter was never given a message"
    message = plays["_lint_messages"][0]
    assert "thing = 2" in message and "other = 2" not in message
    assert "not linked" in message                       # the errors are given whatever the cap

    # the message is capped at 40,000 characters in all, and the errors survive the cap
    lint_crew(huge=True, name="huge")
    plays, _ = _lint(monkeypatch, [[AIMessage("Checked the wiki.")]])
    assert plays["_lint_messages"], "the linter was never given a message"
    assert len(plays["_lint_messages"][0]) <= 40_000, len(plays["_lint_messages"][0])
    assert "not linked" in plays["_lint_messages"][0]


def test_a_lint_marks_the_pages_it_rechecked_as_verified_at_the_base(lint_crew, home, tmp_path,
                                                                     monkeypatch, capsys):
    """A lint re-checks the stale pages against the code and marks them verified at the base's tip.
    Its change passes the wiki check and the loop's own conditions — only wiki files change, and
    log.md keeps every earlier entry and gains exactly one `## [<today>] lint | <n> pages` entry —
    so it is committed as `wiki: lint <n> pages` and recorded as a run with op `lint`."""
    crew = lint_crew(error=False)
    plays, code = _lint(monkeypatch, [_recheck_script(crew.base)], "--base", crew.base)
    assert code == 0, capsys.readouterr()
    crew.fetch()

    # the linter ran once, on one message, and the run is recorded as a lint
    assert plays["_lint_messages"] and len(plays["_lint_messages"]) == 1
    rows = _runs(home)
    assert [r["op"] for r in rows] == ["lint"]
    row = rows[0]
    assert row["branch"] == "factory-wiki" and row["outcome"] == "committed" and row["attempts"] == 1
    assert row["sha"] == crew.ref("origin/factory-wiki")

    # the standing branch carries one commit, `wiki: lint <n> pages`
    assert crew.subjects("origin/factory-wiki", "origin/main") == ["wiki: lint 3 pages"]
    assert sorted(crew.changed("origin/main")) == sorted([f"{WIKI}/log.md", f"{WIKI}/overview.md",
                                                          f"{WIKI}/modules/thing.md",
                                                          f"{WIKI}/modules/other.md"])

    # every page the linter re-checked is verified at the base's tip
    for rel in ("overview.md", "modules/thing.md", "modules/other.md"):
        assert f"verified: {crew.base}" in crew.at("origin/factory-wiki", f"{WIKI}/{rel}")
    log = crew.at("origin/factory-wiki", f"{WIKI}/log.md")
    assert log == BASE_ENTRY + _log_entry(3)          # every earlier entry kept, one lint entry added

    # the standing PR carries the lint: opened against the base branch, with the commit in its body
    assert list(crew.prs()) == ["factory-wiki"]
    pr = crew.prs()["factory-wiki"]
    assert pr["base"] == "main" and pr["state"] == "OPEN"
    assert pr["title"] == "factory wiki: 1 updates"
    assert "**lint**" in pr["body"] and "3 pages" in pr["body"]
    assert row["pr_url"] == pr["url"]

    # the wiki the crew pushed passes the check: nothing it was given is left
    tree = _clone_at(crew, tmp_path, "factory-wiki")
    report = wiki.check(tree, C.load(tree))
    assert report.errors == [] and report.stale == {}


def test_a_clean_wiki_runs_no_agent(lint_crew, home, monkeypatch, capsys):
    """A wiki the check has nothing to say about needs no agent: the command prints `the wiki is
    clean`, runs neither the linter nor the wiki reviewer, commits nothing, opens no PR, and leaves
    no worktree behind."""
    crew = lint_crew(error=False, changes=False)
    plays, code = _lint(monkeypatch, [])
    captured = capsys.readouterr()

    assert code == 0, captured
    assert "the wiki is clean" in captured.out
    assert not any(role == "LINTER" for role, _ in plays["_calls"]), plays["_calls"]
    assert "_lint_messages" not in plays                    # no message, because no linter ran

    crew.fetch()
    assert crew.ref("origin/factory-wiki") is None          # nothing was pushed
    assert crew.prs() == {}                                 # no standing PR was opened
    assert not (home / "worktrees" / "factory-wiki").exists()


def test_a_lint_goes_through_the_check_and_the_wiki_reviewer(lint_crew, home, tmp_path, monkeypatch,
                                                             capsys):
    """A lint that fixes the error it was given and re-checks the stale pages goes to the wiki
    reviewer before anything is committed: the linter — which has the ingester's tools and write
    scope — runs once, the change passes the check, the reviewer judges it once, and its APPROVE
    commits the change as `wiki: lint <n> pages`, pushed and added to the standing PR."""
    crew = lint_crew()
    plays, code = _lint(monkeypatch, [_recheck_script(crew.base, link_orphan=True)])
    assert code == 0, capsys.readouterr()
    crew.fetch()

    # one lint run: the linter's attempt and the wiki reviewer's judgment of its change
    runs = _agent_runs(_events(home))
    lints, reviews = _with("You are the LINTER", runs), _with("You are the WIKI REVIEWER", runs)
    assert len(lints) == 1 and len(reviews) == 1

    # the linter has the ingester's tools and write scope: reads and writes over the wiki, no more
    kits = [set(k) for k in plays["_tools"]]
    kit = next(k for k in kits if "write_file" in k)     # the linter's: the run's only writer
    assert {"read_file", "list_dir", "grep", "write_file", "edit_file"} <= kit
    assert "run" not in kit and "git_diff" not in kit

    # the reviewer judged the change: its diff tool saw the lint's change under review
    assert "modules/other.md" in "".join(_tool_output(reviews[0], "git_diff"))

    # the error the linter was given is fixed: the wiki it pushed is clean
    tree = _clone_at(crew, tmp_path, "factory-wiki")
    report = wiki.check(tree, C.load(tree))
    assert report.errors == [] and report.stale == {}
    assert "- [Orphan](concepts/orphan.md)" in crew.at("origin/factory-wiki", f"{WIKI}/index.md")

    # the approved change is committed as `wiki: lint <n> pages`, pushed and added to the PR
    assert crew.subjects("origin/factory-wiki", "origin/main") == ["wiki: lint 3 pages"]
    assert sorted(crew.changed("origin/main")) == sorted(
        [f"{WIKI}/index.md", f"{WIKI}/log.md", f"{WIKI}/overview.md", f"{WIKI}/modules/thing.md",
         f"{WIKI}/modules/other.md"])
    rows = _runs(home)
    row = rows[0]
    assert row["op"] == "lint" and row["outcome"] == "committed" and row["attempts"] == 1
    assert row["sha"] == crew.ref("origin/factory-wiki")
    assert row["pr_url"] == crew.prs()["factory-wiki"]["url"]


def test_the_linter_prompt_ships_and_can_be_configured(repo, monkeypatch, capsys):
    """factory/prompts/linter.md ships as the LINTER's prompt with the plan's linter rules; a
    repository overrides it with .factory/agents/linter.md; `lint` is a role for models and
    max_steps; `factory prompt lint` prints the prompt in effect; and `factory run`'s model and
    provider-key checks still cover only its flow's steps."""
    shipped = FACTORY / "prompts" / "linter.md"
    assert shipped.is_file()
    body = shipped.read_text()
    assert "You are the LINTER" in body
    for rule in ("stale", "verified", "index.md", "log.md", "lint"):
        assert rule in body, rule                          # the plan's linter rules
    assert agents.prompt_source(repo, "lint") == shipped
    meta, _ = agents.load_role(repo, "lint")
    assert re.match(r"^openrouter:[\w.-]+/[\w.:-]+$", meta["model"]) and int(meta["max_steps"]) > 0

    monkeypatch.chdir(repo)
    assert main(["prompt", "lint"]) == 0
    assert "You are the LINTER" in capsys.readouterr().out
    assert main(["prompt", "linter"]) == 0                  # the prompt file's stem answers too
    capsys.readouterr()                                    # the next capture is for the override alone

    override = repo / ".factory" / "agents" / "linter.md"
    override.parent.mkdir(parents=True, exist_ok=True)
    override.write_text("---\nmodel: openrouter:a/linter\nmax_steps: 9\n---\nYou are our LINTER.\n")
    (repo / ".factory/config.yaml").write_text(DEMO_CONFIG + f"\nwiki: {WIKI}\n"
                                                "models:\n  lint: openai:nope\nmax_steps:\n  lint: 4\n")
    assert "lint" in C.ROLES
    cfg = C.load(repo)
    assert cfg.models == {"lint": "openai:nope"} and cfg.max_steps == {"lint": 4}
    assert agents.role_model(repo, "lint", cfg) == "openai:nope"    # the config's model over the prompt's
    assert main(["prompt", "lint"]) == 0
    out = capsys.readouterr().out
    assert "You are our LINTER." in out and "You are the LINTER" not in out
    assert "openai:nope" in out

    # `factory run` checks the models and keys of its flow's steps, and never the linter's
    models = agents.flow_models(repo, cfg.flow_for(None, None), cfg)
    assert "lint" not in models
    assert agents.missing_keys(models, {"OPENROUTER_API_KEY": "x"}) == []
