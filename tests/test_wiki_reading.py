"""Task agents read the repository wiki, and cannot change it (wiki-t02).

With `wiki` in .factory/config.yaml, every agent step of a task's flow — and resolve — carries a
wiki block in its system prompt, right after its instructions: the heading, one paragraph, the
index page and the page for its kind, both read with git from the task's base commit, so a task
that edits the wiki mid-run cannot change what it or a later role reads. The wiki_untouched gate
fails any change that edits the wiki, and the project rules tell every role so. Without `wiki`,
prompts and gates are what they were before this task.
"""

import datetime as dt
import json
import re
import shutil
from pathlib import Path

import pytest
import yaml

from factory import agents
from factory import config as C
from factory import gates as G
from factory.cli import main
from factory.contracts import parse_plan
from factory.db import open_db
from factory.sandbox import Unsandboxed
from langchain_core.messages import AIMessage

from conftest import DEMO_CONFIG, git
from fake_model import E2E, ScriptedModel, call, scripts

WIKI = "docs/wiki"
SKIP = "unit_tests,e2e_tests"       # the toy repo has no Cargo workspace
SANDBOX = [] if shutil.which("bwrap") else ["--no-sandbox"]
HEADING = f"# Repository wiki ({WIKI}/, at the base commit)"
CONTRACT = "# Task `demo-t01`"

# The wiki as the knowledge crew keeps it: an index and one page per role, written without a
# trailing newline so what a prompt shows is byte-identical to `git show <base>:<path>`.
PAGES = {
    f"{WIKI}/index.md": "# Demo wiki\n\nThe pages this repository keeps.",
    f"{WIKI}/roles/planner.md": "Planner: name the files the change will touch.",
    f"{WIKI}/roles/builder.md": "Builder: keep the change small and tested.",
    f"{WIKI}/roles/reviewer.md": "Reviewer: check each acceptance criterion.",
    f"{WIKI}/roles/verifier.md": "Verifier: re-run the contract's commands.",
}
ROLE_PAGE = {"plan": "planner", "build": "builder", "review": "reviewer", "verify": "verifier"}

GOOD = {"src/greet.txt": "hello\n", "crates/e2e/tests/greet.rs": E2E, "docs/sessions/2026-10-09.md": "## log\n"}


def _demo_repo(repo, monkeypatch, wiki: bool) -> Path:
    """The demo repo with the four role overrides and the wiki's pages on disk at the base commit.
    `wiki:` names the directory only when asked: a directory that is not configured stays unread.
    Dependency sources stay empty so directories installed on the runner cannot change the prompts."""
    config = DEMO_CONFIG + "dependency_sources: []\n" + (f"\nwiki: {WIKI}\n" if wiki else "\n")
    (repo / ".factory/config.yaml").write_text(config)
    overrides = repo / ".factory/agents"
    overrides.mkdir(parents=True)
    for role in ("planner", "builder", "reviewer", "verifier"):
        (overrides / f"{role}.md").write_text(
            f"---\nmodel: fake:{role}\nmax_steps: 20\n---\nYou are the {role.upper()} for one task.\n")
    for path, text in PAGES.items():
        page = repo / path
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "wiki" if wiki else "no wiki configured")
    git(repo, "push", "-q", "origin", "main")
    monkeypatch.setenv("FAKE_API_KEY", "x")
    monkeypatch.setitem(agents.PROVIDER_KEYS, "fake", "FAKE_API_KEY")
    monkeypatch.chdir(repo)
    return repo


@pytest.fixture
def wiki_repo(repo, monkeypatch):
    return _demo_repo(repo, monkeypatch, wiki=True)


@pytest.fixture
def plain_repo(repo, monkeypatch):
    """The wiki's pages on disk, but no `wiki:` in the config: nothing may read them."""
    return _demo_repo(repo, monkeypatch, wiki=False)


def _use_model(monkeypatch, plays):
    monkeypatch.setattr(agents, "build_model", lambda spec: ScriptedModel(plays=plays))
    return plays["_calls"]


