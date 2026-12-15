"""The releaser: a read-only agent role that reviews a whole promotion — the change from the
release branch to the trunk, which carries several tasks that were each reviewed alone — and
reports release notes, findings and a VERDICT: PROMOTE or VERDICT: HOLD line.

Everything here is real (LangChain agents and tools, git) except the LLM — a scripted model
that plays the releaser — and GitHub: this suite fetches nothing. These tests cover the role
itself (release-review-t01): the shipped prompt and the parsers that read its report, the
role's configuration and printing, the release step with its tools, and the one reask a report
without a verdict gets. Recording reviews on the board arrives with release-review-t02."""

import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from factory import agents, config as C, flows
from factory.agents import (load_role, parse_release_notes, parse_release_verdict, prompt_source,
                            role_model, step_limit)
from factory.cli import main

from conftest import DEMO_CONFIG, git
from fake_model import call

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
