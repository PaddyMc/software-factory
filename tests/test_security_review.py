"""The security step (security-review-t04): a security reviewer agent ships with the factory.

factory/prompts/security.md and the `security` config role; the `# Security rules` and
`# Threat model` blocks the factory adds to a security step's system prompt whatever the prompt
file says; the read tools and git_diff the step runs with; and security.parse_findings /
security.verdict, which turn the report's `## Findings` section into the step's verdict — only a
critical or high finding with high confidence and a non-empty Exploit line blocks.

The pipeline half — a flow naming a security step, and the run outcome recorded on the
candidate — is security-review-t05 and lives in test_pipeline.py.
"""

import re
from pathlib import Path

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from factory import agents, config as C, flows as F, security
from factory.agents import Ctx, LangChainRoles, load_role, prompt_source, role_model, step_limit, step_model
from factory.cli import main
from factory.contracts import parse_text

from conftest import git, plan_text
from fake_model import ScriptedModel, call, scripts

PACKAGE = Path(__file__).resolve().parents[1] / "factory"
TASK_MESSAGE = "Security-review the change for task demo-t01. Start with git_diff(stat=True)."
NONE = "## Findings\n\nNone.\n"


def _ctx(worktree, events, base_sha="0" * 40, **kw) -> Ctx:
    task = parse_text(plan_text(), "p.md")[0]
    return Ctx(task=task, worktree=worktree, base_sha=base_sha, attempt=1, sandbox=None,
               record=events.append, log=lambda *a: None, **kw)


def _system(events) -> str:
    """The system prompt one step recorded in its transcript."""
    return next(e["content"] for e in events if e["type"] == "system")


def _human(events) -> str:
    """The task message one step recorded in its transcript."""
    return next(e["content"] for e in events if e["type"] == "human")


def _block(text: str, heading: str) -> str:
    """The text of one `# Heading` block: from the heading up to the next heading at that level."""
    rest = text[text.index(heading) + len(heading):]
    end = re.search(r"\n# ", rest)
    return rest[:end.start()] if end else rest


class _AnswerModel(BaseChatModel):
    """A scripted model that answers with the given replies whatever role the system prompt names,
    so these tests pin the security step itself and not fake_model's role names (fake_model's own
    SECURITY script is exercised by test_the_security_step_reads_and_diffs_but_cannot_write_or_run)."""

    replies: list

    @property
    def _llm_type(self):
        return "security-answer"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        step = sum(isinstance(m, AIMessage) for m in messages)
        return ChatResult(generations=[ChatGeneration(message=self.replies[min(step, len(self.replies) - 1)])])


def _security_step(monkeypatch, root, cfg, events, report, worktree=None, base_sha="0" * 40):
    """One security step whose model answers with `report`, under the given settings."""
    monkeypatch.setattr(agents, "build_model", lambda spec: _AnswerModel(replies=[AIMessage(report)]))
    return LangChainRoles(root, cfg=cfg).step(F.Step("security", "security"),
                                              _ctx(worktree or root, events, base_sha))


def _field(finding, name):
    """One field of a finding, whether parse_findings returns dicts or dataclasses."""
    return finding[name] if isinstance(finding, dict) else getattr(finding, name)


def _commit(repo, files):
    """Commit `files` in `repo` and return the sha the change started from."""
    base = git(repo, "rev-parse", "HEAD")
    for rel, text in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "change")
    return base


def _report(*findings: str) -> str:
    """A report whose `## Findings` section numbers the given findings; each entry is one finding's
    lines, continuation lines (Exploit:, Fix:) included, indented under its number."""
    return "## Findings\n\n" + "\n".join(f"{i}. {f}" for i, f in enumerate(findings, 1)) + "\n"


CRITICAL = ("[critical] [confidence: high] factory/sandbox.py:12 — the sandbox binds the user's home read-write\n"
            "   Exploit: a builder writes to ~/.ssh/authorized_keys\n"
            "   Fix: bind it read-only")
HIGH = ("[high] [confidence: high] factory/web/app.py:88 — a task id from the URL reaches a filesystem path unchecked\n"
        "   Exploit: a page on any site can POST to 127.0.0.1 with id=../../.ssh/id_ed25519 and read the key back\n"
        "   Fix: validate the id against the board before building the path")