def _one_shot_model(monkeypatch, role: str, text: str):
    """A model that plays one role by finishing immediately, for calling a role step directly."""
    return _use_model(monkeypatch, {role: [AIMessage(text)], "_calls": []})


def _prompts(home) -> dict[str, str]:
    """Each agent step's recorded system prompt from a run's transcripts, keyed by the role its
    prompt names. Steps that run no agent (the gates) record no system event and stay out."""
    out: dict[str, str] = {}
    for row in open_db(home).runs("demo-t01"):
        if not row["transcript"] or not Path(row["transcript"]).is_file():
            continue      # a run that recorded no transcript (the gates) has no prompt to read
        events = [json.loads(line) for line in Path(row["transcript"]).read_text().splitlines()]
        system = next((e["content"] for e in events if e.get("type") == "system"), None)
        for name in ("PLANNER", "BUILDER", "REVIEWER", "VERIFIER"):
            if system and system.startswith(f"You are the {name} for one task."):
                out.setdefault(name, system)
    return out


def _system(events) -> str:
    return next(e["content"] for e in events if e["type"] == "system")


def _commit(repo, files: dict[str, str], removed: tuple[str, ...] = ()) -> tuple[str, str]:
    base = git(repo, "rev-parse", "HEAD")
    for path, text in files.items():
        p = repo / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    for path in removed:
        (repo / path).unlink()
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "change")
    return base, git(repo, "rev-parse", "HEAD")


def _assert_wiki_block(system: str, role: str, kind: str):
    """The block one agent step's system prompt carries, right after its instructions: the
    heading, one paragraph, index.md, then the page for its kind — and nothing else."""
    instructions = f"You are the {role} for one task."
    index = PAGES[f"{WIKI}/index.md"]
    page = f"{WIKI}/roles/{ROLE_PAGE[kind]}.md"
    assert system.startswith(f"{instructions}\n\n{HEADING}"), f"{role}: no wiki block after the instructions"
    assert system.count(HEADING) == 1 and system.count("## Guidance for the ") == 1
    block = system[len(instructions):system.index(CONTRACT)]
    assert block.startswith(f"\n\n{HEADING}")
    rest = block[len(HEADING) + 2:].lstrip("\n")
    paragraph = rest[:rest.index(index)]                       # what stands between heading and index
    assert "\n\n" not in paragraph.strip(), f"{role}: the criterion's one paragraph"
    assert "knowledge crew" in paragraph.lower()
    assert "read_file" in paragraph
    assert re.search(r"code wins|wins over the code|code is authoritative|code takes precedence",
                     paragraph, re.I), f"{role}: the paragraph must put the code above the wiki"
    guidance = f"## Guidance for the {ROLE_PAGE[kind]} ({page})"
    assert rest.index(guidance) > rest.index(index)
    assert PAGES[page] in rest
    after_page = system[system.index(PAGES[page]) + len(PAGES[page]):system.index(CONTRACT)]
    assert after_page.strip() == "", f"{role}: the block must end with the role page"


def test_task_roles_get_the_index_and_their_role_page(wiki_repo, home, fake_gh, monkeypatch):
    _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0

    prompts = _prompts(home)
    assert set(prompts) == {"PLANNER", "BUILDER", "REVIEWER", "VERIFIER"}, "every agent step of the flow ran"
    for role, kind in (("PLANNER", "plan"), ("BUILDER", "build"), ("REVIEWER", "review"), ("VERIFIER", "verify")):
        _assert_wiki_block(prompts[role], role, kind)

    # resolve runs the flow's first build step under its own tag, so it carries the builder's page
    _one_shot_model(monkeypatch, "BUILDER", "Resolved the conflicts.\nRESULT: DONE")
    task = parse_plan(wiki_repo / "docs/plans/demo/demo.md", wiki_repo)[0]
    events = []
    ctx = agents.Ctx(task=task, worktree=wiki_repo, base_sha=git(wiki_repo, "rev-parse", "HEAD"), attempt=1,
                     sandbox=None, record=events.append, log=lambda *a: None)
    agents.LangChainRoles(wiki_repo, cfg=C.load(wiki_repo)).resolve(ctx)
    _assert_wiki_block(_system(events), "BUILDER", "build")


