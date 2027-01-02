"""The system prompt's repository guidance is a setting, and settings come from the main
checkout (docs/architecture.md#policy), never from a task worktree: an agent that edits
AGENTS.md — or adds a guidance file the main checkout lacks — in its own worktree must not
change the prompt its reviewer, its verifier or its next attempt sees (security-review-t01).

`LangChainRoles` reads .factory/agents/ and .factory/config.yaml from its `root`, the main
checkout; these tests pin the `# Repository guidance (NAME)` block to that same root. The
end-to-end half of the coverage — a builder rewriting AGENTS.md on the demo repository —
lives in test_pipeline.py.
"""

from pathlib import Path

from langchain_core.messages import AIMessage

from factory import agents
from factory.agents import Ctx, LangChainRoles
from factory.contracts import parse_text

from conftest import plan_text
from fake_model import ScriptedModel

MAIN_GUIDANCE = "# The main checkout's guidance\n"
WORKTREE_GUIDANCE = "# The worktree's rewritten guidance\n"


def _checkout(parent: Path, main_guidance: dict[str, str], worktree_guidance: dict[str, str]) -> tuple[Path, Path]:
    """A main checkout (role overrides for the four agent steps plus the given guidance files)
    and, beside it, a worktree directory that holds only the worktree's own guidance files."""
    main = parent / "main"
    d = main / ".factory" / "agents"
    d.mkdir(parents=True)
    for role in ("planner", "builder", "reviewer", "verifier"):
        verdict = ("\n\nEnd with VERDICT: APPROVE or VERDICT: CHANGES." if role == "reviewer" else "")
        (d / f"{role}.md").write_text(
            f"---\nmodel: fake:x\nmax_steps: 20\n---\nYou are the {role.upper()} for one task.{verdict}\n")
    for name, text in main_guidance.items():
        (main / name).write_text(text)
    worktree = parent / "wt"
    worktree.mkdir()
    for name, text in worktree_guidance.items():
        (worktree / name).write_text(text)
    return main, worktree


def _ctx(worktree: Path, events: list) -> Ctx:
    task = parse_text(plan_text(), "p.md")[0]
    return Ctx(task=task, worktree=worktree, base_sha="0" * 40, attempt=1, sandbox=None,
               record=events.append, log=lambda *a: None)


def _system(events: list) -> str:
    """The system prompt one step recorded in its transcript."""
    return next(e["content"] for e in events if e["type"] == "system")


def test_guidance_comes_from_the_main_checkout_not_the_worktree(tmp_path, monkeypatch):
    """Every agent step builds its `# Repository guidance (NAME)` block from the first guidance
    file that exists in LangChainRoles.root — the main checkout its role prompts and config come
    from — and never from ctx.worktree, so a worktree whose AGENTS.md differs from the main
    checkout's still gets the main checkout's guidance."""
    main, worktree = _checkout(tmp_path, {"AGENTS.md": MAIN_GUIDANCE}, {"AGENTS.md": WORKTREE_GUIDANCE})
    assert (main / "AGENTS.md").read_text() != (worktree / "AGENTS.md").read_text()   # the scenario is real
    plays = {"PLANNER": [AIMessage("the plan")],
             "BUILDER": [AIMessage("Wrote the greeting.\nRESULT: DONE")],
             "REVIEWER": [AIMessage("## Findings\n1. [minor] ok\n\nVERDICT: APPROVE")],
             "VERIFIER": [AIMessage("## What changed\n- the greeting")],
             "_calls": [], "_verdicts": []}
    monkeypatch.setattr(agents, "build_model", lambda spec: ScriptedModel(plays=plays))

    roles = LangChainRoles(main)
    for run in (roles.plan, roles.build, roles.review, roles.verify):
        events: list = []
        out = run(_ctx(worktree, events))
        assert out.stopped is None and out.steps == 1, out.stopped          # the step really ran
        system = _system(events)
        assert f"# Repository guidance (AGENTS.md)\n\n{MAIN_GUIDANCE}" in system
        assert WORKTREE_GUIDANCE not in system
        assert system.count("# Repository guidance (") == 1


def test_a_guidance_file_only_in_the_worktree_is_not_read(tmp_path, monkeypatch):
    """A guidance file the main checkout lacks is not the guidance, even when the worktree holds
    it: with CLAUDE.md as the main checkout's first existing guidance file, a worktree AGENTS.md
    is ignored. And with no guidance file in the main checkout at all, the block is left out
    whatever the worktree holds."""
    plays = {"PLANNER": [AIMessage("the plan")], "_calls": [], "_verdicts": []}
    monkeypatch.setattr(agents, "build_model", lambda spec: ScriptedModel(plays=plays))

    # The worktree's AGENTS.md — a file the main checkout lacks — loses to the main checkout's
    # CLAUDE.md, the first of the configured guidance files that exists there.
    main, worktree = _checkout(tmp_path / "a", {"CLAUDE.md": MAIN_GUIDANCE}, {"AGENTS.md": WORKTREE_GUIDANCE})
    events: list = []
    LangChainRoles(main).plan(_ctx(worktree, events))
    system = _system(events)
    assert f"# Repository guidance (CLAUDE.md)\n\n{MAIN_GUIDANCE}" in system
    assert "# Repository guidance (AGENTS.md)" not in system
    assert WORKTREE_GUIDANCE not in system
    assert system.count("# Repository guidance (") == 1

    # With no guidance file in the main checkout, the block is left out whatever the worktree holds.
    bare, full_worktree = _checkout(tmp_path / "b", {},
                                    {"AGENTS.md": WORKTREE_GUIDANCE, "CLAUDE.md": "# Worktree CLAUDE\n"})
    events = []
    LangChainRoles(bare).plan(_ctx(full_worktree, events))
    system = _system(events)
    assert "# Repository guidance" not in system
    assert WORKTREE_GUIDANCE not in system and "# Worktree CLAUDE" not in system