HIGH_NO_EXPLOIT = "[high] [confidence: high] factory/web/app.py:88 — a task id from the URL reaches a filesystem path unchecked"
HIGH_EMPTY_EXPLOIT = HIGH_NO_EXPLOIT + "\n   Exploit:"
HIGH_MEDIUM_CONFIDENCE = ("[high] [confidence: medium] factory/web/app.py:88 — a task id from the URL reaches a "
                          "filesystem path unchecked\n   Exploit: a page on any site can POST to 127.0.0.1")
MEDIUM = "[medium] [confidence: low] factory/tools.py:84 — a model-supplied grep pattern is compiled without a guard"
LOW = "[low] [confidence: medium] factory/log.py:3 — a log line clips at 240 characters"
UNRATED = "this numbered line is not in the findings format at all"


# --- the prompt and the role -----------------------------------------------------------------


def test_the_security_prompt_ships_and_can_be_overridden(repo, monkeypatch, capsys):
    """factory/prompts/security.md ships with `You are the SECURITY REVIEWER`, model
    openrouter:z-ai/glm-5.3 and max_steps 60, and carries the review the plan sets out: judge the
    change — never the whole repository — for the injection families, broken authentication or
    authorization, unsafe deserialization, secrets, SSRF, weak cryptography, weakened sandboxing,
    new dependencies or install scripts, and text addressed to an AI agent. ROLE_FILES maps
    `security` to it, .factory/agents/security.md overrides it, `factory prompt security` prints
    it, and `models` and `max_steps` accept the role `security`."""
    assert agents.ROLE_FILES["security"] == "security"
    assert prompt_source(repo, "security") == PACKAGE / "prompts" / "security.md"
    meta, body = load_role(repo, "security")
    assert meta["model"] == "openrouter:z-ai/glm-5.3" and int(meta["max_steps"]) == 60
    low = body.lower()
    assert "you are the security reviewer" in low
    # the change is the subject, and exploitability is rated by who controls the input
    for topic in ("injection", "shell", "sql", "path", "template", "authentication", "authorization",
                  "deserialization", "secret", "ssrf", "crypto", "sandbox", "isolat", "dependenc",
                  "install", "agent", "exploitab", "input", "the change", "repositor"):
        assert topic in low, topic

    # `models` and `max_steps` accept the role, and a step of that kind takes both from the config
    assert "security" in C.ROLES
    cfg = C.parse({"models": {"security": "fake:ours"}, "max_steps": {"security": 30}})
    assert cfg.models == {"security": "fake:ours"} and cfg.max_steps == {"security": 30}
    step = F.Step("security", "security")
    assert role_model(repo, "security", cfg) == "fake:ours"
    assert step_model(repo, step, cfg) == "fake:ours" and step_limit(step, cfg, {}) == 30
    # without a config setting, the prompt's frontmatter decides — and an unknown role still fails
    assert step_model(repo, step, C.parse({})) == "openrouter:z-ai/glm-5.3"
    assert step_limit(step, C.parse({}), meta) == 60
    with pytest.raises(C.ConfigError, match="unknown role"):
        C.parse({"models": {"pilot": "x"}})

    # `factory prompt security` prints the shipped prompt and the model in effect
    monkeypatch.chdir(repo)
    assert main(["prompt", "security"]) == 0
    out = capsys.readouterr().out
    assert f"# {PACKAGE / 'prompts' / 'security.md'} · model openrouter:z-ai/glm-5.3" in out
    assert "You are the SECURITY REVIEWER" in out

    # and .factory/agents/security.md overrides it, for the loader and for the command
    d = repo / ".factory" / "agents"
    d.mkdir()
    (d / "security.md").write_text(
        "---\nmodel: openrouter:a/guard\nmax_steps: 9\n---\nYou are the SECURITY REVIEWER, ours.\n")
    assert prompt_source(repo, "security") == d / "security.md"
    assert main(["prompt", "security"]) == 0
    out = capsys.readouterr().out
    assert f"# {d / 'security.md'} · model openrouter:a/guard" in out
    assert "You are the SECURITY REVIEWER, ours." in out
    assert "openrouter:z-ai/glm-5.3" not in out


