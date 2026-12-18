"""The releaser: a read-only agent role that reviews a whole promotion — the change from the
release branch to the trunk, which carries several tasks that were each reviewed alone — and
reports release notes, findings and a VERDICT: PROMOTE or VERDICT: HOLD line.

Everything here is real (LangChain agents and tools, git) except the LLM — a scripted model
that plays the releaser — and GitHub: the gh double answers its calls, and git talks only to a
throwaway bare origin. The release-review-t01 tests cover the role itself: the shipped prompt
and the parsers that read its report, the role's configuration and printing, the release step
with its tools, and the one reask a report without a verdict gets. The release-review-t02
tests cover the review run: the brief built from the selection `factory promote` makes, the
throwaway worktree at origin/trunk's head diffed from its merge base with origin/release, one
release_reviews row recorded on its head with its outcome, notes, report, model and cost, and
the error and interruption paths that record their row and leave no worktree behind."""

import json
import re
import sqlite3
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from factory import agents, config as C, contracts, flows, prices, releaser
from factory.agents import (load_role, parse_release_notes, parse_release_verdict, prompt_source,
                            role_model, step_limit)
from factory.cli import main
from factory.db import open_db
from factory.pipeline import Stopped

from conftest import DEMO_CONFIG, git, plan_text
from fake_model import call
from test_promote import (DIRECT_COMMIT, PROMOTE_CONFIG, RELEASE, TRUNK,
                          _commit_on_origin, _github, _hotfix, _pr_for, _remote_tip)

PACKAGE = Path(__file__).resolve().parents[1] / "factory"


class ScriptedReleaser(BaseChatModel):
    """Plays the releaser: one reply per model call, repeating the last when the script runs out,
    and recording every request it is sent and every tool binding it gets. The `plays` sinks are
    shared across instances, as ScriptedModel's are, so a reask's fresh model keeps the state."""

    plays: dict

    def __init__(self, **data):
        plays = data.get("plays")
        super().__init__(**data)
        if isinstance(plays, dict):
            object.__setattr__(self, "plays", plays)

    @property
    def _llm_type(self) -> str:
        return "scripted-releaser"

    def bind_tools(self, tools, **kwargs):
        self.plays.setdefault("_tools", []).append([getattr(t, "name", str(t)) for t in tools])
        self.plays.setdefault("_binds", []).append(dict(kwargs))
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        self.plays.setdefault("_seen", []).append(list(messages))
        script = self.plays.get("RELEASER") or [AIMessage("VERDICT: PROMOTE")]
        at = self.plays.get("_at", 0)
        self.plays["_at"] = at + 1
        return ChatResult(generations=[ChatGeneration(message=script[min(at, len(script) - 1)])])