def test_the_wiki_is_read_from_the_base_commit_not_the_worktree(wiki_repo, home, fake_gh, monkeypatch):
    # The builder rewrites two wiki pages in its worktree; the reviewer runs after it, and must be
    # told what the base commit holds, not what the builder just wrote.
    rewritten = {
        f"{WIKI}/index.md": "# Demo wiki\n\nRewritten by the builder in its worktree.",
        f"{WIKI}/roles/reviewer.md": "Reviewer: rewritten by the builder in its worktree.",
    }
    plays = scripts(review_verdicts=["APPROVE"])
    plays["BUILDER"] = [
        call("write_file", path="src/greet.txt", content="hello\n"),
        call("write_file", path="crates/e2e/tests/greet.rs", content=E2E),
        call("write_file", path="docs/sessions/2026-10-09.md", content="## [12:00] demo-t01\n"),
        *[call("write_file", path=path, content=text) for path, text in rewritten.items()],
        call("run", command="grep -q hello src/greet.txt"),
        AIMessage("Wrote the greeting and e2e test.\nRESULT: DONE"),
    ]
    _use_model(monkeypatch, plays)
    main(["run", "demo-t01", "--skip-gates", SKIP, "--max-attempts", "1", *SANDBOX])   # the wiki edit fails a gate

    review = _prompts(home)["REVIEWER"]
    for path, text in rewritten.items():
        assert text not in review, f"the reviewer read {path} from the worktree"
        assert PAGES[path] in review, f"the reviewer did not read {path} from the base commit"

    # The scenario really happened: the candidate commits the rewrite, the base commit keeps the pages.
    base = open_db(home).task("demo-t01")["base_sha"]
    candidate = next(r for r in open_db(home).runs("demo-t01") if r["role"] == "review")["sha"]
    for path, text in rewritten.items():
        assert git(wiki_repo, "show", f"{candidate}:{path}") == text
        assert git(wiki_repo, "show", f"{base}:{path}") == PAGES[path]
    assert set(rewritten) <= set(git(wiki_repo, "diff", "--name-only", f"{base}..{candidate}").split())


def test_without_a_wiki_system_prompts_are_unchanged(plain_repo, home, fake_gh, monkeypatch):
    _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0
    prompts = _prompts(home)
    assert set(prompts) == {"PLANNER", "BUILDER", "REVIEWER", "VERIFIER"}
    for role, system in prompts.items():
        assert system == _pre_t02_prompt(role), f"{role}'s system prompt changed without a wiki configured"
    assert "Repository wiki" not in "".join(prompts.values())


def _pre_t02_prompt(role: str) -> str:
    """The system prompt as this task found it, byte for byte: the step's instructions, the task's
    contract, the project rules, the date, the repository guidance — and nothing else."""
    return "\n\n".join([
        f"You are the {role} for one task.",
        """# Task `demo-t01` (from `docs/plans/demo/demo.md`)

**Goal:** Add the greeting module

**Spec references:**
- docs/spec/greeting.md#hello

**Non-goals:**
- Anything else

**Acceptance criteria:**
- src/greet.txt says hello

**Verification commands:**
- `grep -q hello src/greet.txt`

**Risk:** low""",
        """# Project rules (enforced by the factory's gates)

- Add a session log entry as a NEW file `docs/sessions/<today>-<task id>.md` (what changed, files, commands run). Don't edit other log files: one file per task keeps parallel tasks from conflicting. The session_log gate fails without it.
- Every task adds at least one NEW end-to-end test: a `#[test]` (or `#[tokio::test]`) function in a file directly under `crates/e2e/tests/`. The e2e_written gate fails without one, and the e2e_tests gate runs it by name.
- The unit_tests gate runs: `cargo test --workspace --exclude demo-e2e`.
- The contract's verification commands must pass. A test command that selects zero tests fails.""",
        f"Today: {dt.date.today().isoformat()}. Worktree root is the tools' working directory.",
        """# Repository guidance (AGENTS.md)

# Demo repo
""",
    ])