def test_security_rules_and_the_threat_model_join_the_system_prompt(tmp_path, monkeypatch):
    """A security step's system prompt gains a `# Security rules` block after the project rules —
    generated by the factory, so a repository's own prompt keeps them — and, when the config names
    one, a `# Threat model (PATH)` block after it holding the main checkout's file. Both blocks
    count toward the step's prompt version."""
    main_checkout = tmp_path / "main"
    (main_checkout / ".factory" / "agents").mkdir(parents=True)
    # a prompt file that says none of it: the blocks below must come from the factory
    (main_checkout / ".factory" / "agents" / "security.md").write_text(
        "You are the SECURITY REVIEWER, ours.\n")
    (main_checkout / "docs").mkdir()
    (main_checkout / "docs" / "threats.md").write_text("Our secrets live in the sandbox env.\n")
    worktree = tmp_path / "wt"
    (worktree / "docs").mkdir(parents=True)
    (worktree / "docs" / "threats.md").write_text("The worktree's own threat model.\n")
    cfg = C.parse({"security": {"guarded_paths": ["deploy/**"], "threat_model": "docs/threats.md"}})

    events: list = []
    out = _security_step(monkeypatch, main_checkout, cfg, events, report=NONE, worktree=worktree)
    system = _system(events)
    assert "You are the SECURITY REVIEWER, ours." in system            # the override is in force
    assert "# Security rules" in system
    assert system.index("# Project rules") < system.index("# Security rules")
    rules = _block(system, "# Security rules")
    low = rules.lower()
    # the findings format, the blocking rule, and the VERDICT rule
    for part in ("critical", "high", "medium", "low", "confidence", "exploit", "fix", "block"):
        assert part in low, part
    assert "VERDICT" in rules and "ignored" in low
    # `security` is set, so the guarded globs are named: the defaults and this repository's own
    assert ".github/**" in rules and "deploy/**" in rules
    # the threat model follows, from the main checkout, never the worktree
    assert system.index("# Security rules") < system.index("# Threat model (docs/threats.md)")
    threats = _block(system, "# Threat model (docs/threats.md)")
    assert "Our secrets live in the sandbox env." in threats
    assert "The worktree's own threat model." not in threats

    # the threat model counts toward the prompt version: the same step under a different threat
    # model gets a different version, and so does one whose guarded globs differ
    (main_checkout / "docs" / "threats.md").write_text("A rewritten threat model.\n")
    events = []
    rewritten = _security_step(monkeypatch, main_checkout, cfg, events, report=NONE, worktree=worktree)
    assert rewritten.prompt_version != out.prompt_version
    events = []
    unglobbed = _security_step(monkeypatch, main_checkout,
                               C.parse({"security": {"threat_model": "docs/threats.md"}}),
                               events, report=NONE, worktree=worktree)
    assert unglobbed.prompt_version != rewritten.prompt_version

    # with no `security:` at all the rules block is still there — it just names no globs, and the
    # config names no threat model
    events = []
    _security_step(monkeypatch, main_checkout, C.parse({}), events, report=NONE, worktree=worktree)
    system = _system(events)
    assert "# Security rules" in system and "# Threat model" not in system
    bare = _block(system, "# Security rules")
    assert ".github/**" not in bare and "deploy/**" not in bare


def test_a_long_threat_model_is_cut_and_says_so(tmp_path, monkeypatch):
    """The threat model block holds the file's first security.THREAT_MODEL_CAP (8000) characters,
    with a line saying so when it cut anything — and nothing said when it didn't."""
    assert security.THREAT_MODEL_CAP == 8000
    main_checkout = tmp_path / "main"
    (main_checkout / "docs").mkdir(parents=True)
    # 400 identical 25-character lines: 10000 characters, so the cap lands after exactly 320 of
    # them, and where the cut fell is countable
    line = "threat model filler line\n"
    body = line * 400
    assert len(body) == 10000
    (main_checkout / "docs" / "threats.md").write_text(body)
    cfg = C.parse({"security": {"threat_model": "docs/threats.md"}})

    events: list = []
    _security_step(monkeypatch, main_checkout, cfg, events, report=NONE)
    threats = _block(_system(events), "# Threat model (docs/threats.md)")
    assert threats.count(line) == security.THREAT_MODEL_CAP // len(line)    # 320: cut at the cap
    assert threats.count(line) < body.count(line)
    said = next(l for l in threats.splitlines() if "8000" in l)
    assert re.search(r"(?i)cut|truncat|shorten|only the first", said), said

    # a threat model inside the cap is included in full, and says nothing about any cut
    (main_checkout / "docs" / "threats.md").write_text("Short and complete.\n")
    events = []
    _security_step(monkeypatch, main_checkout, cfg, events, report=NONE)
    threats = _block(_system(events), "# Threat model (docs/threats.md)")
    assert "Short and complete." in threats
    assert "8000" not in threats and not re.search(r"(?i)\b(cut|truncat|shorten)\b", threats)


# --- the step's tools and task message --------------------------------------------------------