@pytest.fixture
def promotion(repo):
    """A promotion to review: the checkout sits at the trunk's (dev's) head, one commit past its
    merge base with the release branch (main), while main moved on after they diverged, so a diff
    against the merge base is the promotion's change and not the whole of main."""
    git(repo, "checkout", "-q", "-b", "dev")
    (repo / "src").mkdir()
    (repo / "src" / "greet.txt").write_text("hello\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "Add the greeting")
    head = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "main")
    (repo / "release-only.txt").write_text("the release branch moved on after dev branched\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "The release branch moves on")
    base = git(repo, "merge-base", "main", "dev")
    git(repo, "checkout", "-q", "dev")
    return SimpleNamespace(root=repo, head=head, trunk="dev", release="main", base=base)


def _release_step(promotion, monkeypatch, script, message=None, step=None, cfg=None):
    """Run the release role over the promotion with a scripted model: a Ctx with no task, the
    worktree at the trunk head and the merge base with the release branch. Returns the Output,
    the plays the model recorded, and the transcript events."""
    plays = {"RELEASER": list(script), "_tools": [], "_binds": [], "_seen": [], "_at": 0}
    monkeypatch.setattr(agents, "build_model", lambda spec: ScriptedReleaser(plays=plays))
    events = []
    ctx = agents.Ctx(task=None, worktree=promotion.root, base_sha=promotion.base, attempt=0,
                     sandbox=None, record=events.append, log=lambda *a: None)
    roles = agents.LangChainRoles(promotion.root, cfg=cfg or C.load(promotion.root))
    out = roles.step(step or flows.Step("release", "release"), ctx, message=message)
    return out, plays, events


def test_releaser_prompt_matches_the_release_verdict_parser(repo):
    """The release prompt ships with its model and step limit, starts `You are the RELEASER`, and
    asks for the report the release parsers read: release notes for the person merging, then
    findings as `file:line` items tagged by severity, ending with exactly one VERDICT line — and
    it reviews the whole change from the release branch to the trunk, looking for problems between
    tasks and across the release rather than each task's acceptance criteria again, read-only."""
    meta, body = load_role(repo, "release")
    assert meta == {"model": "openrouter:z-ai/glm-5.3", "max_steps": 60}
    assert body.startswith("You are the RELEASER")
    for phrase in (                     # what the releaser reviews, and what it cannot do
        "whole", "release branch", "trunk", "several tasks", "reviewed",
        "edit", "run command", "network", "GitHub", "git_diff(stat=True)",
        # where the problems are — and where they are not
        "between tasks", "across the release", "acceptance criteri",
        "conflict", "duplicate", "reference", "README", "match",
        "CLI", "config key", "board column", "renamed", "migration",
        "scratch", "debug", "deleted", "skipped", "secret",
        # the report it owes
        "merging", "breaking", "upgrade", "try first",
        "## Release notes", "## Findings", "file:line", "task id",
        "blocker", "major", "minor", "exactly one line",
    ):
        assert phrase.lower() in body.lower(), phrase
    assert re.search(r"what'?s new", body, re.I)                    # the notes' first question
    assert "VERDICT: PROMOTE" in body and "VERDICT: HOLD" in body
    assert re.search(r"blocker or (?:a )?major", body, re.I)         # HOLD is for a blocker or major finding
    # ... and the verdict parser reads what the prompt asks for: the last VERDICT line decides
    assert parse_release_verdict("## Release notes\n- one\n\n## Findings\n- none\n\nVERDICT: PROMOTE") == "PROMOTE"
    assert parse_release_verdict("## Findings\n- docs/reference.md:238: stale text (land-t09) [major]\n\n"
                                 "VERDICT: HOLD") == "HOLD"
    assert parse_release_verdict("VERDICT: PROMOTE\n\nOn reflection.\n\nVERDICT: HOLD") == "HOLD"
    assert parse_release_verdict("VERDICT: HOLD\n\nOn reflection.\n\nVERDICT: PROMOTE") == "PROMOTE"
    assert parse_release_verdict("Still reading the diff; no verdict yet.") is None   # no verdict line
    assert parse_release_verdict("VERDICT: MERGE") is None        # the lander's verdict, not the releaser's
    # ... and the notes parser reads the Release notes section without its heading, or nothing
    report = ("## Release notes\n"
              "- `factory land` merges ready PRs into dev while dev is green (land-t04, land-t07).\n"
              "- Breaking: `trunk:` and `land:` are needed before `factory promote` runs.\n"
              "- Try first: `factory land --dry-run`.\n\n"
              "## Findings\n"
              "- docs/reference.md:238: says plan-only passes don't promote, but factory/cli.py:676 "
              "promotes after any merge (land-t04, land-t09) [major]\n\n"
              "VERDICT: HOLD")
    assert parse_release_notes(report) == (
        "- `factory land` merges ready PRs into dev while dev is green (land-t04, land-t07).\n"
        "- Breaking: `trunk:` and `land:` are needed before `factory promote` runs.\n"
        "- Try first: `factory land --dry-run`.")
    assert parse_release_notes("## Findings\n- none\n\nVERDICT: PROMOTE") == ""


def test_the_release_role_can_be_configured_overridden_and_printed(repo, monkeypatch, capsys):
    """`release` maps to releaser.md, a repository's .factory/agents/releaser.md overrides it, and
    `factory prompt release` and `factory prompt releaser` print the prompt in effect — the
    override when there is one, else the shipped prompt. The model resolves as `--model` >
    `models.release` > the prompt's frontmatter > the default, `max_steps.release` likewise.
    `release` and `releaser` are reserved step names."""
    assert agents.ROLE_FILES["release"] == "releaser"
    assert prompt_source(repo, "release") == PACKAGE / "prompts" / "releaser.md"
    assert "release" in flows.RESERVED and "releaser" in flows.RESERVED
    assert "release" in C.ROLES

    meta, _ = load_role(repo, "release")
    cfg = C.parse({"models": {"release": "anthropic:claude-opus-5-5"}, "max_steps": {"release": 7}})
    assert cfg.models == {"release": "anthropic:claude-opus-5-5"} and cfg.max_steps == {"release": 7}
    assert role_model(repo, "release", cfg) == "anthropic:claude-opus-5-5"        # models.release
    assert role_model(repo, "release", cfg, "openai:gpt-x") == "openai:gpt-x"     # --model beats it all
    assert role_model(repo, "release", C.parse({})) == "openrouter:z-ai/glm-5.3"  # else the prompt's frontmatter
    assert step_limit(flows.Step("release", "release"), cfg, meta) == 7          # max_steps.release
    assert step_limit(flows.Step("release", "release"), C.parse({}), meta) == 60  # else the frontmatter
    for name in ("release", "releaser"):      # neither can name a flow step: the releaser is not a flow
        with pytest.raises(C.ConfigError, match="reserved"):
            C.parse({"flow": "myflow",
                     "flows": {"myflow": ["build", {"name": name, "kind": "review"}, "verify"]}})

    d = repo / ".factory" / "agents"          # a repository's override wins
    d.mkdir()
    (d / "releaser.md").write_text("---\nmodel: openrouter:a/override\nmax_steps: 3\n---\nYou are our RELEASER.\n")
    assert load_role(repo, "release") == ({"model": "openrouter:a/override", "max_steps": 3},
                                          "You are our RELEASER.\n")
    monkeypatch.chdir(repo)
    for role in ("release", "releaser"):       # both spellings print the override in effect
        assert main(["prompt", role]) == 0
        out = capsys.readouterr().out
        assert ".factory/agents/releaser.md" in out and "You are our RELEASER." in out
        assert "model openrouter:a/override" in out

    (d / "releaser.md").write_text("You are our RELEASER, briefly.\n")   # no frontmatter model: the default
    assert load_role(repo, "release") == ({}, "You are our RELEASER, briefly.\n")
    assert role_model(repo, "release", C.parse({})) == agents.DEFAULT_MODEL
    assert step_limit(flows.Step("release", "release"), C.parse({}), {}) == 60
    (d / "releaser.md").unlink()               # no override: the shipped prompt prints, for either name
    for role in ("release", "releaser"):
        assert main(["prompt", role]) == 0
        out = capsys.readouterr().out
        assert "prompts/releaser.md" in out and "You are the RELEASER" in out


def test_a_release_step_reads_the_diff_without_a_task_contract(promotion, monkeypatch):
    """A release step needs no task: its Ctx carries only the worktree and the base sha, and its
    system prompt is the releaser's prompt plus the repository guidance — no `# Task` contract
    block, no `# Project rules` section. It gets the read tools on the worktree and `git_diff`
    against the merge base with the release branch, and no write, run or network tool. The default
    message starts the review at the diff; a caller's message replaces it."""
    toolsets, real = [], agents.create_agent
    monkeypatch.setattr(agents, "create_agent",
                        lambda model, tools, **kw: (toolsets.append([t.name for t in tools])
                                                    or real(model, tools, **kw)))
    report = "## Release notes\n- the greeting ships\n\n## Findings\n- none\n\nVERDICT: PROMOTE"
    out, plays, events = _release_step(promotion, monkeypatch, [call("git_diff", stat=True), AIMessage(report)])
    assert out.verdict == "PROMOTE" and out.text == report
    assert toolsets[0] == ["read_file", "list_dir", "grep", "git_diff"]      # the read tools and the diff
    assert all("write_file" not in ts and "edit_file" not in ts and "run" not in ts for ts in toolsets)
    diff = next(e for e in events if e["type"] == "tool" and e["name"] == "git_diff")
    assert "src/greet.txt" in diff["content"]            # the promotion's change at the trunk head…
    assert "release-only.txt" not in diff["content"]     # …diffed against the merge base, not the release tip
    system = next(e for e in events if e["type"] == "system")
    assert system["model"] == "openrouter:z-ai/glm-5.3" and system["max_steps"] == 60
    prompt = system["content"]
    assert "You are the RELEASER" in prompt                                   # the releaser's prompt, plus…
    assert "# Repository guidance (AGENTS.md)" in prompt and "# Demo repo" in prompt    # …the repository guidance
    assert "# Task" not in prompt and "# Project rules" not in prompt         # no contract block, no gate rules
    assert next(e for e in events if e["type"] == "human")["content"] == \
        "Review the promotion. Start with git_diff(stat=True)."               # the default message

    out, plays, events = _release_step(
        promotion, monkeypatch, [AIMessage("VERDICT: HOLD")],
        message=f"Review {promotion.trunk} into {promotion.release} at {promotion.head[:12]}.")
    assert out.verdict == "HOLD"
    human = next(e for e in events if e["type"] == "human")["content"]
    assert human.startswith(f"Review {promotion.trunk} into {promotion.release}")   # a caller's message wins


def test_a_missing_release_verdict_is_asked_for_once(promotion, monkeypatch):
    """The last VERDICT line decides. A release report with no VERDICT line is handled as the
    lander's is: after the step limit, one more call without tools; otherwise one more ask — for
    the release verdicts — in the same conversation, and never twice. Still missing,
    Output.verdict is None."""
    (promotion.root / ".factory/config.yaml").write_text(DEMO_CONFIG + "max_steps:\n  release: 2\n")
    no_verdict = AIMessage("## Release notes\n- still reading the diff\n\n## Findings\n- none yet")

    def run(script):
        return _release_step(promotion, monkeypatch, script)

    out, _, _ = run([AIMessage("## Findings\n- none\n\nVERDICT: PROMOTE\n\nOn reflection: VERDICT: HOLD")])
    assert out.verdict == "HOLD"                        # the last VERDICT line decides
    out, _, _ = run([AIMessage("VERDICT: HOLD\n\nOn reflection: VERDICT: PROMOTE")])
    assert out.verdict == "PROMOTE"

    out, plays, events = run([call("git_diff", stat=True),
                              AIMessage("## Release notes\n- one\n\n## Findings\n- none\n\nVERDICT: PROMOTE")])
    assert out.verdict == "PROMOTE" and len(plays["_seen"]) == 2     # a verdict needs no extra call
    assert not any(e["type"] == "reask" for e in events)

    out, plays, events = run([call("read_file", path="AGENTS.md"),
                              call("grep", pattern="greet", path="src"),
                              no_verdict,
                              AIMessage("## Release notes\n- one\n\nVERDICT: PROMOTE")])
    assert out.verdict == "PROMOTE"
    assert len(plays["_seen"]) == 4                    # 2 in the run + one closing call + the one ask
    assert any(e["type"] == "stopped" and e["reason"] == "step limit" for e in events)
    assert any(e["type"] == "nudge" and e.get("kind") == "verdict" for e in events)
    assert sum(e["type"] == "reask" for e in events) == 1
    assert any(b.get("tool_choice") == "none" for b in plays["_binds"])    # the closing call runs no tool
    first, closing, ask = plays["_seen"][0], plays["_seen"][2], plays["_seen"][3]
    assert closing[0] == first[0] and closing[1] == first[1]                # …in the same conversation,
    assert ask[0] == first[0] and ask[1] == first[1]                         # as the ask is too
    assert isinstance(closing[-1], HumanMessage) and closing[-1] != first[-1]
    assert isinstance(ask[-1], HumanMessage) and ask[-1] != first[-1]
    assert any(isinstance(m, AIMessage) and "still reading the diff" in m.text for m in ask)
    reask = " ".join(next(e for e in events if e["type"] == "reask")["content"].split())
    assert ("Reply with your report in the format your instructions give, ending with exactly one line: "
            "VERDICT: PROMOTE or VERDICT: HOLD." in reask)                   # the ask names the release verdicts

    out, plays, events = run([call("read_file", path="AGENTS.md"), no_verdict, AIMessage("VERDICT: HOLD")])
    assert out.verdict == "HOLD"                       # the ask supplies the missing verdict
    assert not any(e["type"] == "nudge" and e.get("kind") == "verdict" for e in events)  # no limit, no closing call
    assert sum(e["type"] == "reask" for e in events) == 1

    out, _, events = run([call("read_file", path="AGENTS.md"),
                          call("grep", pattern="greet", path="src"),
                          no_verdict, no_verdict, no_verdict, no_verdict])
    assert out.verdict is None                         # still missing: the verdict is no verdict
    assert sum(e["type"] == "reask" for e in events) == 1                  # asked once, never twice


# ------------------------------------------ release-review-t02: the brief and the review run

USAGE = {"input_tokens": 100, "output_tokens": 40, "total_tokens": 140}    # one model call's tokens

RELEASE_REVIEWS_COLUMNS = {"id", "trunk", "release", "head", "base", "pr_url", "model",
                           "prompt_version", "outcome", "notes", "report", "steps", "tokens_in",
                           "tokens_out", "cost_usd", "started_at", "ended_at"}

_AN_OLD_BOARD = """
    CREATE TABLE tasks (id TEXT PRIMARY KEY, plan TEXT NOT NULL, contract TEXT NOT NULL, status TEXT NOT NULL,
        branch TEXT, base_ref TEXT, base_sha TEXT, candidate_sha TEXT, pr_url TEXT,
        attempts INTEGER NOT NULL DEFAULT 0, note TEXT, updated_at TEXT NOT NULL);
    CREATE TABLE runs (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, role TEXT NOT NULL,
        attempt INTEGER NOT NULL, model TEXT, started_at TEXT NOT NULL, ended_at TEXT, outcome TEXT,
        sha TEXT, report TEXT);"""

# The promotion a brief reviews: three tasks of the `packaging` plan — a stem that no id contains,
# so a brief that carries the plan can be told from one that only echoes the ids. gamma-t01 landed
# by factory land, gamma-t02 a human merged after an edit, gamma-t03's PR stays open; the trunk
# carries a change no task owns besides, and the release branch a hotfix.
GAMMA = {
    "gamma-t01": ("Ship the first greeting rule. The leftover sentence stays out of the brief.", "low",
                  ("Nothing outside the greeting",)),
    "gamma-t02": ("Ship the second greeting rule by hand. The leftover sentence stays out of the brief.",
                  "medium", ("No new plans ship in this promotion",)),
    "gamma-t03": ("Stay open for now. The leftover sentence stays out of the brief.", "high", ()),
}


def _gamma_contract(tid: str) -> str:
    goal, risk, non_goals = GAMMA[tid]
    quoted = ", ".join(f'"{n}"' for n in non_goals)
    return (f"- id: {tid}\n"
            f"  goal: \"{goal}\"\n"
            f"  spec_refs: [docs/spec/promote.md]\n"
            f"  depends_on: []\n"
            f"  non_goals: [{quoted}]\n"
            f"  acceptance: [\"{goal} shipped\"]\n"
            f"  verification: [\"true\"]\n"
            f"  risk: {risk}\n")


@pytest.fixture
def release_board(repo, home, fake_gh, monkeypatch):
    """A promotion to review, with a real board: the `packaging` plan's three tasks, with real
    merged PRs on the bare origin — one landed by factory land, one a human merged after an edit,
    one with its PR still open — a change pushed to the trunk by hand, and a hotfix on the release
    branch, so the selection has everything a brief can carry. The board's own remote refs stay at
    the first commit, so a review has to fetch to see any of it."""
    monkeypatch.chdir(repo)
    (repo / ".factory/config.yaml").write_text(PROMOTE_CONFIG)
    (repo / "docs/plans/packaging").mkdir()
    body = "".join(_gamma_contract(tid) for tid in GAMMA)
    (repo / "docs/plans/packaging/packaging.md").write_text(plan_text(body))
    db = open_db(home)
    for task in contracts.parse_text(plan_text(body), "docs/plans/packaging/packaging.md"):
        db.upsert_task(task)
    db.close()

    origin = git(repo, "remote", "get-url", "origin")
    git(repo, "push", "-q", "origin", f"main:refs/heads/{TRUNK}")
    fake_gh.write_text(json.dumps({"calls": [], "prs": {}, "origin": origin}))
    _pr_for(repo, home, fake_gh, "gamma-t01", TRUNK, TRUNK,
            merged_at="2026-12-15T10:00:00+00:00", landed=True)
    _pr_for(repo, home, fake_gh, "gamma-t02", TRUNK, TRUNK,
            merged_at="2026-12-16T10:00:00+00:00", edited=True)
    _pr_for(repo, home, fake_gh, "gamma-t03", TRUNK, TRUNK)     # merged never: its PR stays open
    _commit_on_origin(repo, TRUNK, DIRECT_COMMIT, "by-hand.txt", "pushed by hand\n")
    _hotfix(repo)                        # on the release branch: the promotion is no clean merge
    stale = git(repo, "rev-parse", "main")
    git(repo, "update-ref", f"refs/remotes/origin/{TRUNK}", stale)
    git(repo, "update-ref", f"refs/remotes/origin/{RELEASE}", stale)
    return repo


@pytest.fixture
def release_repo(repo, fake_gh, monkeypatch):
    """A promotion with an empty board: the origin carries a dev trunk one direct commit ahead of
    the main release branch, so a review has a diff to read, no task to list, and no warning."""
    monkeypatch.chdir(repo)
    (repo / ".factory/config.yaml").write_text(PROMOTE_CONFIG)
    git(repo, "push", "-q", "origin", f"main:refs/heads/{TRUNK}")
    _commit_on_origin(repo, TRUNK, DIRECT_COMMIT, "by-hand.txt", "pushed by hand\n")
    return repo


def _scripted_release(monkeypatch, script):
    """Play the releaser from a script, as _release_step does: one reply per model call, repeating
    the last when the script runs out. Returns the shared plays, so a test can read what it saw."""
    plays = {"RELEASER": list(script), "_tools": [], "_binds": [], "_seen": [], "_at": 0}
    monkeypatch.setattr(agents, "build_model", lambda spec: ScriptedReleaser(plays=plays))
    return plays


def _on_the_origin(repo: Path, *args: str) -> str:
    """Run git in a throwaway clone of the bare origin, so a test can read the remote's own merge
    base without moving the board's stale refs."""
    with tempfile.TemporaryDirectory() as tmp:
        w = Path(tmp) / "w"
        git(repo, "clone", "-q", "--no-tags", git(repo, "remote", "get-url", "origin"), str(w))
        return git(w, *args)


def _review_columns(conn) -> set[str]:
    """The release_reviews table as PRAGMA sees it."""
    return {r[1] for r in conn.execute("PRAGMA table_info(release_reviews)")}


def _review_count(db) -> int:
    """How many release reviews the board records."""
    return db.conn.execute("SELECT COUNT(*) FROM release_reviews").fetchone()[0]


def _seed_an_old_board(path: Path) -> None:
    """A board from before release reviews existed: its tasks and runs, and no release_reviews."""
    old = sqlite3.connect(path)
    old.executescript(_AN_OLD_BOARD)
    old.close()


def _brief_sections(brief: str) -> dict[str, str]:
    """The brief's `## ` sections: heading -> the text under it, stripped."""
    sections, heading, lines = {}, None, []
    for line in brief.splitlines():
        if line.startswith("## "):
            if heading is not None:
                sections[heading] = "\n".join(lines).strip()
            heading, lines = line[3:].strip(), []
        elif heading is not None:
            lines.append(line)
    if heading is not None:
        sections[heading] = "\n".join(lines).strip()
    return sections


def _heading_of(brief: str, needle: str) -> str:
    """The `## ` heading the part holding `needle` sits under."""
    for heading, text in _brief_sections(brief).items():
        if needle in text or needle in heading:
            return heading
    raise AssertionError(f"the brief has no `## ` part holding {needle!r}:\n{brief}")


def _capture_the_review(monkeypatch):
    """What a review runs with: the brief message() built, and the ctx each release step got —
    its worktree, the commit that worktree sat at, its base sha, and the message it was given."""
    seen = SimpleNamespace(briefs=[], steps=[])
    real_message = releaser.message

    def message(*args, **kwargs):
        text = real_message(*args, **kwargs)
        seen.briefs.append(text)
        return text

    monkeypatch.setattr(releaser, "message", message)
    real_step = agents.LangChainRoles.step

    def step(self, step, ctx, tag=None, message=None, check=None):
        seen.steps.append(SimpleNamespace(worktree=ctx.worktree, at=git(ctx.worktree, "rev-parse", "HEAD"),
                                          base=ctx.base_sha, message=message))
        return real_step(self, step, ctx, tag=tag, message=message, check=check)

    monkeypatch.setattr(agents.LangChainRoles, "step", step)
    return seen


def _brief_tasks():
    """Two promoted tasks as the selection hands them to the brief, one per way a task can arrive
    on the trunk: landed by factory land, and merged by a human after an edit."""
    return [
        dict(id="gamma-t01", plan="packaging", goal="Ship the first greeting rule.", risk="low",
             non_goals=["Nothing outside the greeting"], pr_url="https://github.test/pr/11",
             landed=True, edited=False),
        dict(id="gamma-t02", plan="packaging", goal="Ship the second greeting rule by hand.",
             risk="medium", non_goals=["No new plans ship in this promotion"],
             pr_url="https://github.test/pr/12", landed=False, edited=True),
    ]


def test_the_release_brief_lists_the_tasks_commits_and_earlier_findings():
    """message() builds the brief from what the selection gives it: the trunk, the release branch,
    the head and merge-base shas; the release-has-commits warning when there is one; every task
    being promoted, with its id, plan, goal, risk, non-goals, PR URL and how it arrived on the
    trunk — landed by factory land or merged by a human, edited or not; the other commits by
    subject; and the findings of the newest earlier review of a different head. Each part has
    its own `## ` heading, and an empty part reads `(none)`."""
    warning = (f"{RELEASE} has 1 commits {TRUNK} lacks: merge {RELEASE} into {TRUNK} "
               "so the promotion stays a clean merge")
    inputs = dict(trunk=TRUNK, release=RELEASE, head="a9" * 20, base="c3" * 20, warning=warning,
                  tasks=_brief_tasks(), other_commits=["Bump the version file by hand"],
                  earlier_findings="- docs/older.txt:5: the previous review's finding (gamma-t01) [major]")
    msg = releaser.message(**inputs)
    for text in (TRUNK, RELEASE, "a9" * 20, "c3" * 20, warning,       # branches, shas and the warning
                 "gamma-t01", "gamma-t02", "packaging",               # every task being promoted…
                 "Ship the first greeting rule.", "Ship the second greeting rule by hand",
                 "risk low", "risk medium", "Nothing outside the greeting",
                 "No new plans ship in this promotion", "https://github.test/pr/11",
                 "https://github.test/pr/12",
                 "landed by factory land", "merged by a human", "edited",   # …and how each arrived
                 "Bump the version file by hand", "docs/older.txt:5"):        # other commits, findings
        assert text in msg, text
    assert "(none)" not in msg                                    # every part holds something
    parts = [_heading_of(msg, needle) for needle in
             ("a9" * 20, warning, "gamma-t01", "Bump the version file by hand", "docs/older.txt:5")]
    assert len(set(parts)) == 5                            # each part has its own `## ` heading
    shas = _brief_sections(msg)[parts[0]]
    assert TRUNK in shas and RELEASE in shas and "c3" * 20 in shas   # branches and shas share a part
    for part, empty in (("warning", ""), ("tasks", []), ("other_commits", []),
                        ("earlier_findings", "")):
        assert "(none)" in releaser.message(**{**inputs, part: empty}), part  # an empty part reads (none)
    bare = releaser.message(trunk=TRUNK, release=RELEASE, head="a9" * 20, base="c3" * 20)
    assert sum(text == "(none)" for text in _brief_sections(bare).values()) == 4


def test_a_release_review_is_recorded_on_its_head(release_board, home, fake_gh, monkeypatch, tmp_path):
    """review() runs the release role in a throwaway worktree at origin/TRUNK's head, diffed from
    its merge base with origin/RELEASE, and records one release_reviews row on that head: the
    outcome, the notes parsed from the report, the whole report, the model, prompt version, steps,
    tokens and cost. It returns the decision, the notes and the report, and the board answers for
    the newest review of a trunk and release and of one head. Every board has the table, one
    created before release reviews existed included. The brief it reviews from lists the
    promotion's tasks, other commits and warning, and the findings of the newest earlier review of
    a different head."""
    monkeypatch.setattr(prices, "cost", lambda *a, **k: 0.5)
    captured = _capture_the_review(monkeypatch)
    db = open_db(home)
    cfg = C.load(release_board)
    head1 = _remote_tip(release_board, TRUNK)
    base = _on_the_origin(release_board, "merge-base", f"origin/{TRUNK}", f"origin/{RELEASE}")

    report1 = ("## Release notes\n- the greeting ships\n\n"
               "## Findings\n- docs/stale.txt:7: the first review left stale text (gamma-t01) [major]\n\n"
               "VERDICT: HOLD")
    _scripted_release(monkeypatch, [call("git_diff", stat=True), AIMessage(report1, usage_metadata=USAGE)])
    out = releaser.review(root=release_board, db=db, cfg=cfg)

    assert (out.decision, out.notes, out.report) == ("HOLD", parse_release_notes(report1), report1)
    run = captured.steps[0]
    assert run.at == head1 and run.base == base        # at the trunk's head, diffed from the merge base
    assert run.worktree != release_board               # a throwaway worktree, not the board's checkout
    assert not run.worktree.exists()                   # …removed afterwards, with nothing left registered
    assert len(git(release_board, "worktree", "list").splitlines()) == 1
    assert captured.briefs[0] in run.message           # the step gets the brief message() built
    brief = captured.briefs[0]
    for text in ("gamma-t01", "gamma-t02", "packaging",        # every task being promoted…
                 "Ship the first greeting rule", "Ship the second greeting rule by hand",
                 "risk low", "risk medium", "Nothing outside the greeting",
                 "No new plans ship in this promotion",
                 _github(fake_gh)["prs"]["factory/gamma-t01"]["url"],
                 _github(fake_gh)["prs"]["factory/gamma-t02"]["url"],
                 "landed by factory land", "merged by a human", "edited",   # …and how each arrived
                 DIRECT_COMMIT, f"{RELEASE} has 1 commits {TRUNK} lacks",  # other commits, the warning
                 head1[:12], base[:12]):
        assert text in brief, text
    assert "gamma-t03" not in brief and "merge PR #" not in brief   # not the open task, not the merges
    assert sum(text == "(none)" for text in _brief_sections(brief).values()) == 1   # only earlier findings
    row = db.last_release_review(TRUNK, RELEASE)
    assert (row["trunk"], row["release"], row["head"], row["base"]) == (TRUNK, RELEASE, head1, base)
    assert row["outcome"] == "hold"
    assert row["notes"] == parse_release_notes(report1) and row["report"] == report1
    assert row["model"] == "openrouter:z-ai/glm-5.3"
    assert re.fullmatch(r"[0-9a-f]{12}", row["prompt_version"])
    assert (row["steps"], row["tokens_in"], row["tokens_out"], row["cost_usd"]) == (2, 100, 40, 1.0)
    assert row["started_at"] and row["ended_at"]
    assert db.release_review_at(head1)["id"] == row["id"]          # the review of this head
    assert _review_count(db) == 1                                  # one row per review
    assert db.last_release_review("other", RELEASE) is None and db.release_review_at("f" * 40) is None

    # the trunk moves: the next review is of a new head, and carries the last review's findings
    _commit_on_origin(release_board, TRUNK, "Move the trunk forward", "next.txt", "trunk moved\n")
    head2 = _remote_tip(release_board, TRUNK)
    report2 = ("## Release notes\n- the greeting rules ship\n\n"
               "## Findings\n- docs/fresh.txt:9: the second review moved a rule (gamma-t02) [minor]\n\n"
               "VERDICT: PROMOTE")
    _scripted_release(monkeypatch, [call("git_diff", stat=True), AIMessage(report2)])
    out = releaser.review(root=release_board, db=db, cfg=cfg)
    assert out.decision == "PROMOTE"
    assert captured.steps[1].at == head2 and captured.steps[1].base == base
    brief = captured.briefs[1]
    for text in ("docs/stale.txt:7", "Move the trunk forward", head2[:12], base[:12]):
        assert text in brief, text
    assert not any(text == "(none)" for text in _brief_sections(brief).values())
    row = db.last_release_review(TRUNK, RELEASE)
    assert (row["head"], row["outcome"]) == (head2, "promote")
    assert db.release_review_at(head1)["head"] == head1     # the older head keeps its own review
    assert _review_count(db) == 2

    # a review of the same head runs again, and reads the newest earlier review of a *different* head
    report2b = ("## Release notes\n- the second look still holds the release\n\n"
                "## Findings\n- docs/held.txt:3: the second look holds this back (gamma-t01) [major]\n\n"
                "VERDICT: HOLD")
    _scripted_release(monkeypatch, [call("git_diff", stat=True), AIMessage(report2b)])
    out = releaser.review(root=release_board, db=db, cfg=cfg)
    assert out.decision == "HOLD"                     # it runs again at the same head
    assert "docs/stale.txt:7" in captured.briefs[2]   # the newest earlier review of a different head…
    assert "docs/fresh.txt:9" not in captured.briefs[2]   # …not this head's own earlier review
    assert db.release_review_at(head2)["report"] == report2b   # the newest review of this head
    assert db.last_release_review(TRUNK, RELEASE)["report"] == report2b
    assert not captured.steps[2].worktree.exists()
    assert _review_count(db) == 3

    # every board has the table: this one, and one created before release reviews existed
    assert _review_columns(db.conn) == RELEASE_REVIEWS_COLUMNS
    old = tmp_path / "a-board-from-before"
    old.mkdir()
    _seed_an_old_board(old / "factory.db")
    older = open_db(old)
    try:
        assert _review_columns(older.conn) == RELEASE_REVIEWS_COLUMNS
    finally:
        older.close()


def test_a_failed_release_review_is_recorded_and_leaves_no_worktree(release_repo, home, monkeypatch):
    """A review that ends without a verdict is recorded as no_verdict, one whose run raises is
    recorded as error with the exception's message, and an interruption — Stopped or
    KeyboardInterrupt — is recorded as stopped; each is raised again, each row keeps the head it
    was reviewing, and no worktree is left behind. A review of the same head afterwards reads
    none of those failed attempts as its earlier findings, and the board answers with the newest
    review of the head."""
    captured = _capture_the_review(monkeypatch)
    db = open_db(home)
    cfg = C.load(release_repo)
    head = _remote_tip(release_repo, TRUNK)
    base = _on_the_origin(release_repo, "merge-base", f"origin/{TRUNK}", f"origin/{RELEASE}")

    no_verdict = AIMessage("## Release notes\n- nothing decided yet\n\n## Findings\n- none yet")
    _scripted_release(monkeypatch, [no_verdict])
    out = releaser.review(root=release_repo, db=db, cfg=cfg)
    assert out.decision is None and out.report == no_verdict.content
    row = db.release_review_at(head)
    assert (row["outcome"], row["head"], row["base"]) == ("no_verdict", head, base)
    assert row["notes"] == parse_release_notes(row["report"]) == "- nothing decided yet"
    assert captured.steps[0].at == head and captured.steps[0].base == base
    assert not captured.steps[0].worktree.exists()
    assert _review_count(db) == 1

    class BlowsUp(ScriptedReleaser):
        """A release model whose call fails, as a provider outage does."""
        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            raise RuntimeError("the release model blew up")

    monkeypatch.setattr(agents, "MODEL_RETRY", {"max_retries": 1, "initial_delay": 0.0})
    monkeypatch.setattr(agents, "build_model", lambda spec: BlowsUp(plays={"RELEASER": []}))
    with pytest.raises(RuntimeError, match="the release model blew up"):
        releaser.review(root=release_repo, db=db, cfg=cfg)
    row = db.release_review_at(head)
    assert row["outcome"] == "error" and "the release model blew up" in row["report"]
    assert row["head"] == head and row["base"] == base
    assert not captured.steps[1].worktree.exists()
    assert len(git(release_repo, "worktree", "list").splitlines()) == 1

    _scripted_release(monkeypatch, [call("git_diff", stat=True),
                                    AIMessage("## Release notes\n- one ships now\n\n## Findings\n- none\n\n"
                                              "VERDICT: PROMOTE")])
    out = releaser.review(root=release_repo, db=db, cfg=cfg)
    assert out.decision == "PROMOTE"                   # a failed attempt doesn't block the head
    brief = captured.briefs[2]
    assert sum(text == "(none)" for text in _brief_sections(brief).values()) == 3   # tasks, warning, findings
    assert "the release model blew up" not in brief and "nothing decided yet" not in brief
    assert db.release_review_at(head)["outcome"] == "promote"

    seen, raised = [], [Stopped()]

    class Interrupted:
        """A roles object whose step is interrupted mid-review, after the worktree is set up."""
        def __init__(self, *args, **kwargs):
            pass

        def step(self, step, ctx, *args, **kwargs):
            seen.append(SimpleNamespace(worktree=ctx.worktree, at=git(ctx.worktree, "rev-parse", "HEAD"),
                                        base=ctx.base_sha))
            raise raised[0]

    monkeypatch.setattr(agents, "LangChainRoles", Interrupted)
    with pytest.raises(Stopped):
        releaser.review(root=release_repo, db=db, cfg=cfg)
    assert db.release_review_at(head)["outcome"] == "stopped"
    assert seen[-1].at == head and seen[-1].base == base
    assert seen[-1].worktree != release_repo and not seen[-1].worktree.exists()

    raised[:] = [KeyboardInterrupt()]
    with pytest.raises(KeyboardInterrupt):
        releaser.review(root=release_repo, db=db, cfg=cfg)
    assert len(git(release_repo, "worktree", "list").splitlines()) == 1

    rows = db.conn.execute("SELECT id, outcome FROM release_reviews ORDER BY id").fetchall()
    assert [r["outcome"] for r in rows] == ["no_verdict", "error", "promote", "stopped", "stopped"]
    assert db.release_review_at(head)["id"] == rows[-1]["id"]    # the newest review of this head
    assert db.last_release_review(TRUNK, RELEASE)["id"] == rows[-1]["id"]
    assert _review_count(db) == 5