def test_the_wiki_untouched_gate_fails_a_task_that_edits_the_wiki(wiki_repo, home, monkeypatch, capsys):
    task = parse_plan(wiki_repo / "docs/plans/demo/demo.md", wiki_repo)[0]
    cfg = C.load(wiki_repo)

    # A change that stays out of the wiki passes, and the gate sits right after plan_untouched.
    base, sha = _commit(wiki_repo, GOOD)
    gs = G.run_gates(task, wiki_repo, base, sha, Unsandboxed(wiki_repo), cfg, skip=SKIP)
    names = [g.name for g in gs]
    assert names.index("wiki_untouched") == names.index("plan_untouched") + 1
    assert {g.name: g for g in gs}["wiki_untouched"].ok

    # A change that rewrites a page, adds one and deletes one fails, and the gate names each file.
    _, bad = _commit(wiki_repo, {f"{WIKI}/index.md": "# Demo wiki\n\nRewritten.", f"{WIKI}/notes.md": "A new page."},
                    removed=(f"{WIKI}/roles/verifier.md",))
    gate = {g.name: g for g in G.run_gates(task, wiki_repo, base, bad, Unsandboxed(wiki_repo), cfg, skip=SKIP)}
    assert not gate["wiki_untouched"].ok
    for path in (f"{WIKI}/index.md", f"{WIKI}/notes.md", f"{WIKI}/roles/verifier.md"):
        assert path in gate["wiki_untouched"].detail

    # `factory gates` runs it too, on any ref a human hands it.
    assert main(["gates", "demo-t01", "--ref", bad, "--base", base, "--skip", SKIP, *SANDBOX]) == 1
    out = capsys.readouterr().out
    assert "| wiki_untouched | FAIL |" in out and f"{WIKI}/notes.md" in out

    # And only when a wiki is configured: the same repo, its `wiki:` dropped, runs no such gate.
    (wiki_repo / ".factory/config.yaml").write_text(DEMO_CONFIG + "\n")
    _, sha = _commit(wiki_repo, {**GOOD, f"{WIKI}/index.md": "rewritten"})
    names = [g.name for g in G.run_gates(task, wiki_repo, base, sha, Unsandboxed(wiki_repo),
                                         C.load(wiki_repo), skip=SKIP)]
    assert "wiki_untouched" not in names


def test_project_rules_name_the_wiki_gate(wiki_repo, monkeypatch):
    cfg = C.load(wiki_repo)
    for rules in (agents.project_rules(cfg, root=wiki_repo), agents.project_rules(cfg, tester=True, root=wiki_repo)):
        bullet = next(line for line in rules.splitlines() if WIKI in line)
        assert "knowledge crew" in bullet.lower(), "the rule must say who keeps the wiki"
        assert "wiki_untouched" in bullet, "the rule must name the gate that fails a wiki edit"
        assert re.search(r"don'?t (?:edit|write|touch)|never (?:edit|write|touch)|must not edit|not to edit",
                         bullet, re.I), "the rule must tell the role to leave the wiki alone"
        assert re.search(r"final (report|message)", bullet, re.I), "the rule must ask for the wiki's untruths"
        assert re.search(r"untrue|no longer true", bullet, re.I)

    # Without a wiki configured, no rule names it.
    plain = C.parse(yaml.safe_load(DEMO_CONFIG))
    for rules in (agents.project_rules(plain, root=wiki_repo),
                  agents.project_rules(plain, tester=True, root=wiki_repo)):
        assert "docs/wiki" not in rules and "wiki_untouched" not in rules and "knowledge crew" not in rules