def test_the_security_step_reads_and_diffs_but_cannot_write_or_run(repo, monkeypatch):
    """A security step gets the read tools and git_diff — never the write tools, never `run` — and
    its task message tells it to security-review the change, starting with the diff. The shared
    fake-model scripts play the security role (fake_model.py's SECURITY script), and those same
    scripts still play the other roles unchanged."""
    plays = scripts(review_verdicts=["APPROVE"])
    monkeypatch.setattr(agents, "build_model", lambda spec: ScriptedModel(plays=plays))
    toolsets, real = [], agents.create_agent
    def capture(model, tools, **kw):
        toolsets.append([t.name for t in tools])
        return real(model, tools, **kw)
    monkeypatch.setattr(agents, "create_agent", capture)

    roles = LangChainRoles(repo, cfg=C.load(repo))
    events: list = []
    out = roles.step(F.Step("security", "security"), _ctx(repo, events))
    assert out.steps >= 1, out.stopped                       # the shared scripts played the step
    assert toolsets[-1] == ["read_file", "list_dir", "grep", "git_diff"]
    assert "run" not in toolsets[-1] and "write_file" not in toolsets[-1]
    assert _human(events) == TASK_MESSAGE

    # the other roles still play their own scripts under the same plays
    assert plays["REVIEWER"][0] == call("git_diff", stat=True)
    events = []
    review = roles.step(F.Step("review", "review"), _ctx(repo, events))
    assert review.verdict == "APPROVE"
    assert _human(events).startswith("Review the change for task demo-t01.")


def test_guarded_paths_in_the_change_are_listed_in_the_task_message(repo, monkeypatch):
    """When `security` is set and the change under review touches guarded paths, the task message
    gains a `# Guarded paths in this change` block listing them — and only then: without
    `security`, or with no guarded path in the change, there is no such block."""
    cfg = C.parse({"security": {"guarded_paths": ["deploy/**"]}})
    base = _commit(repo, {".github/workflows/ci.yml": "name: ci\n"})       # a guarded default

    events: list = []
    _security_step(monkeypatch, repo, cfg, events, report=NONE, base_sha=base)
    human = _human(events)
    assert human.startswith(TASK_MESSAGE)
    assert ".github/workflows/ci.yml" in _block(human, "# Guarded paths in this change")

    # a change that touches nothing guarded gets no block
    head = _commit(repo, {"src/plain.txt": "plain\n"})
    events = []
    _security_step(monkeypatch, repo, cfg, events, report=NONE, base_sha=head)
    assert "# Guarded paths in this change" not in _human(events)

    # and neither does a guarded change when `security` is not set at all
    events = []
    _security_step(monkeypatch, repo, C.parse({}), events, report=NONE, base_sha=base)
    assert "# Guarded paths in this change" not in _human(events)


# --- findings and the verdict ------------------------------------------------------------------


def test_findings_are_parsed_with_severity_confidence_and_exploit():
    """parse_findings reads the report's `## Findings` section: each numbered line is
    `[SEVERITY] [confidence: LEVEL] LOCATION — TITLE` with optional `Exploit:` and `Fix:` lines
    under it; `None.` means no findings; a numbered line it can't parse is kept anyway, and a
    numbered line outside the section is not a finding."""
    report = """## What I checked

1. the diff itself, nothing else

## Findings

1. [high] [confidence: high] factory/web/app.py:88 — a task id from the URL reaches a filesystem path unchecked
   Exploit: a page on any site can POST to 127.0.0.1 with id=../../.ssh/id_ed25519 and read the key back
   Fix: validate the id against the board before building the path
2. [medium] [confidence: low] factory/tools.py:84 — a model-supplied grep pattern is compiled without a guard
   Exploit: a pathological regex stalls the step for minutes
3. [critical] [confidence: high] factory/sandbox.py:12 — the sandbox binds the user's home read-write
   Fix: bind it read-only
4. [low] [confidence: medium] factory/log.py:3 — a log line clips at 240 characters
5. this numbered line is not in the findings format at all

## Notes

Done reviewing.
"""
    findings = security.parse_findings(report)
    assert len(findings) == 5            # four parsed, plus the unparsable numbered line kept
    one, two, three, four, five = findings
    assert _field(one, "severity") == "high" and _field(one, "confidence") == "high"
    assert _field(one, "location") == "factory/web/app.py:88"
    assert _field(one, "title") == "a task id from the URL reaches a filesystem path unchecked"
    assert _field(one, "exploit") == ("a page on any site can POST to 127.0.0.1 with "
                                     "id=../../.ssh/id_ed25519 and read the key back")
    assert _field(one, "fix") == "validate the id against the board before building the path"
    assert (_field(two, "severity"), _field(two, "confidence")) == ("medium", "low")
    assert not _field(two, "fix")                                  # no Fix line under it
    assert (_field(three, "severity"), _field(three, "confidence")) == ("critical", "high")
    assert not _field(three, "exploit")                            # no Exploit line under it
    assert _field(three, "fix") == "bind it read-only"
    assert (_field(four, "severity"), _field(four, "confidence")) == ("low", "medium")
    assert five is not None                                        # the unrated finding is kept

    # `None.` under the heading means no findings at all
    assert not security.parse_findings(NONE)


@pytest.mark.parametrize("report, want", [
    (_report(CRITICAL), ("CHANGES", "CHANGES (1 blocking)")),
    (_report(HIGH), ("CHANGES", "CHANGES (1 blocking)")),
    (_report(HIGH, MEDIUM), ("CHANGES", "CHANGES (1 blocking)")),
    (_report(HIGH, CRITICAL, LOW), ("CHANGES", "CHANGES (2 blocking)")),
    (_report(HIGH_NO_EXPLOIT), ("APPROVE", "APPROVE (1 below threshold)")),
    (_report(HIGH_EMPTY_EXPLOIT), ("APPROVE", "APPROVE (1 below threshold)")),
    (_report(HIGH_MEDIUM_CONFIDENCE), ("APPROVE", "APPROVE (1 below threshold)")),
    (_report(MEDIUM), ("APPROVE", "APPROVE (1 below threshold)")),
    (_report(LOW), ("APPROVE", "APPROVE (1 below threshold)")),
    (_report(LOW, MEDIUM), ("APPROVE", "APPROVE (2 below threshold)")),
    (_report(UNRATED), ("APPROVE", "APPROVE (1 below threshold)")),
    (NONE, ("APPROVE", "APPROVE")),
    ("Nothing to report.\n", ("CHANGES", "CHANGES (unparsed)")),
], ids=["critical", "high", "high-plus-below", "counts-only-the-blocking-ones", "no-exploit-line",
        "empty-exploit-line", "medium-confidence", "medium-severity", "low-severity",
        "two-below-threshold", "unratable-never-blocks", "none", "no-findings-heading"])
def test_only_confident_high_findings_with_an_exploit_block(report, want):
    """A table of findings against verdicts and outcomes: only a critical or high finding with
    high confidence and a non-empty Exploit line blocks; the outcome counts the blocking ones, or
    the findings that stayed below the threshold, and a report with no `## Findings` heading fails
    safe as `CHANGES (unparsed)`."""
    assert security.verdict(report) == want


def test_a_report_without_findings_counts_as_changes_unparsed(repo, monkeypatch):
    """A report with no `## Findings` heading fails safe whatever else it says — even a numbered
    list — and a security step takes its Output.verdict from that, not from any verdict parser."""
    prose = ("I read the whole diff and found nothing worth reporting.\n\n"
             "1. no problems at all\n\n2. nothing blocking\n")
    assert security.verdict(prose) == ("CHANGES", "CHANGES (unparsed)")
    events: list = []
    out = _security_step(monkeypatch, repo, C.load(repo), events, report=prose)
    assert out.verdict == "CHANGES"


def test_a_verdict_line_is_ignored(repo, monkeypatch):
    """A VERDICT line in a security report changes nothing: the factory computes the verdict from
    the findings, and a security step never asks again for a missing VERDICT line — that re-ask is
    the reviewer's."""
    assert security.verdict(_report(HIGH) + "\nVERDICT: APPROVE\n") == ("CHANGES", "CHANGES (1 blocking)")
    assert security.verdict(NONE + "\nVERDICT: CHANGES\n") == ("APPROVE", "APPROVE")

    events: list = []
    out = _security_step(monkeypatch, repo, C.load(repo), events, report=_report(HIGH) + "\nVERDICT: APPROVE\n")
    assert out.verdict == "CHANGES"                       # the findings block, not the report's line
    assert out.reasked is False and not [e for e in events if e["type"] == "reask"]

    # and a report with no VERDICT line at all is not asked for one either
    events = []
    out = _security_step(monkeypatch, repo, C.load(repo), events, report=_report(HIGH))
    assert out.verdict == "CHANGES" and out.reasked is False
    assert not [e for e in events if e["type"] == "reask"]
