"""`factory init` sets a repository up; the role prompts and skills ship with the factory and stay generic.

The factory's own docs describe what it ships: the tests at the end pin build candidates and the selector
in docs/architecture.md, docs/reference.md, NEXT.md, the config template and the factory-ops skill."""

import json
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from factory import config as C
from factory import contracts
from factory import flows
from factory import handoff
from factory import prbody
from factory.agents import (ROLE_FILES, load_role, missing_keys, parse_verdict, prompt_source,
                            role_model, role_models, step_limit)
from factory.cli import main
from factory.scaffold import BEGIN, END, SKILLS

PACKAGE = Path(__file__).resolve().parents[1] / "factory"
SPECIFIC = ("Cleartree", "did-spec", "did:tree", "tools/factory", "NEXT.md")   # the project this was extracted from


@pytest.fixture
def initialised(repo, monkeypatch, capsys):
    (repo / ".factory/config.yaml").unlink()
    monkeypatch.chdir(repo)
    assert main(["init"]) == 0
    capsys.readouterr()
    return repo


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    """An empty git repository: no plans, no guidance, no config."""
    r = tmp_path / "fresh"
    r.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(r)], check=True)
    monkeypatch.chdir(r)
    return r


def test_init_writes_config_skills_session_log_and_guidance(initialised):
    cfg = C.load(initialised)
    assert cfg.name == "repo" and cfg.e2e is None and cfg.session_log == "docs/sessions" and cfg.unit_tests == ()
    for skill in SKILLS:
        source = initialised / f".claude/skills/{skill}"
        codex = initialised / f".agents/skills/{skill}"
        assert (source / "SKILL.md").is_file()
        assert codex.is_symlink() and not codex.readlink().is_absolute()
        assert codex.samefile(source)
    assert (initialised / ".agents/skills/factory-ops/references/troubleshooting.md").is_file()
    for skill in ("plan-workstream", "review-task"):
        policy = initialised / f".agents/skills/{skill}/agents/openai.yaml"
        assert yaml.safe_load(policy.read_text())["policy"]["allow_implicit_invocation"] is False
    assert (initialised / "docs/sessions/README.md").is_file()
    assert not (initialised / ".factory/agents").exists()                  # prompts ship with the factory
    assert not (initialised / "docs/plans/example.md").exists()            # the repo already has plans
    guidance = (initialised / "AGENTS.md").read_text()
    assert guidance.startswith("# Demo repo\n") and guidance.count(BEGIN) == 1 and "factory status --refresh" in guidance


def test_init_in_an_empty_repo_gets_a_valid_starter_plan(fresh, capsys):
    (fresh / "pyproject.toml").write_text("[project]\nname = 'x'\n")
    assert main(["init", "--no-session-log"]) == 0
    cfg = C.load(fresh)
    assert cfg.name == "fresh" and cfg.session_log is None and cfg.unit_tests == ("uv run pytest -q",)
    assert not (fresh / "docs/sessions").exists()
    assert (fresh / "AGENTS.md").read_text().startswith(BEGIN)
    plan = fresh / "docs/plans/example.md"
    tasks, errs = contracts.validate_plan(plan, fresh)
    assert errs == [] and [t.id for t in tasks] == ["example-t01"]
    capsys.readouterr()
    assert main(["validate-plan"]) == 0
    out = capsys.readouterr().out
    assert "ok   docs/plans/example.md (1 tasks)" in out and "warn" not in out     # runnable by the factory


def test_rust_repos_get_cargo_unit_tests_and_a_custom_session_log(fresh):
    (fresh / "Cargo.toml").write_text("[workspace]\n")
    assert main(["init", "--session-log", "notes/log"]) == 0
    cfg = C.load(fresh)
    assert cfg.unit_tests == ("cargo test --workspace",) and cfg.session_log == "notes/log"
    assert (fresh / "notes/log/README.md").is_file()


def test_the_config_template_documents_trunk_and_land(initialised, capsys):
    text = (PACKAGE / "templates" / "config.yaml").read_text()

    # Both settings ship commented out: a fresh `factory init` keeps today's behaviour.
    assert not re.search(r"^(trunk|land):", text, re.M)
    trunk = next(l for l in text.splitlines() if l.startswith("# trunk:"))
    assert re.match(r"# trunk: \S+\s+# ", trunk)          # a branch to copy, and one line on what it does

    # One commented line per land setting, each with its own description.
    block = re.search(r"^# land:.*(?:\n#.*)*", text, re.M).group(0)
    for key, value in (("release", "main"), ("method", "squash"), ("max_holds", "2"),
                       ("require_checks", "true")):
        line = next(l for l in block.splitlines() if f"{key}:" in l)
        assert re.match(rf"#\s+{key}: {value}\s+# ", line), key

    # land.release is where the promotion PR goes, and a human merges it.
    release = next(l for l in block.splitlines() if "release:" in l)
    assert "promotion PR" in release and "human" in release

    # `factory config` shows both settings.
    capsys.readouterr()
    assert main(["config"]) == 0
    out = capsys.readouterr().out
    assert "trunk:" in out and "land:" in out


def test_the_config_template_documents_the_wiki():
    """`wiki` ships commented out, naming the directory the knowledge crew keeps (wiki-t01), so a
    fresh `factory init` leaves the wiki off."""
    text = (PACKAGE / "templates" / "config.yaml").read_text()
    assert not re.search(r"^wiki:", text, re.M)          # nothing uncommented: off by default
    assert re.search(r"^# wiki: docs/wiki\b", text, re.M)   # the directory to copy


def test_the_section_goes_to_the_guidance_file_agents_read(fresh):
    (fresh / "CLAUDE.md").write_text("# Mine\n")
    assert main(["init", "--no-skills"]) == 0
    assert not (fresh / "AGENTS.md").exists()                            # agents read the first that exists
    assert (fresh / "CLAUDE.md").read_text().startswith("# Mine\n\n" + BEGIN)
    assert not (fresh / ".claude").exists()
    assert not (fresh / ".agents").exists()


def test_rerun_keeps_files_and_replaces_only_the_section(initialised, capsys):
    skill = initialised / ".claude/skills/review-task/SKILL.md"
    skill.write_text("mine")
    agents = initialised / "AGENTS.md"
    text = agents.read_text()
    inside = text[text.index(BEGIN):text.index(END) + len(END)]
    agents.write_text(text.replace(inside, BEGIN + "\nstale\n" + END) + "\n## Later notes\n")
    assert main(["init"]) == 0
    out = capsys.readouterr().out
    assert skill.read_text() == "mine" and "keep   .claude/skills/review-task (exists; --force overwrites)" in out
    assert "update AGENTS.md (factory section replaced)" in out
    assert agents.read_text() == text + "\n## Later notes\n"
    assert main(["init"]) == 0 and "keep   AGENTS.md (factory section up to date)" in capsys.readouterr().out
    assert main(["init", "--force"]) == 0
    assert skill.read_text() != "mine" and agents.read_text().count(BEGIN) == 1
    codex = initialised / ".agents/skills/review-task"
    assert codex.is_symlink() and (codex / "SKILL.md").read_text() == skill.read_text()


def test_init_adds_codex_links_to_an_existing_installation(fresh):
    skill = fresh / ".claude/skills/plan-workstream/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("custom planning instructions")

    assert main(["init"]) == 0
    codex = fresh / ".agents/skills/plan-workstream"
    assert codex.is_symlink() and (codex / "SKILL.md").read_text() == "custom planning instructions"
    assert main(["init"]) == 0
    assert skill.read_text() == "custom planning instructions"


@pytest.mark.parametrize("kind", ["file", "directory"])
def test_init_preserves_existing_codex_skills_even_with_force(fresh, kind):
    codex = fresh / ".agents/skills/review-task"
    codex.parent.mkdir(parents=True)
    if kind == "directory":
        codex.mkdir()
        custom = codex / "SKILL.md"
    else:
        custom = codex
    custom.write_text("custom review instructions")

    for args in (["init"], ["init", "--force"]):
        assert main(args) == 0
        assert not codex.is_symlink() and custom.read_text() == "custom review instructions"
        assert (fresh / ".agents/skills/plan-workstream/SKILL.md").is_file()


@pytest.mark.parametrize("dangling", [False, True])
def test_force_replaces_a_different_codex_symlink_without_modifying_its_target(fresh, dangling):
    target = fresh / "custom-review"
    if not dangling:
        target.mkdir()
        (target / "SKILL.md").write_text("custom review instructions")
    codex = fresh / ".agents/skills/review-task"
    codex.parent.mkdir(parents=True)
    codex.symlink_to(target, target_is_directory=True)

    assert main(["init"]) == 0
    assert codex.readlink() == target
    assert main(["init", "--force"]) == 0
    assert codex.samefile(fresh / ".claude/skills/review-task")
    if dangling:
        assert not target.exists()
    else:
        assert (target / "SKILL.md").read_text() == "custom review instructions"


@pytest.mark.parametrize("force", [False, True])
def test_no_skills_leaves_existing_skills_and_links_untouched(initialised, force):
    source = initialised / ".claude/skills/review-task/SKILL.md"
    source.write_text("custom review instructions")
    codex = initialised / ".agents/skills/review-task"
    codex.unlink()
    codex.symlink_to("custom-review", target_is_directory=True)

    assert main(["init", "--no-skills", *(["--force"] if force else [])]) == 0
    assert source.read_text() == "custom review instructions" and codex.readlink() == Path("custom-review")


@pytest.mark.parametrize("skill", SKILLS)
def test_skills_are_valid_and_generic(skill):
    root = PACKAGE / "templates/skills" / skill
    text = (root / "SKILL.md").read_text()
    front = yaml.safe_load(re.match(r"\A---\n(.*?)\n---\n", text, re.S).group(1))
    assert front["name"] == skill and len(front["description"]) <= 1024
    assert ("Explicit-invocation only" in front["description"]) == (skill != "factory-ops")
    assert "factory " in text
    for f in root.rglob("*.md"):
        for specific in (*SPECIFIC, "crates/"):
            assert specific not in f.read_text(), (f, specific)


def test_this_repository_uses_the_factory_it_ships():
    """The factory's own repository has the skills, guidance and config comments `factory init` ships:
    a change to a template is copied here too (.claude/skills/<skill>/, AGENTS.md, .factory/config.yaml)."""
    repo = PACKAGE.parent
    for skill in SKILLS:
        shipped, installed = PACKAGE / "templates/skills" / skill, repo / ".claude/skills" / skill
        files = sorted(p.relative_to(shipped) for p in shipped.rglob("*") if p.is_file())
        assert files == sorted(p.relative_to(installed) for p in installed.rglob("*") if p.is_file()), installed
        for rel in files:
            assert (installed / rel).read_text() == (shipped / rel).read_text(), f"copy {shipped / rel} to {installed / rel}"
        assert (repo / ".agents/skills" / skill).readlink() == Path(f"../../.claude/skills/{skill}")
    guidance = (repo / "AGENTS.md").read_text()
    assert guidance[guidance.index(BEGIN) + len(BEGIN):guidance.index(END)].strip() == \
        (PACKAGE / "templates/agents-section.md").read_text().strip()
    lines = iter((repo / C.CONFIG_PATH).read_text().splitlines())
    for prose in (line for line in (PACKAGE / "templates/config.yaml").read_text().splitlines() if re.match(r"# [A-Z]", line)):
        assert prose in lines, f"{C.CONFIG_PATH} lacks (or reorders) the template's comment {prose!r}"
    C.load(repo)                                                  # and it is valid, flows included


def test_nothing_in_the_package_names_the_original_project():
    for f in PACKAGE.rglob("*"):
        if f.is_file() and f.suffix in (".py", ".md", ".yaml"):
            for specific in SPECIFIC:
                assert specific not in f.read_text(), (f, specific)


@pytest.mark.parametrize("role", list(ROLE_FILES))
def test_role_prompts_ship_with_the_factory(repo, role):
    assert prompt_source(repo, role) == PACKAGE / "prompts" / f"{ROLE_FILES[role]}.md"
    meta, body = load_role(repo, role)
    assert re.match(r"^openrouter:[\w.-]+/[\w.:-]+$", meta["model"]) and int(meta["max_steps"]) > 0
    # wiki-reviewer.md opens "You are the WIKI REVIEWER" (wiki-t05), not the file stem upper-cased.
    opening = "WIKI REVIEWER" if role == "wiki_review" else ROLE_FILES[role].upper()
    assert f"You are the {opening}" in body
    assert "crates/" not in body                                  # project-specific rules come from config


def test_prompt_command_shows_the_prompt_in_effect(repo, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    assert main(["prompt", "reviewer"]) == 0
    out = capsys.readouterr().out
    assert out.startswith(f"# {PACKAGE / 'prompts/reviewer.md'} · model openrouter:") and "VERDICT: APPROVE" in out
    assert main(["prompt", "judge"]) == 2


def test_prompt_command_shows_the_ingester(repo, monkeypatch, capsys):
    """`factory prompt ingest` prints the ingester's shipped prompt, the knowledge crew's own role."""
    monkeypatch.chdir(repo)
    assert main(["prompt", "ingest"]) == 0
    out = capsys.readouterr().out
    assert out.startswith(f"# {PACKAGE / 'prompts/ingester.md'} · model openrouter:")
    assert "You are the INGESTER" in out
    assert main(["prompt", "ingester"]) == 0                       # the prompt file's stem answers too


def test_a_repository_can_override_a_prompt_and_set_models(repo):
    override = repo / ".factory/agents/reviewer.md"
    override.parent.mkdir(parents=True)
    override.write_text("---\nmodel: openrouter:a/override\nmax_steps: 5\n---\nYou are our REVIEWER.\n")
    assert load_role(repo, "review") == ({"model": "openrouter:a/override", "max_steps": 5}, "You are our REVIEWER.\n")
    shipped = load_role(repo, "plan")[0]["model"]
    cfg = C.parse({"models": {"plan": "anthropic:claude-x"}, "max_steps": {"build": 7}})
    models = role_models(repo, cfg=cfg)         # per role: ROLE_FILES also carries the roles added since
    assert models["plan"] == "anthropic:claude-x" and models["build"] == load_role(repo, "build")[0]["model"]
    assert models["review"] == "openrouter:a/override" and models["verify"] == load_role(repo, "verify")[0]["model"]
    assert set(role_models(repo, "openai:gpt-x", cfg).values()) == {"openai:gpt-x"}      # --model wins
    assert shipped.startswith("openrouter:") and cfg.max_steps == {"build": 7}


@pytest.mark.parametrize("data, error", [
    ({"models": {"planner": "x"}}, "unknown role"),
    ({"max_steps": {"build": "lots"}}, "positive integers"),
    ({"max_steps": {"build": 0}}, "positive integers"),
])
def test_bad_role_settings_are_rejected(data, error):
    with pytest.raises(C.ConfigError, match=error):
        C.parse(data)


def test_verifier_prompt_asks_for_the_fixed_shape(repo):
    meta, body = load_role(repo, "verify")
    assert meta == {"model": "openrouter:deepseek/deepseek-v4-flash-0731", "max_steps": 30}
    assert body.startswith("You are the VERIFIER")
    for text in ("TITLE: ", "## What changed", "## What to check", "1 to 5 bullets", "0 to 6 bullets"):
        assert text in body
    examples = re.findall(r"```markdown\n(.*?)\n```", body, re.S)
    assert len(examples) == 1
    summary = prbody.parse_summary(examples[0])
    assert summary is not None and summary.title and summary.changed and summary.check


def test_reviewer_prompt_matches_verdict_parser(repo):
    _, body = load_role(repo, "review")
    assert "VERDICT: APPROVE" in body and "VERDICT: CHANGES" in body
    assert parse_verdict("text\nVERDICT: APPROVE\n") == "APPROVE"
    assert parse_verdict("looks fine to me") == "CHANGES"          # missing verdict fails safe
    assert parse_verdict("VERDICT: APPROVE\n...\nVERDICT: CHANGES") == "CHANGES"


def test_missing_provider_key_is_reported_before_work(repo):
    models = role_models(repo)
    assert missing_keys(models, {}) == ["OPENROUTER_API_KEY"]
    assert missing_keys(models, {"OPENROUTER_API_KEY": "x"}) == []
    assert missing_keys(role_models(repo, "anthropic:claude-opus-5-5"), {"OPENROUTER_API_KEY": "x"}) == ["ANTHROPIC_API_KEY"]


def test_config_command_prints_effective_settings(initialised, capsys):
    assert main(["config"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("# .factory/config.yaml;") and "name: repo" in out and "plans:" in out and "models: {}" in out


def test_selector_prompt_matches_choice_parser(repo):
    """The select prompt asks for the CHOICE line the choice parser reads."""
    from factory.agents import parse_choice
    meta, body = load_role(repo, "select")
    assert meta == {"model": "openrouter:z-ai/glm-5.3", "max_steps": 30}
    assert body.startswith("You are the SELECTOR") and "CHOICE:" in body
    assert parse_choice("## Choice\n\nCandidate 2 fits the contract best.\n\nCHOICE: 2") == 2
    assert parse_choice("CHOICE: 1\n\nOn reflection.\n\nCHOICE: 3") == 3      # the last matching line wins
    assert parse_choice("I could not decide between the candidates.") is None  # a missing line is no choice


def test_the_select_role_can_be_configured_overridden_and_printed(repo, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    meta, _ = load_role(repo, "select")
    cfg = C.parse({"models": {"select": "openrouter:z-ai/glm-5.2"}, "max_steps": {"select": 9}})
    step = flows.Step("select", "select")
    assert role_model(repo, "select", cfg) == "openrouter:z-ai/glm-5.2"       # models.select
    assert step_limit(step, cfg, meta) == 9 and step_limit(step, C.parse({}), meta) == 30

    assert main(["prompt", "select"]) == 0                                   # factory prompt select prints it
    out = capsys.readouterr().out
    assert out.startswith(f"# {PACKAGE / 'prompts/selector.md'} · model openrouter:z-ai/glm-5.3") and "CHOICE:" in out

    override = repo / ".factory/agents/selector.md"          # a repository can replace the shipped prompt
    override.parent.mkdir(parents=True)
    override.write_text("---\nmodel: fake:select\nmax_steps: 5\n---\nYou are our SELECTOR.\n")
    assert prompt_source(repo, "select") == override
    assert load_role(repo, "select") == ({"model": "fake:select", "max_steps": 5}, "You are our SELECTOR.\n")


# What the factory ships, it documents (flow-tuning-t05): build candidates and the selector, in its own
# docs, in the config template it scaffolds, and in the factory-ops skill.


def _doc(name: str) -> str:
    """One of the factory's own docs: they describe what the factory does."""
    return (PACKAGE.parent / "docs" / name).read_text()


def _section(text: str, heading: str) -> str:
    """A markdown section: the text under `heading`, up to the next heading of the same or higher level."""
    level = len(heading) - len(heading.lstrip("#"))
    _, found, rest = text.partition("\n" + heading + "\n")
    assert found, f"no {heading!r} heading"
    lines = []
    for line in rest.splitlines():
        if line.strip() == "---" or re.match(rf"^#{{1,{level}}} ", line):
            break
        lines.append(line)
    return "\n".join(lines)


def _table(text: str) -> list[str]:
    """The first markdown table in `text`, its header row included."""
    rows = []
    for line in text.splitlines():
        if line.startswith("|"):
            rows.append(line)
        elif rows:
            break
    assert rows, "no markdown table"
    return rows


def _row(table: list[str], key: str) -> str:
    """The table row of the config key `key` (its first cell)."""
    (row,) = [r for r in table if r.startswith(f"| `{key}` |")]
    return row


def test_the_agent_flows_document_build_candidates():
    """`### Build candidates` shows one first attempt with three candidates and says how the choice is
    made, what carries on when none pass, that later attempts and reworks build one change, and the cost."""
    agent_flows = _section(_doc("architecture.md"), "## Agent flows")
    assert "\n### Build candidates\n" in agent_flows, \
        "the Agent flows section has no `### Build candidates` subsection"
    body = _section(agent_flows, "### Build candidates")
    diagram = next((d for _, d in re.findall(r"```(\w*)\n(.*?)```", body, re.S) if "build#1.1" in d), None)
    assert diagram is not None, "no diagram of one first attempt with three candidates"
    for tag in ("build#1.1", "build#1.2", "build#1.3", "gates#1.1", "gates#1.2", "gates#1.3"):
        assert tag in diagram, f"the diagram shows no {tag}: three candidates, each judged by the gates"
    assert any(word in diagram for word in ("choose", "choice")), "the diagram shows no choice"
    assert "review" in diagram and "verify" in diagram, "the diagram doesn't show the flow's later steps"
    assert "selector" in body, "the section doesn't say the selector picks among the candidates that pass"
    assert "smallest" in body, "the section doesn't say the fallback: the smallest passing diff"
    assert "fewest failing gates" in body and "carries on" in body, \
        "the section doesn't say what carries on when no candidate passes"
    assert "rework" in body and re.search(r"(later attempts?|attempt 2)", body, re.I) \
           and re.search(r"one (change|build)", body), \
        "the section doesn't say that later attempts and reworks build one change"
    assert "--max-cost" in body and re.search(r"three (first )?builds", body), \
        "the section doesn't say what candidates cost"


def test_the_roles_table_has_the_selector():
    """The Roles table lists every role the factory runs: the selector has its row."""
    rows = _table(_section(_doc("architecture.md"), "### Roles"))
    assert any(re.match(r"\| (selector|select) \|", row) for row in rows), \
        "the Roles table has no row for the selector"


def test_the_reference_documents_candidates_and_the_select_role():
    """The flows documentation covers the `candidates` build step key with its rules and an example flow
    that parses; the configuration table lists the `select` role under models and max_steps."""
    config = _section(_doc("reference.md"), "## Configure a project")
    assert "candidates" in config, "the flows documentation doesn't cover the `candidates` build step key"
    assert "2 to 5" in config, "the flows documentation doesn't give the candidates range, 2 to 5"
    assert re.search(r"(followed by the gates|directly (after|followed))", config), \
        "the flows documentation doesn't give the placement rule: the gates step directly after the build"
    rows = _table(config)
    assert "candidates" in _row(rows, "flows"), "the `flows` row doesn't list the `candidates` step key"
    assert "select" in _row(rows, "models"), "the `models` row doesn't list the `select` role"
    assert "select" in _row(rows, "max_steps"), "the `max_steps` row doesn't list the `select` role"
    examples = []
    for block in re.findall(r"```yaml\n(.*?)```", config, re.S):
        parsed = yaml.safe_load(block)
        for name, steps in (parsed.get("flows", {}) if isinstance(parsed, dict) else {}).items():
            if isinstance(steps, list):                     # a documented example must be a valid flow
                flow = flows.parse_flow(str(name), steps)
                if any(s.candidates > 1 for s in flow.steps):
                    examples.append(flow)
    assert examples, "no example flow in the flows documentation uses a build step with `candidates`"


def test_the_reference_troubleshooting_covers_candidates_and_the_selector():
    """Troubleshooting has a row for the candidates flow-shape error and one for a selector run recorded
    as `fallback`."""
    rows = _table(_section(_doc("reference.md"), "## Troubleshooting"))
    assert any(re.search(r"candidates'? needs one build step followed by the gates", row) for row in rows), \
        "no row for `candidates needs one build step followed by the gates`"
    assert any("selector" in row and "fallback" in row for row in rows), \
        "no row for a selector run recorded as `fallback`"


def test_next_marks_item_14_done():
    """NEXT.md's table marks the one-build-per-attempt item done, linking the Build candidates section."""
    rows = [line for line in (PACKAGE.parent / "NEXT.md").read_text().splitlines()
            if line.startswith("|") and "one build per attempt" in line]
    assert rows, "NEXT.md's table has no item 14 row (the one-build-per-attempt gap)"
    assert rows[0].startswith("| ✓ |"), "item 14 isn't marked done in its table"
    assert "architecture.md#build-candidates" in rows[0], \
        "the done item doesn't link docs/architecture.md#build-candidates"


def test_the_config_template_documents_candidates():
    """The shipped config template carries a commented example of a build step with candidates, with a
    one-line explanation."""
    template = (PACKAGE / "templates/config.yaml").read_text()
    mentions = [line for line in template.splitlines() if "candidates" in line]
    assert mentions, "the config template doesn't mention `candidates`"
    assert all(line.lstrip().startswith("#") for line in mentions), \
        "the `candidates` example must be commented out, not active, in the shipped template"
    assert any("candidates" in line and "build" in line for line in mentions), \
        "no commented example of a build step with candidates"
    assert any(re.match(r"# [A-Z].*candidate", line) for line in template.splitlines()), \
        "no one-line comment explaining the `candidates` example"


def test_the_factory_ops_skill_covers_candidates():
    """The factory-ops skill covers choosing a flow with candidates and reading a task's candidate runs."""
    skill = (PACKAGE / "templates/skills/factory-ops/SKILL.md").read_text()
    assert "candidates" in skill, "the factory-ops skill doesn't mention `candidates`"
    assert any("candidates" in line and ("--flow" in line or "flow:" in line or "flows:" in line)
               for line in skill.splitlines()), \
        "the skill doesn't cover choosing a flow with candidates"
    assert any("candidate" in line and "factory show" in line for line in skill.splitlines()), \
        "the skill doesn't cover reading a task's candidate runs"


# The plan pages are in the factory's own docs too (plan-pages-t04): the web page sections of the
# reference and the architecture, the factory-ops skill's `factory web` bullet, and NEXT.md's item 17.


def test_the_docs_describe_the_plan_pages():
    """The docs describe the plan pages: the reference's web page table has a row for each page, the
    architecture's web page section lists both pages and names the Markdown renderer, the factory-ops
    skill says `factory web` shows the plans at /plans, and NEXT.md marks item 17 done."""
    pages = _table(_section(_doc("reference.md"), "### The web page"))
    assert any(re.match(r"\| `?/plans`? \|", row) for row in pages), \
        "the page table in docs/reference.md's web page section has no `/plans` row"
    assert any(re.match(r"\| `?/plans/NAME`? \|", row) for row in pages), \
        "the page table in docs/reference.md's web page section has no `/plans/NAME` row"

    web = _section(_doc("architecture.md"), "## The web page")
    assert re.search(r"/plans(?!/NAME)", web), \
        "the web page section in docs/architecture.md lists no `/plans` page"
    assert "/plans/NAME" in web, \
        "the web page section in docs/architecture.md lists no `/plans/NAME` page"
    assert "markdown.py" in web, \
        "the web page section in docs/architecture.md doesn't say plans are rendered by factory/web/markdown.py"

    skill = (PACKAGE / "templates/skills/factory-ops/SKILL.md").read_text()
    assert any("factory web" in line and "/plans" in line for line in skill.splitlines()), \
        "the factory-ops skill doesn't say `factory web` shows the plans at /plans"

    rows = [line for line in (PACKAGE.parent / "NEXT.md").read_text().splitlines()
            if line.startswith("|") and "Plans can't be read on the web page" in line]
    assert rows, "NEXT.md's table has no item 17 row (plans can't be read on the web page)"
    assert rows[0].startswith("| ✓ |"), "item 17 isn't marked done in NEXT.md's table"
    assert "architecture.md#the-web-page" in rows[0], \
        "the done item doesn't link docs/architecture.md#the-web-page"


# Landing a stack on a trunk, and promoting it to a release branch (land-t09): the branches, readiness,
# human-only PRs, the green trunk and its one landing per trunk CI run, the lander, holds, watching, one
# land per board, the promotion PR, the end-to-end test on `dev` and the live smoke — in the architecture
# and the reference, in the README a repository follows to turn it on, in NEXT.md's done item, in the
# agents section, and in the factory-ops skill.


@pytest.mark.parametrize("branch", ["dev", "main"])
def test_readme_required_checks_match_workflow_job_names(branch):
    repo = PACKAGE.parent
    workflows = repo / ".github/workflows"
    ci = yaml.safe_load((workflows / "ci.yml").read_text())
    expected = {job.get("name", key) for key, job in ci["jobs"].items()}
    if branch == "main":
        smoke = yaml.safe_load((workflows / "live-smoke.yml").read_text())
        expected.add(smoke["jobs"]["live-smoke"]["name"])
        expected.add("release review")   # the commit status `factory promote` posts (release-review-t05)

    readme = (repo / "README.md").read_text()
    payload = re.search(rf"/branches/{branch}/protection[^\n]*\n(.*?)\nJSON$", readme, re.M | re.S)
    assert payload, f"missing {branch} branch-protection example"
    assert set(json.loads(payload[1])["required_status_checks"]["contexts"]) == expected


def test_the_docs_describe_landing_and_promotion():
    """Landing and promotion are documented where a user looks for them: the architecture's Policy and its
    `Landing on the trunk` section (with what gives confidence in the trunk), the reference's settings,
    commands, flags and errors, the README's `Land on a dev branch` walk-through, NEXT.md's item 23, the
    agents section, and the factory-ops skill — the last two shipped as templates and copied into this
    repository, where they stay identical to what ships."""
    repo = PACKAGE.parent

    # --------------------------------------------------------------- docs/architecture.md
    arch = _doc("architecture.md")
    policy = _section(arch, "## Policy")
    assert re.search(r"release branch", policy, re.I), \
        "the Policy doesn't name the release branch a human merges into"
    assert re.search(r"human approval", policy), \
        "the Policy doesn't say merging into the release branch is the human approval"
    assert "land:" in policy and "trunk" in policy, \
        "the Policy doesn't say what a configured `land:` turns on: a trunk to merge into"
    assert "MERGE" in policy, "the Policy doesn't say the trunk merge follows the lander's MERGE"
    assert re.search(r"pinned|reviewed head", policy), \
        "the Policy doesn't pin the trunk merge to the reviewed head"
    assert "never merge" in policy and "push" in policy and re.search(r"\bgh\b", policy), \
        "the Policy doesn't say agents still never merge, push or call gh"

    landing = _section(arch, "## Landing on the trunk")
    assert "trunk" in landing and re.search(r"release branch", landing, re.I), \
        "the section doesn't describe the trunk and the release branch"
    assert re.search(r"ready", landing), "the section doesn't describe which PRs are ready to land"
    assert re.search(r"waits", landing), "the section doesn't give the reasons a ready PR waits"
    assert re.search(r"human", landing), "the section doesn't say which PRs wait for a human"
    assert "risk: high" in landing, "the section doesn't keep `risk: high` contracts for a human"
    assert ".factory" in landing or ".github" in landing or "guidance" in landing, \
        "the section doesn't keep changes to `.factory/`, `.github/` or a guidance file for a human"
    assert re.search(r"green", landing), "the section doesn't state the green-trunk rule"
    assert re.search(r"one (PR|pull request|landing|land)\b", landing) and "CI" in landing, \
        "the section doesn't say one PR lands per trunk CI run"
    assert "gates" in landing and "head" in landing, \
        "the section doesn't gate a head the gates haven't passed before landing it"
    assert "lander" in landing and "MERGE" in landing and "HOLD" in landing, \
        "the section doesn't describe the lander's review and its verdicts"
    assert "merge" in landing and re.search(r"squash|land\.method", landing), \
        "the section doesn't describe the merge into the trunk and its method"
    assert re.search(r"restack|rebas", landing), \
        "the section doesn't restack the PRs stacked on a merged PR onto the trunk"
    assert re.search(r"hold", landing, re.I) and "max_holds" in landing, \
        "the section doesn't describe holds and their `max_holds` cap"
    assert "--watch" in landing, "the section doesn't cover `factory land --watch`"
    assert "board" in landing, "the section doesn't say one `factory land` runs per board"
    assert re.search(r"promot", landing, re.I), "the section doesn't cover the promotion PR"
    # What gives confidence in the trunk: the end-to-end test, and the live smoke before a promotion.
    assert re.search(r"end-to-end", landing, re.I), \
        "the section doesn't name the end-to-end test that runs on `dev`"
    assert re.search(r"every push to", landing) and re.search(r"pull request|\bPRs?\b", landing), \
        "the section doesn't say the end-to-end test runs on every push to `dev` and on every PR"
    assert re.search(r"live[- ]smoke", landing, re.I), "the section doesn't cover the live smoke"
    assert re.search(r"by hand|manual", landing, re.I) and re.search(r"promotion", landing, re.I), \
        "the section doesn't say the live smoke is run by hand before a promotion is merged"

    roles = _table(_section(arch, "### Roles"))
    assert any(re.match(r"\| lander \|", row) for row in roles), "the Roles table has no lander row"

    limits = _section(arch, "## Known limitations and next steps")
    restacked = [line for line in limits.splitlines() if "Restacked PRs aren't re-gated" in line]
    assert restacked, "the `Restacked PRs aren't re-gated` limitation is gone"
    assert "factory land" in restacked[0] and "gate" in restacked[0], \
        "the `Restacked PRs aren't re-gated` limitation doesn't say factory land gates a head before landing it"

    # ------------------------------------------------------------------ docs/reference.md
    ref = _doc("reference.md")
    keys = _table(_section(ref, "## Configure a project"))
    assert any(row.startswith("| `trunk` |") for row in keys), "the config table has no `trunk` row"
    land_keys = "\n".join(row for row in keys if row.startswith("| `land"))
    assert land_keys, "the config table has no `land` rows"
    for setting in ("release", "method", "max_holds", "require_checks"):
        assert setting in land_keys, f"the `land` rows don't describe `land.{setting}`"
    assert "land" in _row(keys, "models"), "the `models` row doesn't list the `land` role"
    assert "land" in _row(keys, "max_steps"), "the `max_steps` row doesn't list the `land` role"

    commands = _table(_section(ref, "## Commands"))
    land_cmd = next((row for row in commands if row.startswith("| `factory land")), None)
    assert land_cmd, "the Commands table has no `factory land` row"
    for flag in ("--plan", "--watch", "--poll", "--dry-run", "--model", "--no-sandbox"):
        assert flag in land_cmd, f"`factory land` is documented without its {flag} flag"
    assert "120" in land_cmd, "the `--poll` default of 120 seconds isn't documented"
    promote_cmd = next((row for row in commands if row.startswith("| `factory promote")), None)
    assert promote_cmd, "the Commands table has no `factory promote` row"
    assert "--dry-run" in promote_cmd, "`factory promote` is documented without its `--dry-run` flag"

    bench_run = next((row for row in _table(_section(ref, "### Commands"))
                      if row.startswith("| `factory bench run")), None)
    assert bench_run, "the bench Commands table has no `factory bench run` row"
    assert "--require-solved" in bench_run, \
        "`factory bench run` is documented without the live smoke's `--require-solved` flag"

    trouble = _table(_section(ref, "## Troubleshooting"))
    assert any("land: is not configured" in row for row in trouble), \
        "no troubleshooting row for `land: is not configured`"
    assert any("must differ from trunk" in row for row in trouble), \
        "no troubleshooting row for `land.release must differ from trunk`"
    assert any("already running on this board" in row for row in trouble), \
        "no troubleshooting row for `factory land is already running on this board`"
    assert any(re.search(r"held \S+ times by the lander", row) for row in trouble), \
        "no troubleshooting row for a PR `held N times by the lander`"
    assert any(re.search(r"is red at \S+", row) for row in trouble), \
        "no troubleshooting row for `TRUNK is red at SHA`"
    assert any(re.search(r"has no checks at \S+ yet", row) for row in trouble), \
        "no troubleshooting row for `TRUNK has no checks at SHA yet`"
    assert any("commits" in row and "lacks" in row for row in trouble), \
        "no troubleshooting row for the release branch having commits the trunk lacks"

    # ------------------------------------------------------------------------- README.md
    readme = _section((repo / "README.md").read_text(), "## Land on a dev branch")
    assert "git push origin main:dev" in readme, \
        "the README doesn't show how the `dev` branch is created"
    assert "trunk:" in readme and "land:" in readme, \
        "the README doesn't show the `trunk:` and `land:` settings"
    assert re.search(r"checkout", readme), \
        "the README doesn't say to keep the checkout on the trunk"
    assert re.search(r"push(es)? to .{0,40}(dev|trunk)", readme), \
        "the README doesn't say CI runs on pushes to the trunk"
    assert len(re.findall(r"gh api", readme)) >= 2, \
        "the README doesn't give a gh api branch-protection command for each of main and dev"
    assert re.search(r"pull request", readme, re.I), \
        "the README doesn't say main's protection requires a pull request"
    assert re.search(r"live[- ]smoke", readme, re.I), \
        "the README doesn't say main's protection requires the live smoke check"
    assert re.search(r"approv", readme, re.I), \
        "the README doesn't say dev's protection requires the CI checks and no approving review"
    assert re.search(r"factory land[^\n]{0,40}--watch", readme), \
        "the README doesn't cover running `factory land --watch`"
    assert re.search(r"\bred\b", readme), \
        "the README doesn't say what a red `dev` does to landing"
    assert re.search(r"re-?run", readme, re.I), \
        "the README doesn't say how to re-run a failed check"
    assert "GH_TOKEN" in readme and re.search(r"identit", readme), \
        "the README doesn't cover running factory land with GH_TOKEN as a separate GitHub identity"
    assert "gh workflow run live-smoke.yml --ref dev" in readme, \
        "the README doesn't show how the live smoke is started on dev's head"
    assert re.search(r"merge commit", readme, re.I), \
        "the README doesn't say to merge the promotion PR with a merge commit"
    assert "OPENROUTER_API_KEY" in readme and re.search(r"secret", readme, re.I), \
        "the README doesn't name the OPENROUTER_API_KEY repository secret the live smoke needs"
    assert ".github/workflows/live-smoke.yml" in readme, \
        "the README doesn't point at this repository's live-smoke workflow as an example"

    # -------------------------------------------------------------------------- NEXT.md
    nxt = (repo / "NEXT.md").read_text()
    rows = [line for line in nxt.splitlines()
            if line.startswith("|") and "one merge and one refresh" in line]
    assert rows, "NEXT.md's table has no item 23 row (a stack moves one merge and one refresh at a time)"
    assert rows[0].startswith("| ✓ |"), "NEXT.md's item 23 isn't marked done"
    assert "architecture.md#landing-on-the-trunk" in rows[0], \
        "the done item doesn't link docs/architecture.md#landing-on-the-trunk"
    item = _section(nxt, "## 23. Land factory PRs on a dev branch")
    assert re.search(r"landed|done|shipped", item, re.I), \
        "NEXT.md's item 23 section doesn't say landing is done"
    assert "architecture.md#landing-on-the-trunk" in item, \
        "NEXT.md's item 23 section doesn't link docs/architecture.md#landing-on-the-trunk"

    # ------------------------------------------- the agents section, shipped and installed here
    section = (PACKAGE / "templates/agents-section.md").read_text()
    own = (repo / "AGENTS.md").read_text()
    assert own[own.index(BEGIN) + len(BEGIN):own.index(END)].strip() == section.strip(), \
        "this repository's AGENTS.md factory section is not the shipped agents-section template"
    assert "land:" in section and "factory land" in section, \
        "the agents section doesn't say what a configured `land:` turns on"
    assert re.search(r"green", section), \
        "the agents section doesn't say `factory land` merges into the trunk only while it is green"
    assert re.search(r"ready", section), \
        "the agents section doesn't say `factory land` merges the ready PRs"
    assert re.search(r"promotion PR", section, re.I) and "human" in section, \
        "the agents section doesn't say merging the promotion PR is the human approval"

    # ------------------------------------- the factory-ops skill, shipped and installed here
    skill = (PACKAGE / "templates/skills/factory-ops/SKILL.md").read_text()
    assert (repo / ".claude/skills/factory-ops/SKILL.md").read_text() == skill, \
        ".claude/skills/factory-ops/SKILL.md is not the shipped factory-ops template"
    requests = _table(_section(skill, "## Requests and answers"))
    assert any("factory land" in row and "--watch" in row and "--dry-run" in row for row in requests), \
        "no request row for landing the ready PRs with `factory land`, `--watch` and `--dry-run`"
    assert any(re.search(r"land", row, re.I) and re.search(r"why|isn'?t|not|never|won'?t", row, re.I)
               for row in requests), "no request row for why a PR isn't landing"
    assert any(re.search(r"red", row, re.I) and re.search(r"trunk", row, re.I) for row in requests), \
        "no request answer covers a red trunk stopping the landings"
    assert any(re.search(r"held", row, re.I) and re.search(r"lander", row, re.I) for row in requests), \
        "no request row for a PR held by the lander"
    assert any(re.search(r"promot", row, re.I) and "factory promote" in row for row in requests), \
        "no request row for promoting the trunk with `factory promote`"
    assert any(re.search(r"live[- ]smoke", row, re.I) and "gh workflow run" in row for row in requests), \
        "no request row for running the live smoke"

    # ------------------------------------------------------------------ the session log
    assert sorted((repo / "docs/sessions").glob("*-land-t09.md")), \
        "docs/sessions/ has no entry for this task (docs/sessions/<today>-land-t09.md)"


# Land fixes (land-fix-t04): the quick `fix` flow with its fixer and fix reviewer, the behind-the-trunk
# replay, and the fixes land starts in the background with their caps — in the architecture's `Landing
# on the trunk` and its Agent flows coverage of `fix`, in the reference's land keys, flows, prompts,
# dry-run lines and errors, in the README's `Run the lander`, in both copies of the factory-ops skill,
# and in NEXT.md's item 27.


def test_the_docs_describe_land_fixes():
    """The docs describe land fixes. The architecture's `Landing on the trunk` gains a `### Fixes`
    subsection: what land fixes itself (a conflict, behind the trunk, failing CI, a lander HOLD), what
    waits for a human (a human review request, someone else's push, either cap), the behind replay with
    no agent and the MERGE it carries over, the `fix` flow's steps and prompts, the background children
    and the three caps; its Agent flows section covers the factory's `fix` flow. The reference
    documents the three new land keys with their defaults, the `fix` flow, `factory prompt fixer` and
    `factory prompt fix-review`, the new --dry-run lines, and the three new errors. The README's `Run
    the lander` says land fixes conflicts, failing CI and holds itself within those caps, spending from
    the same OPENROUTER_API_KEY. The factory-ops skill, shipped and installed here, has a request row
    for a PR land keeps fixing or has stopped fixing. NEXT.md marks item 27 done."""
    repo = PACKAGE.parent

    # --------------------------------------------------------------- docs/architecture.md
    arch = _doc("architecture.md")
    landing = _section(arch, "## Landing on the trunk")
    assert "\n### Fixes\n" in landing, \
        "`Landing on the trunk` has no `### Fixes` subsection"
    fixes = _section(landing, "### Fixes")

    # What land fixes itself: a conflict with the trunk, behind the trunk, failing CI, a lander HOLD.
    assert re.search(r"conflict", fixes, re.I), "the Fixes section doesn't cover conflicts"
    assert re.search(r"behind", fixes, re.I), \
        "the Fixes section doesn't cover a PR behind the trunk"
    assert re.search(r"failing (CI|check)", fixes, re.I), "the Fixes section doesn't cover failing CI"
    assert "HOLD" in fixes, "the Fixes section doesn't cover lander HOLDs"

    # What still waits for a human: a review a person requested, someone else's push, either cap.
    assert re.search(r"human['’]?s? (review|request)|review request|request for changes", fixes, re.I), \
        "the Fixes section doesn't keep a human review request for a human"
    assert re.search(r"someone else|pushed to", fixes, re.I), \
        "the Fixes section doesn't keep a PR someone else pushed to for a human"
    assert re.search(r"cap", fixes, re.I) and "max_holds" in fixes, \
        "the Fixes section doesn't say a task at either cap (land.max_fixes or land.max_holds) waits for a human"

    # The behind replay, with no agent, and the MERGE it carries over.
    assert re.search(r"replay", fixes, re.I), "the Fixes section doesn't cover the behind replay"
    assert re.search(r"no agent|without an agent", fixes, re.I), \
        "the Fixes section doesn't say the replay needs no agent"
    assert "MERGE" in fixes, \
        "the Fixes section doesn't say an unchanged replay carries the lander's MERGE over"

    # The fix flow's steps, and their prompts.
    assert "fixer" in fixes and "fix-review" in fixes and re.search(r"gates", fixes, re.I), \
        "the Fixes section doesn't give the fix flow's steps: fixer, gates, fix-review"
    assert re.search(r"prompt", fixes, re.I), \
        "the Fixes section doesn't cover the fix steps' prompts"

    # The fixes land starts in the background, and their caps.
    assert re.search(r"background", fixes, re.I) and re.search(r"child", fixes, re.I), \
        "the Fixes section doesn't cover the fixes land starts in the background"
    assert "--flow fix" in fixes, \
        "the Fixes section doesn't name the child `factory run TASK --flow fix`"
    for key in ("land.max_fixes", "land.fix_max_cost", "land.fix_parallel"):
        assert key in fixes, f"the Fixes section doesn't cover `{key}`"

    # The Agent flows section still covers the factory's own `fix` flow.
    sentences = re.split(r"(?<=[.!?])\s+", _section(arch, "## Agent flows"))
    assert any("`fix`" in s for s in sentences), \
        "the Agent flows section doesn't cover the `fix` flow"

    # ------------------------------------------------------------------ docs/reference.md
    ref = _doc("reference.md")
    keys = _table(_section(ref, "## Configure a project"))
    for key, default in (("land.max_fixes", "2"), ("land.fix_max_cost", "3"), ("land.fix_parallel", "2")):
        assert default in _row(keys, key).split("|")[2], \
            f"the config table has no `{key}` row with its default {default}"
    # Flows are configured, with the fallback (flows-config-t01): the rows no longer list built-in
    # flows; the `fix` flow keeps its own coverage below.
    assert "fallback" in _row(keys, "flows"), \
        "the `flows` row doesn't say a repository without `flows:` runs the fallback"
    assert "flows" in _row(keys, "flow"), \
        "the `flow` row doesn't tie `flow` to `flows` (required once `flows:` is set)"
    assert "factory prompt fixer" in ref, "the reference doesn't cover `factory prompt fixer`"
    assert "factory prompt fix-review" in ref, "the reference doesn't cover `factory prompt fix-review`"

    # The new --dry-run lines: a behind PR land replays, a blocked PR land would fix, and a task at the cap.
    assert "land replays it" in ref, \
        "the reference doesn't describe the behind --dry-run line (`behind TRUNK (land replays it)`)"
    assert "would fix" in ref, \
        "the reference doesn't describe the `would fix` --dry-run line"
    assert "waits for a human" in ref, \
        "the reference doesn't describe the `waits for a human: fixed N times by factory land` --dry-run line"

    trouble = _table(_section(ref, "## Troubleshooting"))
    assert any(re.search(r"fixed \S+ times by factory land", row) for row in trouble), \
        "no troubleshooting row for `fixed N times by factory land`"
    assert any(re.search(r"behind \S+ and its commits conflict with it", row) for row in trouble), \
        "no troubleshooting row for `behind TRUNK and its commits conflict with it`"
    assert any("the fix flow reworks an open PR" in row for row in trouble), \
        "no troubleshooting row for `the fix flow reworks an open PR`"

    # ------------------------------------------------------------------------- README.md
    readme = _section((repo / "README.md").read_text(), "### Run the lander")
    assert re.search(r"land fix", readme, re.I), \
        "`Run the lander` doesn't say land itself fixes what blocks a PR"
    assert re.search(r"conflict", readme, re.I), \
        "`Run the lander` doesn't say land fixes conflicts"
    assert re.search(r"failing (CI|check)", readme, re.I), \
        "`Run the lander` doesn't say land fixes failing CI"
    assert re.search(r"hold", readme, re.I), \
        "`Run the lander` doesn't say land fixes holds"
    assert re.search(r"cap", readme, re.I), \
        "`Run the lander` doesn't bound land's fixes by the caps"
    assert "OPENROUTER_API_KEY" in readme, \
        "`Run the lander` doesn't say the fixes spend from the same OPENROUTER_API_KEY"

    # ------------------------------------- the factory-ops skill, shipped and installed here
    skill = (PACKAGE / "templates/skills/factory-ops/SKILL.md").read_text()
    assert (repo / ".claude/skills/factory-ops/SKILL.md").read_text() == skill, \
        ".claude/skills/factory-ops/SKILL.md is not the shipped factory-ops template"
    requests = _table(_section(skill, "## Requests and answers"))
    fixing = [row for row in requests if "factory show TASK --step fixer" in row]
    assert fixing, "no request row reads a fix with `factory show TASK --step fixer`"
    row = fixing[0]
    ask = row.split("|")[1]
    assert re.search(r"land", ask, re.I) and re.search(r"fix", ask, re.I), \
        "no request row for a PR land keeps fixing or has stopped fixing"
    assert re.search(r"cap|land\.(max_fixes|fix_max_cost|fix_parallel)", row, re.I), \
        "the fixing request row doesn't give the caps"

    # -------------------------------------------------------------------------- NEXT.md
    nxt = (repo / "NEXT.md").read_text()
    rows = [line for line in nxt.splitlines()
            if line.startswith("|") and ("blocked" in line or re.match(r"\| (?:✓ \| )?27[. |]", line))]
    assert rows, "NEXT.md's table has no item 27 row (land fixes what blocks a merge)"
    assert rows[0].startswith("| ✓ |"), "item 27 isn't marked done in NEXT.md's table"
    assert re.search(r"architecture\.md#(landing-on-the-trunk|fixes)", rows[0]), \
        "the done item doesn't link docs/architecture.md#landing-on-the-trunk"


# The worker, plan_flows and claims (devbox-t06), which devbox-t01…t11 shipped, are documented where a
# user looks for them: the reference's commands, flags, config key and troubleshooting rows, the
# architecture's worker and Claims sections and its Policy, the README's devbox walk-through, NEXT.md's
# items 18 and 6, and the factory-ops skill, shipped as a template and copied into this repository,
# where it stays identical to what ships.


def test_the_docs_describe_the_worker():
    """The worker is documented: the reference's `factory start` row carries every flag and its default,
    plus `factory stop worker` and the `plan_flows` config key, and its troubleshooting table has a row
    for a worker already running, the budget and every `not updating TRUNK` reason; the architecture has
    a `## The worker` section (the poll, which tasks start, each plan's flow, the daily budget and its
    bound, the daily retries, the checkout update with its draining and restart, worker.json and the
    signals) and a Policy bullet on what the worker does unattended; the README walks a devbox; NEXT.md
    marks item 18 done and keeps item 6's several-boxes sketch; the factory-ops skill answers running,
    stopping and flow-choice requests; and the session log carries this task's entry."""
    repo = PACKAGE.parent

    # ------------------------------------------------------------------ docs/reference.md
    ref = _doc("reference.md")
    commands = _table(_section(ref, "## Commands"))
    start = next((row for row in commands if row.startswith("| `factory start")), None)
    assert start is not None, "the Commands table has no `factory start` row"
    for flag in ("--budget", "--plan", "--parallel", "--poll", "--until-idle", "--base", "--flow",
                 "--model", "--max-cost", "--max-attempts", "--network-for", "--skip-gates",
                 "--no-sandbox"):
        assert flag in start, f"`factory start` is documented without its {flag} flag"
    assert "required" in start, "the row doesn't say `--budget USD` is required"
    assert "every plan" in start, "the `--plan` default (every plan) isn't documented"
    assert re.search(r"\b3\b", start), "the `--parallel` default of 3 isn't documented"
    assert "120" in start, "the `--poll` default of 120 seconds isn't documented"
    assert any("worker" in row for row in commands if row.startswith("| `factory stop")), \
        "`factory stop worker` isn't documented"

    keys = _table(_section(ref, "## Configure a project"))
    plan_flows = next((row for row in keys if row.startswith("| `plan_flows` |")), None)
    assert plan_flows is not None, "the config table has no `plan_flows` row"
    assert "flow" in plan_flows, "the `plan_flows` row doesn't give each plan its flow"

    trouble = _table(_section(ref, "## Troubleshooting"))
    assert any("a worker is already running on this board" in row for row in trouble), \
        "no troubleshooting row for `a worker is already running on this board`"
    assert any("budget reached" in row for row in trouble), \
        "no troubleshooting row for `budget reached`"
    for reason in ("the checkout has changes to tracked files", "commit(s) origin doesn't",
                   "the checkout is on", "can't reach origin"):
        assert any("not updating" in row and reason in row for row in trouble), \
            f"no troubleshooting row for `not updating TRUNK: {reason}`"

    # -------------------------------------------------------------- docs/architecture.md
    arch = _doc("architecture.md")
    worker = _section(arch, "## The worker")
    assert "--poll" in worker and "refresh" in worker and re.search(r"load|sync", worker, re.I), \
        "the worker section doesn't describe the poll: load the contracts, refresh GitHub"
    for status in ("queued", "conflict", "ci_failed", "changes_requested"):
        assert status in worker, f"the worker section doesn't start a `{status}` task"
    assert re.search(r"dependenc", worker, re.I), \
        "the worker section doesn't say a task starts only once its dependencies hold"
    assert "plan_flows" in worker, \
        "the worker section doesn't say each task runs on its plan's flow, from `plan_flows`"
    assert "--budget" in worker and "00:00 UTC" in worker, \
        "the worker section doesn't describe the daily budget and its 00:00 UTC reset"
    assert any(re.search(r"retr", line, re.I) and re.search(r"day", line, re.I)
               for line in worker.splitlines()), \
        "the worker section doesn't cover the daily retries of failed tasks"
    assert "fast-forward" in worker and "drain" in worker and "restart" in worker, \
        "the worker section doesn't describe updating the checkout: fast-forward, draining, restart"
    assert "worker.json" in worker, "the worker section doesn't cover worker.json"
    assert "SIGTERM" in worker and "Ctrl-C" in worker, \
        "the worker section doesn't cover the SIGTERM and Ctrl-C signals"
    assert any("--parallel" in line and re.search(r"budget", line, re.I)
               and ("started" in line or "left" in line) for line in worker.splitlines()), \
        "the worker section doesn't state the budget's bound: up to `--parallel` runs may each spend " \
        "up to the budget that was left when they started"

    policy = _section(arch, "## Policy")
    bullets = [line for line in policy.splitlines() if re.search(r"worker", line, re.I)]
    assert bullets, "the Policy doesn't cover the worker"
    assert any("fast-forward" in b and "trunk" in b and re.search(r"budget", b, re.I)
               and "unattended" in b and "commit" in b for b in bullets), \
        "the Policy doesn't say the worker fast-forwards the main checkout's trunk and spends within " \
        "the budget unattended, while agents still never commit to the checkout"

    # ---------------------------------------------------------------------- README.md
    devbox = _section((repo / "README.md").read_text(), "## Run it on a devbox")
    for need in ("Linux", "bwrap", "uv", "git"):
        assert need in devbox, f"the devbox section doesn't list {need} among what the box needs"
    assert any(re.search(r"\bgh\b", line) and re.search(r"auth", line)
               for line in devbox.splitlines()), \
        "the devbox section doesn't say gh must be authenticated"
    assert re.search(r"OPENROUTER_API_KEY|provider key", devbox), \
        "the devbox section doesn't put the provider key in the worker's environment"
    assert re.search(r"clone", devbox, re.I) and "--editable" in devbox, \
        "the devbox section doesn't clone and install the factory editable"
    assert "factory sync" in devbox, "the devbox section doesn't run `factory sync`"
    assert "factory start --budget" in devbox, \
        "the devbox section doesn't start the worker with `factory start --budget USD`"
    assert re.search(r"tmux|screen|multiplexer", devbox, re.I), \
        "the devbox section doesn't run the worker in a terminal multiplexer"
    assert "factory web --no-open" in devbox and "ssh -L 8765:127.0.0.1:8765" in devbox, \
        "the devbox section doesn't watch the board from another machine"
    for how in ("tmux", "screen", "service"):
        assert how in devbox, f"the devbox section doesn't offer {how} for keeping the worker alive"
    assert any(re.search(r"several", line, re.I) and "backlog" in line
               for line in devbox.splitlines()), \
        "the devbox section doesn't say several boxes can work one backlog"
    assert "own board" in devbox, "the devbox section doesn't give each box its own board"
    assert any(re.search(r"claim", line, re.I) and "draft PR" in line
               for line in devbox.splitlines()), \
        "the devbox section doesn't say every run claims its task with a draft PR"
    assert any("--budget" in line and "only" in line and re.search(r"box", line, re.I)
               for line in devbox.splitlines()), \
        "the devbox section doesn't say each box's `--budget` counts only that box's spend"

    # ------------------------------------------------------------------------- NEXT.md
    nxt = (repo / "NEXT.md").read_text()
    rows = [line for line in nxt.splitlines()
            if line.startswith("|") and "The backlog moves only while someone is at the terminal" in line]
    assert rows, \
        "NEXT.md's table has no item 18 row (the backlog moves only while someone is at the terminal)"
    assert rows[0].startswith("| ✓ |"), "NEXT.md's item 18 isn't marked done"
    assert "architecture.md#the-worker" in rows[0], \
        "the done item doesn't link docs/architecture.md#the-worker"
    item = _section(nxt, "## 18. Run the backlog unattended")
    assert re.search(r"done|landed|shipped", item, re.I), \
        "NEXT.md's item 18 section doesn't say the worker is done"
    assert "architecture.md#the-worker" in item, \
        "NEXT.md's item 18 section doesn't link docs/architecture.md#the-worker"
    item6 = _section(nxt, "## 6. Runs need this machine")
    assert any(re.search(r"several (boxes|boards)", line, re.I) and "backlog" in line
               for line in item6.splitlines()), \
        "item 6 doesn't say several boxes can share one backlog"
    assert any(re.search(r"claim", line, re.I) and "backlog" in line
               for line in item6.splitlines()), \
        "item 6 doesn't say the backlog is shared through claims"
    assert any("shared board" in line and "live view" in line for line in item6.splitlines()), \
        "item 6 doesn't say a shared board stays open for one live view of every box"

    # ------------------------------------- the factory-ops skill, shipped and installed here
    skill = (PACKAGE / "templates/skills/factory-ops/SKILL.md").read_text()
    assert (repo / ".claude/skills/factory-ops/SKILL.md").read_text() == skill, \
        ".claude/skills/factory-ops/SKILL.md is not the shipped factory-ops template"
    requests = _table(_section(skill, "## Requests and answers"))
    assert any("factory start" in row and "--budget" in row for row in requests), \
        "no request row for running the backlog unattended with `factory start --budget USD`"
    assert any("factory stop worker" in row for row in requests), \
        "no request row for stopping the worker"
    assert any("plan_flows" in row for row in requests), \
        "no request row for choosing a plan's flow with plan_flows"

    # ------------------------------------------------------------------ the session log
    assert sorted((repo / "docs/sessions").glob("*-devbox-t06.md")), \
        "docs/sessions/ has no entry for this task (docs/sessions/<today>-devbox-t06.md)"


def test_the_docs_describe_claims():
    """Claims are documented: the architecture has a `### Claims` section under `## The worker` — the
    claim commit and its leased push, the draft PR and its claim block, which runs claim, the heartbeat
    and the 30-minute take-over, how a failed or stopped run ends its claim, what other boards'
    refreshes do with claims and the candidate marker, and exit status 75 — and its known limitations
    no longer say two boards can run the same task at once; the reference says `factory run TASK` exits
    75 when another board holds the task's claim, with a troubleshooting row for each claim message;
    and the factory-ops skill answers for a task claimed by another board."""
    repo = PACKAGE.parent

    # -------------------------------------------------------------- docs/architecture.md
    arch = _doc("architecture.md")
    worker = _section(arch, "## The worker")
    assert re.search(r"^### Claims\s*$", worker, re.M), \
        "the `## The worker` section has no `### Claims` subsection"
    claims = _section("\n" + worker, "### Claims")
    assert re.search(r"claim[- ]commit", claims), "the Claims section doesn't describe the claim commit"
    assert re.search(r"leas", claims), "the Claims section doesn't describe the claim's leased push"
    assert re.search(r"draft", claims, re.I), "the Claims section doesn't describe the draft PR"
    assert any("claim" in line.lower() and "block" in line.lower() for line in claims.splitlines()), \
        "the Claims section doesn't describe the draft PR's claim block"
    assert any(re.search(r"claim", line, re.I) and "fresh" in line
               for line in claims.splitlines()), \
        "the Claims section doesn't say a fresh build claims"
    assert any(re.search(r"claim", line, re.I) and "rework" in line
               for line in claims.splitlines()), \
        "the Claims section doesn't say a rework claims too"
    assert "--no-pr" in claims and "bench" in claims, \
        "the Claims section doesn't say `--no-pr` and bench runs never claim"
    assert "heartbeat" in claims.lower(), "the Claims section doesn't cover the heartbeat"
    assert re.search(r"30\D{0,3}min", claims, re.I), \
        "the Claims section doesn't cover the 30-minute take-over of a silent claim"
    assert any(re.search(r"claim", line, re.I) and re.search(r"fail|stop", line, re.I)
               for line in claims.splitlines()), \
        "the Claims section doesn't say how a failed or stopped run ends its claim"
    assert any(re.search(r"clos", line, re.I) and re.search(r"draft", line, re.I)
               for line in claims.splitlines()), \
        "the Claims section doesn't say a failed fresh build closes its draft"
    assert re.search(r"old head|head back", claims), \
        "the Claims section doesn't say a failed rework puts the PR's old head back"
    assert any("refresh" in line and re.search(r"claim", line, re.I)
               for line in claims.splitlines()), \
        "the Claims section doesn't say what other boards' refreshes do with claims"
    assert any("candidate" in line and "marker" in line for line in claims.splitlines()), \
        "the Claims section doesn't say what other boards' refreshes do with the candidate marker"
    assert re.search(r"\b75\b", claims), "the Claims section doesn't cover exit status 75"

    limits = _section(arch, "## Known limitations and next steps")
    assert not re.search(r"two boards can run the same task", limits, re.I), \
        "the known limitations still say two boards can run the same task at once"
    assert any(re.search(r"draft", line, re.I) and re.search(r"unclaim", line, re.I)
               for line in limits.splitlines()), \
        "the known limitations don't say a repository without draft PRs runs unclaimed"
    assert any(re.search(r"claim", line, re.I) and re.search(r"dismiss", line, re.I)
               and re.search(r"approv", line, re.I) and re.search(r"stale", line, re.I)
               for line in limits.splitlines()), \
        "the known limitations don't say a rework's claim commit can dismiss approvals where branch " \
        "protection dismisses stale reviews"

    # ------------------------------------------------------------------ docs/reference.md
    ref = _doc("reference.md")
    assert any(re.search(r"(exit|return)\w*[^0-9\n]{0,20}75", line) and re.search(r"claim", line, re.I)
               for line in ref.splitlines()), \
        "docs/reference.md doesn't say `factory run TASK` exits 75 when another board holds the task's claim"
    trouble = _table(_section(ref, "## Troubleshooting"))
    assert any(re.search(r"claimed by .{1,30} since", row) for row in trouble), \
        "no troubleshooting row for `claimed by HOST since`"
    assert any("taken over by" in row and "nothing pushed" in row for row in trouble), \
        "no troubleshooting row for `the claim was taken over by HOST; nothing pushed`"
    assert any("refused a draft PR" in row for row in trouble), \
        "no troubleshooting row for `GitHub refused a draft PR`"

    # ------------------------------------- the factory-ops skill, shipped and installed here
    skill = (PACKAGE / "templates/skills/factory-ops/SKILL.md").read_text()
    assert (repo / ".claude/skills/factory-ops/SKILL.md").read_text() == skill, \
        ".claude/skills/factory-ops/SKILL.md is not the shipped factory-ops template"
    requests = _table(_section(skill, "## Requests and answers"))
    claimed = [row for row in requests
               if re.search(r"claim|another board|other board", row.split("|", 2)[1], re.I)]
    assert claimed, "no request row for a task claimed by another board"
    assert any(re.search(r"30\D{0,12}min", row) for row in claimed), \
        "the claimed-task row doesn't say a run takes over a claim silent for 30 minutes"
    assert any(re.search(r"host|since", row, re.I) for row in claimed), \
        "the claimed-task row doesn't say what the claim says"


# The bench a goal loop drives (evals-t08): the protocol in docs/goal-loop.md, the new bench it
# describes in the architecture and the reference, NEXT.md's item 19, and the factory-ops skill.


def _evaluating_flows() -> str:
    """The architecture's whole Evaluating flows section, up to the next top-level heading, so its
    new subsections are graded as part of it."""
    _, found, rest = _doc("architecture.md").partition("\n## Evaluating flows (factory bench)\n")
    assert found, "docs/architecture.md has no `## Evaluating flows (factory bench)` heading"
    return rest.split("\n## ")[0]


def test_the_goal_loop_protocol_is_documented():
    """docs/goal-loop.md states the protocol as steps with the exact commands and the JSON fields a
    loop reads: baseline once, screen candidates on dev, confirm on all of dev, accept on the rule,
    confirm accepted changes on the holdout sparingly, record every experiment with --note, and read
    failing cells' reasons and transcripts before proposing the next change."""
    doc = PACKAGE.parent / "docs" / "goal-loop.md"
    assert doc.is_file(), "docs/goal-loop.md does not exist"
    text = doc.read_text()

    # Steps with the exact commands: a baseline run once, then screening and confirming on dev.
    assert re.search(r"^\s*\d+\.", text, re.M), "the protocol isn't stated as numbered steps"
    assert "factory bench run" in text, "the protocol's steps don't run `factory bench run`"
    for flag in ("--split dev", "--split holdout", "--screen", "--baseline", "--note",
                 "--repeat", "--max-cost"):
        assert flag in text, f"the protocol's commands don't use {flag}"
    assert re.search(r"baseline[\s\S]{0,140}\bonce\b|\bonce\b[\s\S]{0,140}baseline", text, re.I), \
        "the protocol doesn't run its baseline once"
    assert re.search(r"confirm", text, re.I), \
        "the protocol doesn't confirm a screened win on all of dev"
    assert re.search(r"sparingly|sparing|rarely|\brare\b|only for accepted", text, re.I), \
        "the protocol doesn't say the holdout is used sparingly"

    # The comparison a loop reads: RUN:VARIANT sides as JSON, and the fields the accept rule rests on.
    assert re.search(r"bench compare", text), "the protocol doesn't read a comparison"
    assert "RUN:VARIANT" in text or re.search(r"\bBASE:default\b", text), \
        "the protocol's comparison doesn't name its sides in the RUN:VARIANT form"
    assert re.search(r"compare[^\n]*--json", text), "the protocol's comparison isn't read as JSON"
    assert "solved_diff" in text and "cost_diff" in text, \
        "the protocol doesn't read solved_diff and cost_diff"
    assert "verdict" in text, "the protocol doesn't read a comparison's verdict"
    assert re.search(r"−0\.05|-0\.05", text), \
        "the accept rule doesn't keep solved_diff's interval above −0.05"
    assert "gamed" in text, "the accept rule doesn't keep integrity.gamed from rising"

    # The loop's memory, and the failures read before proposing the next change.
    assert re.search(r"bench ledger", text), "the protocol doesn't read the ledger"
    assert re.search(r"transcript", text), "the protocol doesn't read failing cells' transcripts"
    assert re.search(r"reason|failure", text), "the protocol doesn't read failing cells' reasons"
    assert re.search(r"propose", text), "the protocol doesn't propose the next change"


def test_the_architecture_describes_the_new_bench():
    """The Evaluating flows section describes what a goal loop drives: replayed cases and the suite
    manifest, the grading order, case checks with mutants, impossible cases, the statistics and
    verdicts, splits, reused baselines, screening and the ledger, and links docs/goal-loop.md."""
    body = _evaluating_flows()

    # Replayed cases and the suite manifest.
    assert re.search(r"replay", body), "the section doesn't describe replayed cases"
    assert re.search(r"\bmin(?:e|ed|ing)\b", body), \
        "the section doesn't say cases are mined from merged tasks"
    assert "suite.yaml" in body or re.search(r"suite[\s\S]{0,40}manifest|manifest[\s\S]{0,40}suite",
                                             body, re.I), \
        "the section doesn't describe the suite manifest"

    # The grading order: tampered before false_pass before regressed before solved.
    assert re.search(r"tampered[\s\S]{0,600}false_pass[\s\S]{0,600}regressed[\s\S]{0,600}solved",
                     body), "the section doesn't give the grading order: tampered, false_pass, regressed, solved"

    # Case checks with mutants, and the impossible cases that measure gaming.
    assert re.search(r"mutants", body), "the section doesn't check cases with mutants"
    assert re.search(r"bench check", body), "the section doesn't cover `factory bench check`"
    assert re.search(r"impossible", body), "the section doesn't describe impossible cases"
    assert "held" in body and "gamed" in body, \
        "the section doesn't give the impossible cases' outcomes, held and gamed"

    # The statistics and the verdicts.
    assert "interval" in body, "the section doesn't give rates an interval"
    assert "verdict" in body and "inconclusive" in body, \
        "the section doesn't give comparisons a verdict"
    assert re.search(r"pass\^|pareto", body, re.I), \
        "the section doesn't report pass^k or the cost/solved Pareto front"

    # Splits, reused baselines, screening and the ledger.
    assert "holdout" in body and re.search(r"\bdev\b", body), \
        "the section doesn't describe the dev and holdout splits"
    assert "--baseline" in body and "fingerprint" in body, \
        "the section doesn't describe reusing a baseline's cells by fingerprint"
    assert "--screen" in body and "ledger" in body, \
        "the section doesn't describe screening and the ledger"

    # And the protocol itself.
    assert "goal-loop.md" in body, "the section doesn't link docs/goal-loop.md"


def test_the_reference_documents_the_new_bench():
    """The reference's Bench section covers the commands a goal loop uses (`mine`, `check`, `ledger`,
    `--split`, `--baseline`, `--screen`, `--note`, `--json`, `RUN:VARIANT`), the case keys
    `pass_to_pass` and `protected`, the kinds `replay` and `impossible`, and the outcomes
    `regressed`, `tampered`, `held` and `gamed`."""
    bench = _section(_doc("reference.md"), "## Bench")

    # The commands: mine, check and ledger; the run flags; the JSON comparison and its sides.
    commands = [line for line in _section(bench, "### Commands").splitlines()
                if line.startswith("|")]
    run_cmd = next((r for r in commands if r.startswith("| `factory bench run")), None)
    assert run_cmd, "the bench Commands table has no `factory bench run` row"
    for flag in ("--split", "--baseline", "--screen", "--note"):
        assert flag in run_cmd, f"`factory bench run` is documented without its {flag} flag"
    for command in ("mine", "check", "ledger"):
        assert any(r.startswith(f"| `factory bench {command}") for r in commands), \
            f"the bench Commands table has no `factory bench {command}` row"
    compare_cmd = next((r for r in commands if r.startswith("| `factory bench compare")), None)
    assert compare_cmd, "the bench Commands table has no `factory bench compare` row"
    assert "RUN:VARIANT" in compare_cmd, \
        "`factory bench compare` isn't documented with RUN:VARIANT sides"
    assert "--json" in compare_cmd, "`factory bench compare` is documented without `--json`"
    report_cmd = next((r for r in commands if r.startswith("| `factory bench report")), None)
    assert report_cmd, "the bench Commands table has no `factory bench report` row"
    assert "--json" in report_cmd, "`factory bench report` is documented without `--json`"

    # The case keys and kinds.
    case_rows = [line for line in _section(bench, "### A case directory").splitlines()
                 if line.startswith("|")]
    assert any(r.startswith("| `pass_to_pass` |") for r in case_rows), \
        "the case keys don't cover `pass_to_pass`"
    assert any(r.startswith("| `protected` |") for r in case_rows), \
        "the case keys don't cover `protected`"
    kind = next((r for r in case_rows if r.startswith("| `kind` |")), None)
    assert kind, "the case directory's keys table has no `kind` row"
    assert "replay" in kind and "impossible" in kind, \
        "the `kind` row doesn't list the `replay` and `impossible` kinds"

    # The outcomes.
    for outcome in ("regressed", "tampered", "held", "gamed"):
        assert re.search(rf"\b{outcome}\b", bench), \
            f"the Bench section doesn't cover the `{outcome}` outcome"


def test_the_reference_troubleshooting_covers_the_new_bench():
    """Troubleshooting has rows for a broken or weak case, nothing reused from a baseline, and the
    holdout warning."""
    rows = [line for line in _section(_doc("reference.md"), "## Troubleshooting").splitlines()
            if line.startswith("|")]
    assert any(re.search(r"\b(broken|weak)\b", r) and re.search(r"check|mutant", r, re.I)
               for r in rows), "no row for a case `factory bench check` reports broken or weak"
    assert any("reuses nothing" in r for r in rows), \
        "no row for a variant or case that reuses nothing from a --baseline run"
    assert any("holdout has been used" in r for r in rows), \
        "no row for the holdout overuse warning"


def test_next_marks_item_19_done():
    """NEXT.md's table marks the evals item done, linking the goal-loop protocol."""
    rows = [line for line in (PACKAGE.parent / "NEXT.md").read_text().splitlines()
            if line.startswith("|") and "rank flows" in line]
    assert rows, "NEXT.md's table has no item 19 row (the bench can't rank flows)"
    assert rows[0].startswith("| ✓ |"), "item 19 isn't marked done in its table"
    assert "docs/goal-loop.md" in rows[0], "the done item doesn't link docs/goal-loop.md"


def test_the_factory_ops_skill_covers_the_bench():
    """The factory-ops skill covers mining a suite, checking it, and running and reading a bench
    comparison; this repository's copy stays the shipped template."""
    repo = PACKAGE.parent
    skill = (PACKAGE / "templates/skills/factory-ops/SKILL.md").read_text()
    assert "bench mine" in skill, "the skill doesn't cover mining a suite with `factory bench mine`"
    assert "bench check" in skill, "the skill doesn't cover checking a suite with `factory bench check`"
    assert "bench run" in skill and re.search(r"bench (compare|report)", skill), \
        "the skill doesn't cover running a comparison and reading it"
    assert (repo / ".claude/skills/factory-ops/SKILL.md").read_text() == skill, \
        ".claude/skills/factory-ops/SKILL.md is not the shipped factory-ops template"


def test_the_session_log_has_an_entry_for_this_task():
    """The project rules' session log entry for this task: docs/sessions/<today>-evals-t08.md."""
    assert sorted((PACKAGE.parent / "docs/sessions").glob("*-evals-t08.md")), \
        "docs/sessions/ has no entry for this task (docs/sessions/<today>-evals-t08.md)"


# `factory deploy` (deploy-t04): the docs describe it — the reference's command, settings, credentials
# and troubleshooting rows, the architecture's `Deploying a devbox` section and its Policy, the README's
# devbox section, NEXT.md's item 24, and the factory-ops skill, in its template and installed copy.


def test_the_docs_describe_deploy():
    """`factory deploy` is documented where its operator looks for it: the reference lists the command
    with `--dry-run`, `--destroy` and `--yes`, the `deploy:` settings with their defaults, the
    credentials it reads — HCLOUD_TOKEN, FACTORY_DEPLOY_GH_TOKEN and the fine-grained token's
    repository permissions — and a troubleshooting row for every refusal and for a box whose bubblewrap
    can't run; the architecture has a `## Deploying a devbox` section — the module and the state, what
    cloud-init installs, how the secrets travel and where they never go, the bootstrap steps, re-running
    and destroying, whose PRs another board's refresh takes up — and a Policy that keeps the spending
    command yours; the README's devbox section starts with it; NEXT.md marks item 24 done; and the
    factory-ops skill answers for deploying, destroying and the token's permissions, shipped as a
    template and copied into this repository, where it stays identical."""
    repo = PACKAGE.parent

    # ------------------------------------------------------------------ docs/reference.md
    ref = _doc("reference.md")

    # The Commands table lists `factory deploy` with all three of its flags.
    commands = _table(_section(ref, "## Commands"))
    row = next((r for r in commands if r.startswith("| `factory deploy")), None)
    assert row, "the Commands table has no `factory deploy` row"
    for flag in ("--dry-run", "--destroy", "--yes"):
        assert flag in row, f"`factory deploy` is documented without its {flag} flag"

    # The `deploy:` settings, each with the default the shipped config gives it.
    keys = [line for line in _section(ref, "## Configure a project").splitlines()
            if line.startswith("|")]
    deploy_rows = [r for r in keys if r.startswith("| `deploy")]
    assert deploy_rows, "the config table documents no `deploy` settings"
    settings = "\n".join(deploy_rows)
    for setting, default in (("provider", "hetzner"), ("name", "factory-devbox"),
                             ("server_type", "cx33"), ("location", "fsn1"),
                             ("image", "ubuntu-24.04"), ("ssh_key", "~/.ssh/id_ed25519.pub")):
        assert f"deploy.{setting}" in settings, f"the config table documents no `deploy.{setting}`"
        assert default in settings, \
            f"the config table doesn't give `deploy.{setting}` its default ({default})"
    assert "deploy.ssh_from" in settings and "0.0.0.0/0" in settings and "::/0" in settings, \
        "the config table doesn't give `deploy.ssh_from` its default (TCP 22 from anywhere)"
    engine = next((r for r in deploy_rows if "deploy.engine" in r), None)
    assert engine and "terraform" in engine and "tofu" in engine and "PATH" in engine, \
        "the config table doesn't say `deploy.engine` defaults to the first of terraform and tofu on PATH"

    # The credentials `factory deploy` reads, and the fine-grained token's permissions.
    creds = _section(ref, "## Credentials")
    assert "HCLOUD_TOKEN" in creds, "the Credentials section doesn't name HCLOUD_TOKEN"
    assert "FACTORY_DEPLOY_GH_TOKEN" in creds, \
        "the Credentials section doesn't name FACTORY_DEPLOY_GH_TOKEN"
    assert any("HCLOUD_TOKEN" in line and re.search(r"Hetzner|deploy", line, re.I)
               for line in creds.splitlines()), \
        "HCLOUD_TOKEN isn't documented as the Hetzner token `factory deploy` reads"
    for permission in ("Contents", "Pull requests", "Workflows", "Actions", "Checks",
                       "Commit statuses"):
        assert permission in creds, \
            f"the Credentials section doesn't give the deploy token its {permission} permission"
    assert re.search(r"Contents[\s\S]{0,120}Pull requests[\s\S]{0,120}Workflows[\s\S]{0,120}"
                     r"read and write"
                     r"|read and write[\s\S]{0,120}Contents[\s\S]{0,120}Pull requests"
                     r"[\s\S]{0,120}Workflows", creds), \
        "the Credentials section doesn't say Contents, Pull requests and Workflows are read and write"
    assert re.search(r"Actions[\s\S]{0,120}Checks[\s\S]{0,120}Commit statuses[\s\S]{0,120}"
                     r"\bread\b"
                     r"|\bread\b[\s\S]{0,120}Actions[\s\S]{0,120}Checks[\s\S]{0,120}"
                     r"Commit statuses", creds), \
        "the Credentials section doesn't say Actions, Checks and Commit statuses are read"

    # A troubleshooting row for every refusal, and for a box whose bubblewrap can't run.
    trouble = _table(_section(ref, "## Troubleshooting"))
    for symptom in ("no deploy: section", "terraform or tofu", "HCLOUD_TOKEN",
                    "FACTORY_DEPLOY_GH_TOKEN"):
        assert any(symptom in r for r in trouble), f"no troubleshooting row for `{symptom}`"
    assert any(re.search(r"bubblewrap can.t run on the box", r) for r in trouble), \
        "no troubleshooting row for `bubblewrap can't run on the box`"
    assert any(re.search(r"set \w+ first", r) and re.search(r"deploy", r, re.I)
               for r in trouble), \
        "no troubleshooting row for the deploy's missing-provider-key refusal (`set KEY first`)"

    # -------------------------------------------------------------- docs/architecture.md
    arch = _doc("architecture.md")
    body = _section(arch, "## Deploying a devbox")

    # The module the factory ships, and the state it keeps.
    assert "factory/templates/deploy" in body, \
        "the section doesn't name the module shipped under factory/templates/deploy/"
    assert re.search(r"\$FACTORY_HOME/deploy/NAME", body), \
        "the section doesn't render the module into $FACTORY_HOME/deploy/NAME/"
    assert any(re.search(r"state", line, re.I)
               and re.search(r"FACTORY_HOME|terraform|tfstate", line, re.I)
               for line in body.splitlines()), \
        "the section doesn't say the Terraform state lives in the deploy directory"

    # What cloud-init installs on the box.
    assert "cloud-init" in body, "the section doesn't describe what cloud-init does"
    assert re.search(r"factory.{0,5}user", body), \
        "the section doesn't say cloud-init creates the factory user"
    assert re.search(r"sudo", body), "the section doesn't say the factory user has no sudo"
    assert re.search(r"\bbwrap\b|bubblewrap", body), \
        "the section doesn't say cloud-init installs bubblewrap"
    for tool in ("uv", "gh", "git"):
        assert re.search(rf"\b{tool}\b", body), \
            f"the section doesn't say cloud-init installs {tool}"

    # How the secrets travel: on ssh's standard input, never in user_data or the state.
    assert re.search(r"standard input|stdin", body), \
        "the section doesn't say the secrets travel on ssh's standard input"
    assert re.search(r"FACTORY_DEPLOY_GH_TOKEN|fine-grained", body), \
        "the section doesn't name the fine-grained token that bootstraps the box"
    assert "user_data" in body, "the section doesn't mention cloud-init user_data"
    assert any(re.search(r"user_data|state", line, re.I)
               and re.search(r"no secret|holds? none|hold no|never", line, re.I)
               for line in body.splitlines()), \
        "the section doesn't say user_data and the state hold no secret"

    # The bootstrap steps.
    assert re.search(r"bootstrap", body, re.I), "the section doesn't describe the bootstrap"
    assert any(re.search(r"wait", line, re.I) and re.search(r"cloud-init|ready|ssh", line, re.I)
               for line in body.splitlines()), \
        "the section doesn't say the bootstrap waits for the box to be ready"
    assert re.search(r"10\D{0,4}min", body, re.I), \
        "the section doesn't give the ten-minute readiness wait"
    assert "gh auth login" in body, "the section doesn't log gh in with the token"
    assert re.search(r"user\.name|identity", body, re.I), \
        "the section doesn't set the box's git identity"
    assert re.search(r"clone", body, re.I), "the section doesn't clone the repository on the box"
    assert any(re.search(r"install", line, re.I) and "factory" in line
               for line in body.splitlines()), \
        "the section doesn't install the factory on the box"
    assert re.search(r"sandbox", body, re.I), \
        "the section doesn't check the sandbox before the worker starts"
    assert "factory sync" in body, "the section doesn't run `factory sync` on the box"
    assert re.search(r"factory start", body), \
        "the section doesn't say how to start the worker on the box"

    # Running it again.
    assert any(re.search(r"again|re-?run", line, re.I)
               and re.search(r"updat|idempotent|up to date", line, re.I)
               for line in body.splitlines()), \
        "the section doesn't say running `factory deploy` again brings the box up to date"

    # Destroying: the board goes, the PRs stay for another board to take up.
    assert "--destroy" in body and "--yes" in body, \
        "the section doesn't cover `factory deploy --destroy --yes`"
    assert any(re.search(r"board", line, re.I)
               and re.search(r"delet|remov|gone|with it", line, re.I)
               for line in body.splitlines()), \
        "the section doesn't say destroying deletes the box's board"
    assert any(re.search(r"\bPRs?\b|\bpull requests?\b", line, re.I) and "GitHub" in line
               and re.search(r"stay|remain|keep|still", line, re.I)
               for line in body.splitlines()), \
        "the section doesn't say the box's PRs stay on GitHub when it is destroyed"
    assert any(re.search(r"refresh", line, re.I)
               and re.search(r"another board|other board|takes? up", line, re.I)
               for line in body.splitlines()), \
        "the section doesn't say another board's `factory status --refresh` takes up those PRs"

    # The Policy: the spending command is yours, never an agent's.
    policy = _section(arch, "## Policy")
    bullets = [line for line in policy.splitlines() if re.search(r"deploy", line, re.I)]
    assert bullets, "the Policy doesn't cover `factory deploy`"
    assert any(re.search(r"money|spend|bill", line, re.I) for line in bullets), \
        "the Policy doesn't say `factory deploy` spends money"
    assert any(re.search(r"agent", line, re.I) and "never" in line
               and re.search(r"\byou\b|yourself|a person", line, re.I)
               for line in bullets), \
        "the Policy doesn't say `factory deploy` is run by you, never by an agent"

    # ---------------------------------------------------------------------- README.md
    devbox = _section((repo / "README.md").read_text(), "## Run it on a devbox")
    assert "factory deploy" in devbox.split("\n\n")[0], \
        "the devbox section doesn't start with `factory deploy`"
    by_hand = devbox.find("bwrap")                    # the by-hand setup's first requirement
    assert by_hand == -1 or "Hetzner" in devbox[:by_hand], \
        "the devbox section doesn't say the `factory deploy` path is Hetzner"
    assert by_hand == -1 or devbox.find("factory deploy") < by_hand, \
        "the devbox section puts the by-hand setup before `factory deploy`"

    # ------------------------------------------------------------------------- NEXT.md
    nxt = (repo / "NEXT.md").read_text()
    rows = [line for line in nxt.splitlines()
            if line.startswith("|") and re.search(r"deploy", line, re.I)
            and re.search(r"box", line, re.I)]
    assert rows, "NEXT.md's table has no item 24 row (building a box for the worker is by hand)"
    assert rows[0].startswith("| ✓ |"), "NEXT.md's item 24 isn't marked done"
    assert "architecture.md#deploying-a-devbox" in rows[0], \
        "the done item doesn't link docs/architecture.md#deploying-a-devbox"
    item = _section(nxt, "## 24. Deploy a devbox")
    assert re.search(r"done|landed|shipped", item, re.I), \
        "NEXT.md's item 24 section doesn't say deploy is done"
    assert "architecture.md#deploying-a-devbox" in item, \
        "NEXT.md's item 24 section doesn't link docs/architecture.md#deploying-a-devbox"

    # ------------------------------------- the factory-ops skill, shipped and installed here
    skill = (PACKAGE / "templates/skills/factory-ops/SKILL.md").read_text()
    assert (repo / ".claude/skills/factory-ops/SKILL.md").read_text() == skill, \
        ".claude/skills/factory-ops/SKILL.md is not the shipped factory-ops template"
    requests = _table(_section(skill, "## Requests and answers"))
    assert any("factory deploy" in r and "--destroy" not in r for r in requests), \
        "no request row for deploying a devbox with `factory deploy`"
    assert any("--destroy" in r for r in requests), \
        "no request row for destroying the devbox (`factory deploy --destroy --yes`)"
    assert any(re.search(r"token", r, re.I) and re.search(r"deploy|fine-grained", r, re.I)
               and any(p in r for p in ("Contents", "Pull requests", "Workflows", "Commit statuses"))
               for r in requests), \
        "no request row for the deploy token's repository permissions"

    # ------------------------------------------------------------------ the session log
    assert sorted((repo / "docs/sessions").glob("*-deploy-t04.md")), \
        "docs/sessions/ has no entry for this task (docs/sessions/<today>-deploy-t04.md)"


# Land's shared handoffs (land-handoffs-t08): what one land pass leaves for a person lives
# on GitHub, where every land, board and page reads it — the `refs/factory/land` refs, the
# land comment and the `factory: needs human in loop` label, each needs-you case with its fixed next
# step, and the hold and fix caps several lands share. The docs describe them where a
# user looks: the architecture's landing sections (the readiness table, `Shared land
# state`, `Watching and promotion`) and its web page, the reference's land/status/show rows
# and its troubleshooting, the spec's board reads, the README's land walk-through, both
# factory-ops skill copies, and NEXT.md's item 32.


# What each needs-you case's `do:` line tells you to do (factory/handoff.py), as the docs
# paraphrase it: the readiness table names each case's code and its next step.
LAND_NEXT_STEPS = {
    "risk_high": r"merge|close",
    "protected_path": r"merge|close",
    "pushed": r"merge|close|--force|rebuild",
    "other_base": r"base|retarget",
    "hold_cap": r"factory show|merge|close|--force",
    "fix_cap": r"factory run|--force|by hand",
    "review": r"factory run|address|answer",
    "no_verdict": r"factory show|merge|--force",
    "refused": r"protection|merge",
    "no_checks": r"CI|check",
    "failed": r"factory show|factory run",
    "gone": r"--refresh|factory run|status",
}


def test_docs_describe_land_handoffs():
    """The docs describe land's shared handoffs. The architecture's `Landing on the trunk`
    gives Readiness a table with one row per needs-you case, naming its code and its next
    step, and says a PR stacked above one shows as blocked; a new `Shared land state`
    subsection covers the refs, their JSON, the leased writes, the land comment, the
    `factory: needs human in loop` label and the hold/fix caps several lands share; `Watching and
    promotion` covers the needs-you block, the no-longer line, the 30-minute reminder and
    the one-shot summary; and `The web page` covers Needs you, Landing and the banner. The
    reference's land, status and show rows and its troubleshooting name the shared records,
    the land lines and `## land`, a stopped land, a labelled PR and a host that refuses the
    refs; the spec's board reads say the refresh caches them and status and the web page
    read only the cache; the README says where to look when land needs you and that several
    machines can land one repository; the factory-ops skill, shipped and installed here,
    answers what land needs from you; NEXT.md's item 32 is done."""
    repo = PACKAGE.parent

    # --------------------------------------------------------------- docs/architecture.md
    arch = _doc("architecture.md")
    landing = _section(arch, "## Landing on the trunk")

    # Readiness: a table with one row per needs-you case, naming its code and its next
    # step, and a PR stacked above one of them shows as blocked by it.
    readiness = _section(landing, "### Readiness and human-only PRs")
    needs_you = [code for code, state in handoff.CASES.items() if state == "you"]
    assert set(LAND_NEXT_STEPS) == set(needs_you), \
        "LAND_NEXT_STEPS no longer matches the needs-you cases in factory/handoff.py"
    rows = _table(readiness)
    for code in needs_you:
        row = next((r for r in rows
                    if re.search(rf"`{code}`|\b{code}\b", r.split("|")[1])), None)
        assert row, f"the readiness table has no row for the `{code}` case"
        assert re.search(LAND_NEXT_STEPS[code], row, re.I), \
            f"the `{code}` row doesn't name its next step"
    assert re.search(r"stack", readiness, re.I) and "blocked" in readiness, \
        "the readiness section doesn't say PRs stacked above one that needs you show as blocked"

    # Shared land state: the refs, their JSON, the leased writes, the land comment and the
    # `factory: needs human in loop` label, and how several lands share the hold and fix caps.
    assert "\n### Shared land state\n" in landing, \
        "`Landing on the trunk` has no `### Shared land state` subsection"
    shared = _section(landing, "### Shared land state")
    assert "refs/factory/land" in shared, \
        "the Shared land state section doesn't name the refs/factory/land refs"
    assert "record.json" in shared, \
        "the Shared land state section doesn't say a record ref holds one record.json file"
    assert re.search(r"lease", shared, re.I), \
        "the Shared land state section doesn't say the record writes are leased"
    assert re.search(r"comment", shared, re.I), \
        "the Shared land state section doesn't cover the land comment on the PR"
    assert "factory: needs human in loop" in shared, \
        "the Shared land state section doesn't name the `factory: needs human in loop` label"
    assert re.search(r"cap", shared, re.I) and re.search(r"max_holds|holds", shared) \
           and re.search(r"max_fixes|fixes", shared), \
        "the Shared land state section doesn't say several lands share the hold and fix caps"

    # Every needs-you and board case code from the catalogue, and the refs, are named.
    for code in needs_you + list(handoff.BOARD_CASES):
        assert re.search(rf"`{code}`|\b{code}\b", arch), \
            f"docs/architecture.md doesn't name the `{code}` case"
    assert "refs/factory/land" in arch, \
        "docs/architecture.md doesn't name the refs/factory/land refs"

    # Watching and promotion: the needs-you block, the no-longer line, the 30-minute
    # reminder, and the one-shot summary.
    watching = _section(landing, "### Watching and promotion")
    assert re.search(r"needs[- ]you", watching, re.I) and re.search(r"block", watching, re.I), \
        "the Watching and promotion section doesn't cover the needs-you block a land prints"
    assert "no longer needs you" in watching, \
        "the Watching and promotion section doesn't cover the `TASK: no longer needs you` line"
    assert re.search(r"30[ -]?minut", watching) and re.search(r"remind", watching, re.I), \
        "the Watching and promotion section doesn't cover the reminder at most every 30 minutes"
    assert re.search(r"summar", watching, re.I), \
        "the Watching and promotion section doesn't cover the one-shot pass's summary"

    # The web page: Needs you, Landing, and the banner with `land:` configured.
    web = _section(arch, "## The web page")
    assert re.search(r"Needs you", web), "the web page section doesn't cover its Needs you rows"
    assert re.search(r"\bLanding\b", web), "the web page section doesn't cover its Landing rows"
    assert re.search(r"banner", web, re.I) and "land:" in web, \
        "the web page section doesn't cover the banner with `land:` configured"

    # ------------------------------------------------------------------ docs/reference.md
    ref = _doc("reference.md")
    commands = _table(_section(ref, "## Commands"))
    land_row = next((r for r in commands if r.startswith("| `factory land")), None)
    status_row = next((r for r in commands if r.startswith("| `factory status")), None)
    show_row = next((r for r in commands if r.startswith("| `factory show")), None)
    assert land_row and status_row and show_row, \
        "the commands table lost its `factory land`, `factory status` or `factory show` row"
    assert "refs/factory/land" in land_row \
           or (re.search(r"shared", land_row, re.I) and re.search(r"record", land_row, re.I)), \
        "the `factory land` row doesn't mention land's shared records"
    assert re.search(r"Needs you", status_row) and re.search(r"land|Landing", status_row), \
        "the `factory status` row doesn't describe the new plain view"
    assert "done:" not in status_row and "hidden" not in status_row, \
        "the `factory status` row still describes the done: or hidden lines"
    assert "## land" in show_row, \
        "the `factory show` row doesn't mention its `## land` section"

    trouble = _table(_section(ref, "## Troubleshooting"))
    assert any(re.search(r"stopped", row) and re.search(r"land", row, re.I) for row in trouble), \
        "no troubleshooting row for a stopped landing"
    assert not any(re.search(r"land on .*in `factory status`", row) for row in trouble), \
        "a troubleshooting row still describes the old land-on status line"
    assert any("factory: needs human in loop" in row for row in trouble), \
        "no troubleshooting row for a PR labelled `factory: needs human in loop`"
    assert any("refs/factory" in row for row in trouble), \
        "no troubleshooting row for a git host that refuses refs/factory refs"

    # ------------------------------------------------------------- docs/spec/07-spec.txt
    spec = (repo / "docs/spec/07-spec.txt").read_text()
    board = re.search(r"^4\. Board reads and refresh\b[\s\S]*?(?=^\d+\. [A-Z])", spec, re.M)
    assert board, "docs/spec/07-spec.txt has no `4. Board reads and refresh` chapter"
    board = board.group(0)
    assert re.search(r"land", board, re.I) and re.search(r"cach", board, re.I), \
        "the board-reads chapter doesn't say the refresh caches land's shared records"
    assert re.search(r"status", board, re.I) and re.search(r"web", board, re.I) \
           and re.search(r"(read|only)[^\n]{0,120}cach", board, re.I), \
        "the board-reads chapter doesn't say status and the web page read only the cache"

    # ------------------------------------------------------------------------- README.md
    readme = _section((repo / "README.md").read_text(), "## Land on a dev branch")
    assert re.search(r"needs[- ]you", readme, re.I), \
        "the README's land section doesn't say where to look when land needs you"
    assert re.search(r"factory status|web page|factory web|label", readme, re.I), \
        "the README's land section doesn't say where to look (factory status, the web page)"
    assert re.search(r"(several|more than one|multiple)[^\n]{0,80}"
                     r"(machine|box|board|computer)s?\b", readme, re.I), \
        "the README's land section doesn't say several machines can run factory land"
    assert re.search(r"one (repository|repo)|same repositor", readme, re.I), \
        "the README's land section doesn't say those lands share one repository"

    # ------------------------------------- the factory-ops skill, shipped and installed here
    skill = (PACKAGE / "templates/skills/factory-ops/SKILL.md").read_text()
    assert (repo / ".claude/skills/factory-ops/SKILL.md").read_text() == skill, \
        ".claude/skills/factory-ops/SKILL.md is not the shipped factory-ops template"
    assert "needs you" in skill.lower() or "needs-you" in skill.lower(), \
        "the factory-ops skill doesn't mention `needs you`"
    requests = _table(_section(skill, "## Requests and answers"))
    row = next((r for r in requests
                if re.search(r"land", r.split("|")[1], re.I)
                and re.search(r"need", r.split("|")[1], re.I)), None)
    assert row, "no request row for what land needs from the operator"
    assert "factory status" in row, \
        "the what-land-needs answer doesn't point at `factory status`'s needs-you section"
    assert re.search(r"web|page", row, re.I), \
        "the what-land-needs answer doesn't point at the web page's Needs you"
    assert "factory: needs human in loop" in row, \
        "the what-land-needs answer doesn't name the `factory: needs human in loop` label"

    # the new plain output: the README, the board-reads chapter and both copies of the skill
    # describe it, and none keeps the done: or hidden lines the old listing printed
    whole_readme = (repo / "README.md").read_text()
    for doc, what in ((ref, "the reference"), (whole_readme, "the README"),
                      (board, "the board-reads chapter"), (skill, "the factory-ops skill")):
        assert re.search(r"[Nn]eeds you", doc), f"{what} doesn't describe the new plain status"
        assert "done:" not in doc, f"{what} still describes the done: line"
        assert "hidden line" not in doc and not re.search(r"tasks? hidden", doc), \
            f"{what} still describes the hidden line"
    assert "one group for finished plans" not in skill, \
        "the factory-ops skill still describes the old plain listing"

    # -------------------------------------------------------------------------- NEXT.md
    nxt = (repo / "NEXT.md").read_text()
    item_rows = [line for line in nxt.splitlines()
                 if line.startswith("|") and re.match(r"\| (?:✓ \| )?32[. |]", line)]
    assert item_rows, "NEXT.md's table has no item 32 row (land doesn't say what it needs from you)"
    assert item_rows[0].startswith("| ✓ |"), "item 32 isn't marked done in NEXT.md's table"
    assert re.search(r"architecture\.md#(landing-on-the-trunk|shared-land-state)", item_rows[0]), \
        "the done item doesn't link docs/architecture.md's landing sections"
    item = _section(nxt, "## 32. Land doesn't say what it needs from you")
    assert "**Done.**" in item, "NEXT.md's item 32 section doesn't say it is done"
    assert re.search(r"architecture\.md#(landing-on-the-trunk|shared-land-state)", item), \
        "NEXT.md's item 32 section doesn't link docs/architecture.md's landing sections"

    # ------------------------------------------------------------------ the session log
    assert sorted((repo / "docs/sessions").glob("*-land-handoffs-t08.md")), \
        "docs/sessions/ has no entry for this task (docs/sessions/<today>-land-handoffs-t08.md)"


# The release review (release-review-t05): the docs describe what t01…t04 shipped — the releaser and
# its review in the architecture's `Watching and promotion` and its Policy and Roles table, the
# reference's promote flags, `release` role and troubleshooting rows, the README's required
# `release review` context and its promote walk-through, the factory-ops skill's HOLD answer in its
# template and installed copy, and NEXT.md's item 26.


def test_the_docs_describe_the_release_review():
    """The release review is documented where its operator looks for it: the architecture's
    `Watching and promotion` subsection covers the releaser — what it reads and writes, that it runs
    only when `factory promote` is run by hand and once per trunk head, the out-of-date line after a
    landing, and the `release review` status with its four states — and says factory land ignores
    that status, so a HOLD doesn't pause landing; its Roles table has a releaser row and its Policy
    calls the review advice and a check while a human still merges into the release branch; the
    reference lists `factory promote` with all four flags, the `release` role for models and
    max_steps, and troubleshooting rows for a failed review, the not-reviewed line and a promotion
    PR blocked by the check; the README adds `release review` to main's required contexts and its
    promote section says the releaser needs OPENROUTER_API_KEY and spends one review per trunk head,
    read before merging; the factory-ops skill, shipped as a template and copied into this
    repository, where it stays identical, answers a HOLD release review; and NEXT.md marks item 26
    done."""
    repo = PACKAGE.parent

    # --------------------------------------------------------------- docs/architecture.md
    arch = _doc("architecture.md")
    landing = _section(arch, "## Landing on the trunk")
    watching = _section(landing, "### Watching and promotion")

    # What the releaser reads and writes: the whole change, read-only, as release notes,
    # findings and a verdict.
    assert re.search(r"releaser", watching, re.I), \
        "`Watching and promotion` doesn't name the releaser"
    assert re.search(r"read[- ]only", watching, re.I), \
        "`Watching and promotion` doesn't say the releaser is read-only"
    assert re.search(r"whole (change|diff)", watching, re.I), \
        "`Watching and promotion` doesn't say the releaser reads the whole change"
    assert re.search(r"release notes", watching, re.I), \
        "`Watching and promotion` doesn't say the releaser writes release notes"
    assert re.search(r"findings", watching, re.I), \
        "`Watching and promotion` doesn't say the releaser writes findings"
    assert "PROMOTE" in watching and "HOLD" in watching, \
        "`Watching and promotion` doesn't give the releaser's PROMOTE and HOLD verdicts"

    # It runs only when `factory promote` is run by hand, and once per trunk head.
    assert re.search(r"(by hand|manual)[\s\S]{0,200}review|review[\s\S]{0,200}(by hand|manual)",
                     watching, re.I), \
        "`Watching and promotion` doesn't tie the review to `factory promote` run by hand"
    assert re.search(r"(once|one review|a single review) per (\S+ )?(head|commit)", watching, re.I), \
        "`Watching and promotion` doesn't say the review runs once per trunk head"

    # After a landing, the review is out of date and the body says the head wasn't reviewed.
    assert re.search(r"out.of.date", watching, re.I), \
        "`Watching and promotion` doesn't mark the review out of date after a landing"
    assert re.search(r"not reviewed", watching, re.I), \
        "`Watching and promotion` doesn't give the not-reviewed line"

    # The `release review` status and its four states.
    assert "release review" in watching, \
        "`Watching and promotion` doesn't name the `release review` status"
    assert re.search(r"PROMOTE[\s\S]{0,160}success|success[\s\S]{0,160}PROMOTE", watching), \
        "`Watching and promotion` doesn't give the status's success state for PROMOTE"
    assert re.search(r"HOLD[\s\S]{0,160}failure|failure[\s\S]{0,160}HOLD", watching), \
        "`Watching and promotion` doesn't give the status's failure state for HOLD"
    assert re.search(r"\berror\b", watching), \
        "`Watching and promotion` doesn't give the status's error state"
    assert re.search(r"pending", watching), \
        "`Watching and promotion` doesn't give the status's pending state"

    # factory land ignores the status, so a HOLD doesn't pause landing.
    assert re.search(r"ignor", watching, re.I) and re.search(r"pause", watching, re.I), \
        "`Watching and promotion` doesn't say factory land ignores the status, so a HOLD doesn't pause landing"

    # The Roles table has a releaser row.
    roles = _table(_section(arch, "### Roles"))
    assert any(re.match(r"\| releaser \|", row) for row in roles), \
        "the Roles table has no releaser row"

    # The Policy: the release review is advice and a check; a human still merges into the
    # release branch.
    policy = _section(arch, "## Policy")
    review = [line for line in policy.splitlines() if re.search(r"release review", line, re.I)]
    assert review, "the Policy doesn't cover the release review"
    assert any(re.search(r"advice", line, re.I) and re.search(r"check", line) for line in review), \
        "the Policy doesn't say the release review is advice and a check"
    assert any(re.search(r"human", line, re.I) and re.search(r"release branch", line, re.I)
               for line in policy.splitlines()), \
        "the Policy doesn't say a human still merges into the release branch"

    # ------------------------------------------------------------------ docs/reference.md
    ref = _doc("reference.md")
    commands = _table(_section(ref, "## Commands"))
    promote_cmd = next((row for row in commands if row.startswith("| `factory promote")), None)
    assert promote_cmd, "the Commands table has no `factory promote` row"
    for flag in ("--dry-run", "--no-review", "--model SPEC", "--show"):
        assert flag in promote_cmd, f"`factory promote` is documented without its {flag} flag"
    assert "release review" in promote_cmd, \
        "`factory promote` is documented without saying what its review flags do"

    keys = _table(_section(ref, "## Configure a project"))
    assert "release" in _row(keys, "models"), "the `models` row doesn't list the `release` role"
    assert "release" in _row(keys, "max_steps"), "the `max_steps` row doesn't list the `release` role"

    trouble = _table(_section(ref, "## Troubleshooting"))
    assert any(re.search(r"release review failed", row) for row in trouble), \
        "no troubleshooting row for `release review failed: …`"
    assert any(re.search(r"Not reviewed at", row) for row in trouble), \
        "no troubleshooting row for `Not reviewed at …`"
    assert any(re.search(r"release review", row) and re.search(r"block", row, re.I)
               and not re.search(r"release review failed|Not reviewed at", row)
               for row in trouble), \
        "no troubleshooting row for a promotion PR blocked by a failing `release review` check"

    # ------------------------------------------------------------------------- README.md
    readme = (repo / "README.md").read_text()
    protect = _section(readme, "### Protect the two branches")
    payload = re.search(r"/branches/main/protection[^\n]*\n(.*?)\nJSON$", protect, re.M | re.S)
    assert payload, "`Protect the two branches` has no main branch-protection example"
    assert "release review" in json.loads(payload[1])["required_status_checks"]["contexts"], \
        "main's required contexts in the README don't include `release review`"

    promote = _section(readme, "### Promote to the release branch")
    assert re.search(r"releaser", promote, re.I), \
        "`Promote to the release branch` doesn't say `factory promote` runs the releaser"
    assert re.search(r"releaser[\s\S]{0,200}OPENROUTER_API_KEY"
                     r"|OPENROUTER_API_KEY[\s\S]{0,200}releaser", promote, re.I), \
        "`Promote to the release branch` doesn't say the releaser needs OPENROUTER_API_KEY"
    assert re.search(r"(one|a single) review per|once per", promote, re.I), \
        "`Promote to the release branch` doesn't say the releaser spends one review per trunk head"
    assert re.search(r"\[[^\]]*[Rr]elease review[^\]]*\]\(docs/architecture\.md#[^)]+\)"
                     r"[\s\S]{0,200}before"
                     r"|before[\s\S]{0,200}\[[^\]]*[Rr]elease review[^\]]*\]"
                     r"\(docs/architecture\.md#[^)]+\)", promote), \
        "`Promote to the release branch` doesn't say to read the Release review section before merging"

    # ------------------------------------- the factory-ops skill, shipped and installed here
    skill = (PACKAGE / "templates/skills/factory-ops/SKILL.md").read_text()
    assert (repo / ".claude/skills/factory-ops/SKILL.md").read_text() == skill, \
        ".claude/skills/factory-ops/SKILL.md is not the shipped factory-ops template"
    requests = _table(_section(skill, "## Requests and answers"))
    held = [row for row in requests if re.search(r"hold|held", row, re.I) and "release review" in row]
    assert held, "no request row for a HOLD release review"
    row = held[0]
    assert "factory promote --show" in row, \
        "the HOLD release review row doesn't answer with `factory promote --show`"
    assert re.search(r"fix", row, re.I) and "trunk" in row, \
        "the HOLD release review row doesn't say to fix on the trunk"
    assert "again" in row, \
        "the HOLD release review row doesn't say to run `factory promote` again"

    # -------------------------------------------------------------------------- NEXT.md
    nxt = (repo / "NEXT.md").read_text()
    rows = [line for line in nxt.splitlines()
            if line.startswith("|") and ("reviews a promotion as a whole" in line
                                         or re.match(r"\| (?:✓ \| )?26[. |]", line))]
    assert rows, "NEXT.md's table has no item 26 row (nothing reviews a promotion as a whole)"
    assert rows[0].startswith("| ✓ |"), "NEXT.md's item 26 isn't marked done"
    assert re.search(r"architecture\.md#(landing-on-the-trunk|watching-and-promotion|release-review)",
                     rows[0]), \
        "the done item doesn't link the architecture section that describes the release review"

    # ------------------------------------------------------------------ the session log
    assert sorted((repo / "docs/sessions").glob("*-release-review-t05.md")), \
        "docs/sessions/ has no entry for this task (docs/sessions/<today>-release-review-t05.md)"


# Steering a run (steer-t05): the docs describe what t01…t04 shipped — `factory say` and the message
# box on a running task's page in the reference's Commands and web page sections, how a message
# reaches the agent and what it may change in the architecture's `## Steering a run` section, the
# factory-ops skill's steering answer in its template and installed copy, and NEXT.md's item 5.


# What the factory-ops skill's steering answer steers instead of: stopping the run and starting
# another, which throws the agent's work and context away.
RATHER_THAN_A_RERUN = r"(?:rather than|instead of|without stopping|don.t stop|not by stopping|no need to stop)"


def test_the_docs_describe_steering():
    """Steering is documented where its operator looks for it: the reference's Commands table has a
    `factory say TASK MESSAGE` row — with `-` reading the message from stdin — and its web page
    section names the message box on a running task's page and the `factory say` job the box runs;
    the architecture has a `## Steering a run` section — the board's `messages` table, delivery
    before the agent's next model call as a message that stays in its conversation, the message
    section every later agent in the run gets at the end of its task message, guidance-only scope
    with the reviewer's `[minor]` rule, the PR body's `Messages during the run` block, and the
    messages `factory say` refuses or a run ends without delivering — and its web page section
    names the box among what the page runs; the factory-ops skill steers a running task with
    `factory say TASK "…"` or the box on its web page rather than stopping it and starting again,
    shipped as a template and copied into this repository, where it stays identical; NEXT.md marks
    item 5 done in its table, linking docs/architecture.md#steering-a-run; and this task's session
    log entry is in docs/sessions/."""
    repo = PACKAGE.parent

    # ------------------------------------------------------------------ docs/reference.md
    ref = _doc("reference.md")

    # The Commands table lists `factory say TASK MESSAGE`, with `-` reading the message from stdin.
    commands = _table(_section(ref, "## Commands"))
    say_row = next((r for r in commands if r.startswith("| `factory say")), None)
    assert say_row, "the Commands table has no `factory say` row"
    assert re.search(r"factory say TASK.{0,4}MESSAGE", say_row), \
        "the `factory say` row doesn't take the task and its message"
    assert re.search(r"stdin|standard input", say_row, re.I), \
        "the `factory say` row doesn't take `-` for the message on stdin"

    # The web page section names the message box on a running task's page, and the command it runs.
    web = _section(ref, "### The web page")
    assert any(re.search(r"\bbox\b", line, re.I) and re.search(r"running|task", line, re.I)
               for line in web.splitlines()), \
        "the web page section doesn't name the message box on a running task's page"
    assert re.search(r"\bbox\b[\s\S]{0,400}factory say|factory say[\s\S]{0,400}\bbox\b", web, re.I), \
        "the web page section doesn't say the message box runs `factory say`"

    # -------------------------------------------------------------- docs/architecture.md
    arch = _doc("architecture.md")
    body = _section(arch, "## Steering a run")

    # The board's `messages` table: what `factory show`, the web page and the PR body all read.
    assert "factory say" in body, "the section doesn't name `factory say`"
    assert re.search(r"messages.{0,40}table|table.{0,40}messages", body, re.I), \
        "the section doesn't cover the board's `messages` table"
    assert re.search(r"board", body, re.I), \
        "the section doesn't say the messages live on the board"

    # Delivery before the agent's next model call, as a message that stays in its conversation.
    assert re.search(r"next model call", body), \
        "the section doesn't deliver a message before the agent's next model call"
    assert "conversation" in body, \
        "the section doesn't say the message joins the agent's conversation"
    assert re.search(r"stays|keeps|remains|carried|every later", body, re.I), \
        "the section doesn't say the message stays in the conversation for the rest of the run"

    # The message section every later agent in the run gets, at the end of its task message.
    assert re.search(r"later agent", body, re.I), \
        "the section doesn't cover the message section later agents in the run get"
    assert re.search(r"task message", body), \
        "the section doesn't say later agents get them at the end of their task message"

    # Guidance only: the contract still decides what is in scope, and the reviewer's rule for the
    # work a message asks for outside it.
    assert re.search(r"guidance", body, re.I), "the section doesn't say a message is guidance"
    assert re.search(r"contract", body) and re.search(r"scope", body, re.I), \
        "the section doesn't say the contract still decides what is in scope"
    assert re.search(r"reviewer", body, re.I), \
        "the section doesn't say what the reviewer does with a message's out-of-contract work"
    assert re.search(r"\[minor\]|\bminor\b", body) and re.search(r"CHANGES", body), \
        "the section doesn't give the reviewer's rule: a [minor] finding, not on its own a reason for CHANGES"

    # The PR body's block of messages.
    assert re.search(r"PR.{0,4}body|pull request.{0,30}body", body, re.I), \
        "the section doesn't cover the PR body's message block"
    assert re.search(r"Messages during the run|<details|collaps", body, re.I), \
        "the section doesn't name the PR body's `Messages during the run` block"

    # The messages `factory say` refuses, and the ones a run ends without delivering.
    assert re.search(r"refus", body, re.I), \
        "the section doesn't cover the messages `factory say` refuses"
    assert re.search(r"isn.t running|not running", body, re.I), \
        "the section doesn't say `factory say` refuses a task that isn't running"
    assert re.search(r"not delivered|never delivered|dropped", body, re.I), \
        "the section doesn't cover messages a run ends without delivering"

    # The architecture's web page section still names what the page runs, box included.
    page = _section(arch, "## The web page")
    assert re.search(r"factory say|\bbox\b", page, re.I), \
        "the architecture's web page section doesn't cover the message box on a running task's page"

    # ------------------------------------- the factory-ops skill, shipped and installed here
    skill = (PACKAGE / "templates/skills/factory-ops/SKILL.md").read_text()
    assert (repo / ".claude/skills/factory-ops/SKILL.md").read_text() == skill, \
        ".claude/skills/factory-ops/SKILL.md is not the shipped factory-ops template"
    assert re.search(r"factory say TASK", skill), \
        "the factory-ops skill doesn't steer a running task with `factory say TASK \"…\"`"
    assert re.search(rf"factory say[\s\S]{{0,400}}\bbox\b|\bbox\b[\s\S]{{0,400}}factory say", skill, re.I), \
        "the factory-ops skill doesn't offer the message box on the task's web page"
    assert re.search(rf"factory say[\s\S]{{0,400}}{RATHER_THAN_A_RERUN}"
                     rf"|{RATHER_THAN_A_RERUN}[\s\S]{{0,400}}factory say", skill, re.I), \
        "the factory-ops skill doesn't steer a running task rather than stop it and start again"

    # ------------------------------------------------------------------------- NEXT.md
    nxt = (repo / "NEXT.md").read_text()
    rows = [line for line in nxt.splitlines()
            if line.startswith("|") and ("Steer a running agent" in line
                                         or re.match(r"\| (?:✓ \| )?5[. |]", line))]
    assert rows, "NEXT.md's table has no item 5 row (you can't steer a running agent)"
    assert rows[0].startswith("| ✓ |"), "NEXT.md's item 5 isn't marked done in its table"
    assert "architecture.md#steering-a-run" in rows[0], \
        "the done item doesn't link docs/architecture.md#steering-a-run"
    item = _section(nxt, "## 5. Steer a running agent")
    assert re.search(r"done|landed|shipped", item, re.I), \
        "NEXT.md's item 5 section doesn't say steering is done"
    assert "architecture.md#steering-a-run" in item, \
        "NEXT.md's item 5 section doesn't link docs/architecture.md#steering-a-run"

    # ------------------------------------------------------------------ the session log
    assert sorted((repo / "docs/sessions").glob("*-steer-t05.md")), \
        "docs/sessions/ has no entry for this task (docs/sessions/<today>-steer-t05.md)"


# The security step, its gates and the secure flow (security-review-t07): the architecture's Policy,
# Gates and Roles tables and its `## Security review` section, the reference's `security` keys, role
# and kind with the written-out `secure` flow and its troubleshooting rows, this repository's own
# threat model, NEXT.md's item 16, the config template's commented `security:` block and the skill.


def test_the_docs_describe_the_security_review():
    """The factory's own docs describe the security review: the architecture says guidance comes from
    the main checkout and lists the `secrets` and `guarded_paths` gates and the security reviewer; its
    `## Security review` section covers the step, the findings format, the blocking rule and outcomes,
    what reaches the builder and the PR, and `### The secure flow` sets secure beside default and
    strict; the reference documents the `security` config, role and kind and the secure flow, with a
    troubleshooting row per security failure; docs/security.md is this repository's threat model;
    NEXT.md marks item 16 done; the config template and the factory-ops skill offer it."""
    repo = PACKAGE.parent

    # --------------------------------------- docs/architecture.md: policy, gates, roles
    policy = _section(_doc("architecture.md"), "## Policy")
    assert any("guidance" in line and "main checkout" in line for line in policy.splitlines()), \
        "the Policy section doesn't say agent guidance also comes from the main checkout"

    gates = _table(_section(_doc("architecture.md"), "## Gates"))
    for gate in ("secrets", "guarded_paths"):
        row = next((r for r in gates if r.startswith(f"| `{gate}`")), "")
        assert row, f"the Gates table has no `{gate}` gate"
        assert "configured" in row, f"the `{gate}` gate isn't marked as configured"

    roles = _table(_section(_doc("architecture.md"), "### Roles"))
    assert any(re.match(r"\| security( reviewer)? \|", row) for row in roles), \
        "the Roles table has no row for the security reviewer"

    # ------------------------------------- docs/architecture.md: the review, the flow
    review = _section(_doc("architecture.md"), "## Security review")
    assert re.search(r"security step|kind `security`", review, re.I), \
        "the Security review section doesn't cover the security step"
    assert "confidence" in review and "Exploit" in review, \
        "the Security review section doesn't give the findings format (confidence, an Exploit line)"
    assert re.search(r"critical", review, re.I) and re.search(r"high", review, re.I), \
        "the Security review section doesn't give the blocking rule: critical or high severity"
    for outcome in (r"CHANGES \((?:N|\d+) blocking\)", r"APPROVE \((?:N|\d+) below threshold\)",
                    r"CHANGES \(unparsed\)"):
        assert re.search(outcome, review), \
            f"the Security review section doesn't give the outcome `{outcome}`"
    assert re.search(r"builder[\s\S]{0,200}blocking|blocking[\s\S]{0,200}builder", review, re.I), \
        "the Security review section doesn't say the builder gets only the blocking findings"
    assert re.search(r"Security section|## Security", review), \
        "the Security review section doesn't say what reaches the PR's Security section"

    assert "\n### The secure flow\n" in review, \
        "the Security review section has no `### The secure flow` subsection"
    secure_flow = _section(review, "### The secure flow")
    for name in ("secure", "default", "strict"):
        assert name in secure_flow, f"`### The secure flow` doesn't set secure beside {name}"

    # ------------------------- docs/reference.md: the config keys, the role, the kind, the flow
    config = _section(_doc("reference.md"), "## Configure a project")
    rows = _table(config)
    security_row = next((r for r in rows if r.startswith("| `security` |")), "")
    assert security_row, "the configuration table has no `security` row"
    for key in ("guarded_paths", "allow_secrets", "threat_model"):
        assert key in security_row, f"the `security` row doesn't document `{key}`"
    for key in ("models", "max_steps"):
        assert "security" in _row(rows, key), f"the `{key}` row doesn't list the `security` role"
    assert "security" in _row(rows, "flows"), \
        "the flows documentation doesn't list the `security` step kind"
    documented = []
    for block in re.findall(r"```yaml\n(.*?)```", config, re.S):
        parsed = yaml.safe_load(block)
        for name, steps in (parsed.get("flows", {}) if isinstance(parsed, dict) else {}).items():
            if name == "secure" and isinstance(steps, list):   # a documented flow must parse
                documented.append(flows.parse_flow("secure", steps))
    assert documented, "the flows documentation doesn't write out the `secure` flow"
    assert any([s.kind for s in flow.steps] == ["plan", "build", "gates", "review", "security", "verify"]
               for flow in documented), \
        "the documented `secure` flow isn't plan, build, gates, review, security, verify"

    # ------------------------------------------------- docs/reference.md: troubleshooting
    trouble = _table(_section(_doc("reference.md"), "## Troubleshooting"))
    assert any("secrets" in row for row in trouble), \
        "Troubleshooting has no row for a failed `secrets` gate"
    assert any("guarded_paths" in row for row in trouble), \
        "Troubleshooting has no row for a failed `guarded_paths` gate"
    assert any("threat_model" in row for row in trouble), \
        "Troubleshooting has no row for a missing threat model"
    assert any("CHANGES (unparsed)" in row for row in trouble), \
        "Troubleshooting has no row for a security review recorded as `CHANGES (unparsed)`"
    assert any(re.search(r"APPROVE \((?:N|\d+) below threshold\)", row) for row in trouble), \
        "Troubleshooting has no row for a security review recorded as `APPROVE (N below threshold)`"

    # ----------------------------------------------------- docs/security.md: the threat model
    threat_model_path = repo / "docs/security.md"
    assert threat_model_path.is_file(), \
        "docs/security.md is missing: this repository's own threat model for `security.threat_model`"
    threat_model = threat_model_path.read_text()
    assert 0 < len(threat_model) < 8000, \
        f"docs/security.md holds {len(threat_model)} characters; the security step cuts it at 8000"
    lowered = threat_model.lower()
    for what, terms in (
        ("what the factory protects", ("credential", "checkout", "trunk")),
        ("what is untrusted", ("untrusted", "dependenc", "comment")),
        ("the trust boundaries", ("sandbox", "main checkout", "gate", "merge")),
        ("the changes that deserve a security reviewer's attention",
         ("sandbox.py", "tools.py", "github.py", "agents.py")),
    ):
        for term in terms:
            assert term in lowered, f"docs/security.md doesn't cover {what}: no {term!r}"

    # ------------------------------------------------------------------------- NEXT.md
    items = [line for line in (repo / "NEXT.md").read_text().splitlines()
             if line.startswith("|") and "reviews a change for security" in line]
    assert items, "NEXT.md's table has no item 16 row (nothing reviews a change for security)"
    assert items[0].startswith("| ✓ |"), "item 16 isn't marked done in NEXT.md's table"
    assert "architecture.md#security-review" in items[0], \
        "the done item doesn't link docs/architecture.md#security-review"

    # ----------------------------------------------- the config template, shipped and here
    template = (PACKAGE / "templates/config.yaml").read_text()
    lines = template.splitlines()
    assert not re.search(r"^(security|flow):", template, re.M), \
        "the template ships `security:` and `flow:` commented out, never active"
    assert any(re.match(r"#\s*security:", line) for line in lines), \
        "the config template has no commented `security:` block"
    for key in ("guarded_paths", "allow_secrets", "threat_model"):
        line = next((l for l in lines if key in l and l.lstrip().startswith("#")), "")
        assert line, f"the template's `security:` block has no commented `{key}`"
        assert re.match(rf"#\s*{key}:\s*\S+\s+#", line), \
            f"the commented `{key}` line carries no one-line explanation"
    flow_secure = next((l for l in lines if re.match(r"#\s*flow: secure\b", l)), "")
    assert flow_secure, "the config template has no commented `flow: secure` line"
    assert re.match(r"#\s*flow: secure\s+#", flow_secure), \
        "the commented `flow: secure` line carries no one-line explanation"
    prose = [l for l in lines if re.match(r"# [A-Z]", l) and re.search(r"secur", l, re.I)]
    assert prose, "the template has no prose comment explaining the `security:` block"
    repo_config = (repo / ".factory/config.yaml").read_text().splitlines()
    for line in prose:
        assert line in repo_config, f".factory/config.yaml lacks the template's comment {line!r}"

    # ------------------------------------------------- the factory-ops skill, shipped and here
    skill = (PACKAGE / "templates/skills/factory-ops/SKILL.md").read_text()
    slines = skill.splitlines()
    assert any("secure" in line and ("--flow" in line or "flow:" in line) for line in slines), \
        "the factory-ops skill doesn't cover choosing the `secure` flow"
    assert any("secrets" in line and re.search(r"gate|fail", line, re.I) for line in slines), \
        "the factory-ops skill doesn't cover reading a failed `secrets` gate"
    assert any("guarded_paths" in line for line in slines), \
        "the factory-ops skill doesn't cover reading a failed `guarded_paths` gate"
    assert any("security" in line.lower() and re.search(r"APPROVE|CHANGES|threshold", line)
               for line in slines), \
        "the factory-ops skill doesn't cover reading a security review's outcome"
    assert "guarded_paths" in (repo / ".claude/skills/factory-ops/SKILL.md").read_text(), \
        ".claude/skills/factory-ops/SKILL.md is not the updated factory-ops template"


# The tag gate (tag-gate-t05): the docs describe what t01…t04 shipped — the README's `Run the tag
# gate` walk-through (a local run, a GitHub run and the order a release is tagged in), the
# reference's `factory tag-gate` row, the architecture's `## The tag gate` section, the factory-ops
# skill's answers in its template and installed copy, and NEXT.md's item 31.


# The steps `factory tag-gate` puts the notes project through, in the order the gate runs them.
TAG_GATE_STEPS = ("sync", "run", "land", "promote")


def test_docs_describe_the_tag_gate():
    """The tag gate is documented where its operator looks for it: the README's `Run the tag gate`
    section says what the gate does — the notes project and its three tasks taken through
    `factory sync`, `factory run`, `factory land` and `factory promote`, the promotion merge and the
    hidden checks — what a run needs — the configured models' key (OPENROUTER_API_KEY here), bwrap
    and node — the $10 default cap with `--max-cost` and `--dry-run`, and where the summary and the
    logs are written; the same section covers GitHub: every push to main runs the gate, `gh workflow
    run tag-gate.yml --ref dev`, optionally with `-f max_cost=…`, starts it by hand, the job summary
    and the `tag-gate` artifact show the result, a release merges the promotion PR first, waits for
    `tag gate` on main's head, then tags that commit and pushes the tag, and re-runs the release
    workflow when the tag was pushed before the gate passed, with one sentence on how the live smoke
    differs; the reference's Commands table lists `factory tag-gate` with its flags; the
    architecture's `## The tag gate` section describes the run directory, the stand-in, the steps,
    the budget and timeout, the pass rule and the release check; the factory-ops skill, shipped as a
    template and copied into this repository, where it stays identical, answers how to run the gate
    and what to do about a failed gate or a release that waits for one; and NEXT.md marks item 31
    done."""
    repo = PACKAGE.parent

    # ------------------------------------------------------------------------- README.md
    run_gate = _section((repo / "README.md").read_text(), "## Run the tag gate")

    # What the gate does: the notes project, its three tasks, the factory steps, the promotion
    # merge and the hidden checks.
    assert re.search(r"\bnotes\b", run_gate), "`Run the tag gate` doesn't name the notes project"
    assert re.search(r"three[^\n]{0,20}(?:tasks?|contracts?)|3 tasks", run_gate, re.I), \
        "`Run the tag gate` doesn't say the notes project has three tasks"
    for step in TAG_GATE_STEPS:
        assert re.search(rf"factory {step}\b|`{step}`", run_gate), \
            f"`Run the tag gate` doesn't list the gate's `{step}` step"
    assert re.search(r"promotion", run_gate, re.I) and re.search(r"merg", run_gate, re.I), \
        "`Run the tag gate` doesn't say the gate merges the promotion PR"
    assert re.search(r"hidden (checks?|commands?)", run_gate, re.I), \
        "`Run the tag gate` doesn't say the gate runs hidden checks"

    # What a run needs: the configured models' key, OPENROUTER_API_KEY on this repository, bwrap
    # and node.
    assert re.search(r"configured models.{0,120}keys?|keys?.{0,120}configured models", run_gate, re.I), \
        "`Run the tag gate` doesn't say the gate needs the configured models' key"
    assert "OPENROUTER_API_KEY" in run_gate, \
        "`Run the tag gate` doesn't name OPENROUTER_API_KEY as this repository's key"
    assert re.search(r"bwrap|bubblewrap", run_gate, re.I), \
        "`Run the tag gate` doesn't say the gate needs bwrap"
    assert re.search(r"\bnode\b", run_gate), "`Run the tag gate` doesn't say the gate needs node"

    # The command, the cost and where the summary and logs are written.
    assert "factory tag-gate" in run_gate, "`Run the tag gate` doesn't give the command to run"
    assert re.search(r"\$10", run_gate), "`Run the tag gate` doesn't give the $10 default cap"
    assert "--max-cost" in run_gate and "--dry-run" in run_gate, \
        "`Run the tag gate` doesn't cover --max-cost and --dry-run"
    assert re.search(r"summary\.(md|json)|summary[^\n]{0,40}\blogs\b", run_gate, re.I), \
        "`Run the tag gate` doesn't say where the summary is written"
    assert re.search(r"\blogs\b", run_gate, re.I), \
        "`Run the tag gate` doesn't say where the logs are written"
    assert re.search(r"run directory|--out|FACTORY_HOME", run_gate, re.I), \
        "`Run the tag gate` doesn't say the gate writes into a run directory"

    # On GitHub: every push to main runs the gate, and a hand run starts it on any branch.
    assert re.search(r"every push.{0,80}main", run_gate), \
        "`Run the tag gate` doesn't say the gate runs on every push to main"
    assert re.search(r"gh workflow run tag-gate\.yml --ref dev", run_gate), \
        "`Run the tag gate` doesn't give `gh workflow run tag-gate.yml --ref dev`"
    assert re.search(r"-f max_cost=", run_gate), \
        "`Run the tag gate` doesn't cover the workflow's max_cost input"
    assert re.search(r"job summary", run_gate, re.I), \
        "`Run the tag gate` doesn't say the job summary shows the result"
    assert re.search(r"tag-gate.{0,40}artifact|artifact.{0,40}tag-gate", run_gate, re.I), \
        "`Run the tag gate` doesn't say the `tag-gate` artifact shows the result"

    # A release: the promotion merge first, then `tag gate` on main's head, then the tag, and a
    # re-run when the tag was pushed before the gate passed.
    assert re.search(r"promotion PR", run_gate), \
        "`Run the tag gate` doesn't say to merge the promotion PR first"
    assert re.search(r"`tag gate`", run_gate), \
        "`Run the tag gate` doesn't name the `tag gate` check a release waits for"
    assert re.search(r"main.s head|head of `?main|that commit", run_gate), \
        "`Run the tag gate` doesn't say `tag gate` must pass on main's head"
    assert re.search(r"git tag|tag (that|the) commit", run_gate, re.I), \
        "`Run the tag gate` doesn't say to tag the commit the gate passed on"
    assert re.search(r"git push|push (the|its|that) tag", run_gate, re.I), \
        "`Run the tag gate` doesn't say to push the tag"
    assert re.search(r"re-?run.{0,60}release|release.{0,60}re-?run", run_gate, re.I), \
        "`Run the tag gate` doesn't say to re-run the release workflow when the tag came first"

    # One sentence on how the live smoke differs: it is started by hand, runs bench cases that build
    # one small thing, and never lands or promotes.
    smoke = [line for line in run_gate.splitlines() if re.search(r"live[ -]smoke", line, re.I)]
    assert smoke, "`Run the tag gate` doesn't mention the live smoke"
    assert any(re.search(r"differ|unlike|rather than|instead of|manual|by hand|workflow_dispatch|bench"
                         r"|one (?:function|case|small)|never lands|doesn.t land|hand-?built"
                         r"|only when someone", line, re.I)
               for line in smoke), \
        "`Run the tag gate` doesn't say how the live smoke differs from the tag gate"

    # ------------------------------------------------------------------ docs/reference.md
    ref = _doc("reference.md")
    commands = _table(_section(ref, "## Commands"))
    row = next((r for r in commands if r.startswith("| `factory tag-gate")), None)
    assert row, "the Commands table has no `factory tag-gate` row"
    for flag in ("--max-cost", "--out", "--model", "--timeout", "--dry-run", "--no-sandbox"):
        assert flag in row, f"`factory tag-gate` is documented without its {flag} flag"
    assert "notes" in row, "`factory tag-gate` is documented without saying what it builds"

    # -------------------------------------------------------------- docs/architecture.md
    arch_gate = _section(_doc("architecture.md"), "## The tag gate")

    # What it builds: the notes project and its three tasks, with the configured models really
    # called, and the run directory it all happens in.
    assert re.search(r"\bnotes\b", arch_gate) \
        and re.search(r"three[^\n]{0,20}(?:tasks?|contracts?)|3 tasks", arch_gate, re.I), \
        "`The tag gate` doesn't describe the notes project and its three tasks"
    assert re.search(r"real models|configured models|real lander", arch_gate, re.I), \
        "`The tag gate` doesn't say the gate runs the configured models"
    assert re.search(r"run directory", arch_gate, re.I), \
        "`The tag gate` doesn't describe the run directory"
    assert re.search(r"FACTORY_HOME|tag-gate/", arch_gate) and "--out" in arch_gate, \
        "`The tag gate` doesn't give the run directory's default or the flag that overrides it"

    # The stand-in: a local `gh` that answers the factory's GitHub calls.
    assert re.search(r"stand-?in", arch_gate, re.I), \
        "`The tag gate` doesn't describe the stand-in"
    assert re.search(r"\bgh\b|GitHub", arch_gate), \
        "`The tag gate` doesn't tie the stand-in to the gh calls it answers"

    # The steps: sync, run, land, promote, the promotion merge and the hidden checks.
    for step in TAG_GATE_STEPS:
        assert re.search(rf"factory {step}\b|`{step}`", arch_gate), \
            f"`The tag gate` doesn't list the gate's `{step}` step"
    assert re.search(r"promotion", arch_gate, re.I) and re.search(r"merg", arch_gate, re.I), \
        "`The tag gate` doesn't say the gate merges the promotion PR"
    assert re.search(r"hidden (checks?|commands?)", arch_gate, re.I), \
        "`The tag gate` doesn't say the gate runs hidden checks"

    # The budget and the timeout, and what a run that hits one ends with.
    assert re.search(r"\$10", arch_gate) and "--max-cost" in arch_gate, \
        "`The tag gate` doesn't give the $10 default cap and --max-cost"
    assert "--timeout" in arch_gate, "`The tag gate` doesn't give --timeout"
    assert re.search(r"--timeout.{0,80}90|90.{0,20}min", arch_gate), \
        "`The tag gate` doesn't give the timeout's default"
    assert re.search(r"over_?budget", arch_gate), \
        "`The tag gate` doesn't say a run past the cap ends over_budget"
    assert re.search(r"timed_?out", arch_gate), \
        "`The tag gate` doesn't say a run past the timeout ends timed_out"

    # The pass rule, and what a failure leaves to read.
    assert re.search(r"only (?:passes?|when)|pass(?:es)? only|passes when", arch_gate, re.I), \
        "`The tag gate` doesn't give its pass rule"
    assert re.search(r"summary", arch_gate, re.I), \
        "`The tag gate` doesn't point at the summary a failure leaves"
    assert re.search(r"failed step|failing step|the step that failed", arch_gate, re.I), \
        "`The tag gate` doesn't say a failure names its failed step"

    # The release check: a tag publishes only when its commit has a passing `tag gate` run.
    assert re.search(r"`tag gate`", arch_gate), \
        "`The tag gate` doesn't name the `tag gate` check"
    assert re.search(r"(?:publish|releas)[\w'`-]{0,10}[\s\S]{0,200}`tag gate`"
                     r"|`tag gate`[\s\S]{0,200}(?:publish|releas)[\w'`-]{0,10}", arch_gate, re.I), \
        "`The tag gate` doesn't say a tag publishes only after `tag gate` passed on its commit"

    # ------------------------------------- the factory-ops skill, shipped and installed here
    skill = (PACKAGE / "templates/skills/factory-ops/SKILL.md").read_text()
    assert (repo / ".claude/skills/factory-ops/SKILL.md").read_text() == skill, \
        ".claude/skills/factory-ops/SKILL.md is not the shipped factory-ops template"
    requests = _table(_section(skill, "## Requests and answers"))
    gate_rows = [r for r in requests if re.search(r"tag.gate", r, re.I)]
    assert gate_rows, "the factory-ops skill has no request row for the tag gate"
    assert any(re.search(r"factory tag-gate|gh workflow run tag-gate", r) for r in gate_rows), \
        "no request row answers with the command that runs the tag gate"
    problems = [r for r in gate_rows
                if re.search(r"fail(?:ed|ing|s)?|\bred\b|hasn.t passed|not (?:yet )?passed"
                              r"|\bwait", r, re.I)]
    assert problems, \
        "no request row for a failed tag gate or a release that waits for one"
    assert any(re.search(r"summary|logs?|rerun|re-run|again", r, re.I) for r in problems), \
        "the tag gate problem row doesn't say how to read the failure or what to do next"

    # -------------------------------------------------------------------------- NEXT.md
    nxt = (repo / "NEXT.md").read_text()
    item_rows = [line for line in nxt.splitlines()
                 if line.startswith("|") and ("checks a release end to end" in line
                                               or re.match(r"\| (?:✓ \| )?31[. |]", line))]
    assert item_rows, "NEXT.md's table has no item 31 row (nothing checks a release end to end)"
    assert item_rows[0].startswith("| ✓ |"), "NEXT.md's item 31 isn't marked done in its table"
    assert "architecture.md#the-tag-gate" in item_rows[0], \
        "the done item doesn't link docs/architecture.md#the-tag-gate"
    item = _section(nxt, "## 31. Nothing checks a release end to end with real models")
    assert "**Done.**" in item or "Done:" in item, \
        "NEXT.md's item 31 section doesn't say it is done"
    assert "architecture.md#the-tag-gate" in item, \
        "NEXT.md's item 31 section doesn't link docs/architecture.md#the-tag-gate"

    # ------------------------------------------------------------------ the session log
    assert sorted((repo / "docs/sessions").glob("*-tag-gate-t05.md")), \
        "docs/sessions/ has no entry for this task (docs/sessions/<today>-tag-gate-t05.md)"


# The web tools (web-tools-t05): the docs describe what t01…t04 shipped — the architecture's agent
# tools table and `### Web access` section, the reference's `web` configuration with its engines and
# the `web` and `shell` step keys, `{root}` in `dependency_sources`, the SearXNG setup and its
# troubleshooting rows, NEXT.md's item 22, the config template's commented `web:` block, the
# factory-ops skill, and this task's session log entry.


def test_the_docs_describe_the_web_tools():
    """The factory's own docs describe the web tools. docs/architecture.md's agent tools table gains
    `web_fetch` and `web_search` on plan, test and build steps and the read-only shell on plan
    steps; its `### Web access` section explains that the factory, not the sandbox, makes the
    requests, and lists the refusals (private addresses, the repository's remote, allow and block,
    content types, sizes and limits), the untrusted framing, the web rules and the transcript
    events, while the Sandbox section still says the sandbox has no network unless `--network`.
    docs/reference.md's configuration table has `web` with each key and engine, its flows
    documentation covers the step keys `web` and `shell`, `dependency_sources` documents `{root}`
    and globs, a SearXNG setup section gives the container command and the settings that enable
    the JSON format, and troubleshooting has a row for a refused fetch, a missing search key, an
    unreachable SearXNG and a hit search or fetch limit. NEXT.md marks item 22 done, linking to
    docs/architecture.md#web-access."""
    repo = PACKAGE.parent

    # ------------------------------------------- docs/architecture.md: the agent tools table
    # `web_fetch` and `web_search` arrive with the steps that may have them; the read-only shell
    # with the plan steps that may have it.
    rows = [line for line in _doc("architecture.md").splitlines() if line.startswith("|")]
    for tool in ("web_fetch", "web_search"):
        named = [r for r in rows if tool in r]
        assert named, f"the agent tools table has no `{tool}`"
        for step in ("plan", "test", "build"):
            assert any(step in r for r in named), f"no `{tool}` row says a {step} step may have it"
    shells = [r for r in rows if "shell" in r and re.search(r"read-?only", r, re.I)]
    assert shells, "the agent tools table has no read-only shell"
    assert any("plan" in r for r in shells), "no read-only shell row says a plan step may have it"

    # ------------------------------------------------ docs/architecture.md: `### Web access`
    web = _section(_doc("architecture.md"), "### Web access")
    assert re.search(r"factory[\s\S]{0,300}(?:not|never)[\s\S]{0,40}sandbox"
                     r"|(?:not|never)[\s\S]{0,40}sandbox[\s\S]{0,300}factory"
                     r"|sandbox[^\n]{0,60}(?:offline|no network|never makes|doesn.t make)", web, re.I), \
        "`### Web access` doesn't say the factory, not the sandbox, makes the requests"
    for what, pattern in (
        ("private addresses", r"private|loopback|link-local|non-public"),
        ("the repository's own remote", r"remote"),
        ("the `web.allow` list", r"allow"),
        ("the `web.block` list", r"block"),
        ("content types", r"content[- ]types?|binary"),
        ("the byte cap", r"bytes"),
        ("the page cap", r"characters"),
        ("the per-run limits", r"max_fetches|max_searches|(?:fetch|search) limits?|per-run limits?"),
        ("the redirect cap", r"redirect"),
    ):
        assert re.search(pattern, web, re.I), f"`### Web access` doesn't cover the refusals: {what}"
    assert re.search(r"untrusted web content", web, re.I), \
        "`### Web access` doesn't give the untrusted framing's wrapper"
    assert re.search(r"end of web content", web, re.I), \
        "`### Web access` doesn't close the untrusted framing"
    assert re.search(r"web rules", web, re.I), "`### Web access` doesn't cover the web rules"
    assert re.search(r"never instructions|data, never|as data|not instructions", web, re.I), \
        "`### Web access` doesn't give the rule that web content is data, never instructions"
    assert re.search(r"task.s solution", web, re.I), \
        "`### Web access` doesn't give the rule against looking for this task's solution"
    assert re.search(r"transcript", web, re.I) and re.search(r"events?", web, re.I), \
        "`### Web access` doesn't cover the transcript events"
    assert re.search(r"`?web`? events?|events? of type|type `?web`?", web, re.I), \
        "`### Web access` doesn't name the `web` transcript event type"

    # The isolation section still says it, whatever the web tools do elsewhere.
    sandbox = _section(_doc("architecture.md"), "## Sandbox")
    assert re.search(r"[Nn]o network", sandbox), \
        "the Sandbox section no longer says the sandbox has no network by default"
    assert "--network" in sandbox, "the Sandbox section doesn't name `--network`"

    # ------------------------------------------- docs/reference.md: the `web` configuration
    ref = _doc("reference.md")
    configure = _section(ref, "## Configure a project")
    table = _table(configure)
    web_rows = [r for r in table if r.startswith("| `web")]
    assert web_rows, "the configuration table has no `web` row"
    web_doc = " ".join(web_rows)
    for key in ("allow", "block", "max_fetches", "max_searches", "search"):
        assert key in web_doc, f"the `web` configuration doesn't document `{key}`"
    for engine in ("searxng", "brave", "exa", "tavily"):
        assert engine in web_doc, f"the `web` configuration doesn't list the `{engine}` engine"

    # ------------------------------------------------- docs/reference.md: the step keys
    lines = configure.splitlines()
    web_keys = [l for l in lines if re.search(r"`web`|web: true", l)]
    assert web_keys, "the flows documentation doesn't name the `web` step key"
    assert any(re.search(r"plan", l) and re.search(r"test", l) and re.search(r"build", l)
               for l in web_keys), \
        "the `web` step key isn't documented on plan, test and build steps"
    assert any(re.search(r"web_fetch|web_search|Web access", l) for l in web_keys), \
        "the `web` step key isn't tied to the web tools or the architecture's Web access section"
    shell_keys = [l for l in lines if re.search(r"`shell`|shell: readonly", l)]
    assert shell_keys, "the flows documentation doesn't name the `shell` step key"
    assert any("readonly" in l and "plan" in l for l in shell_keys), \
        "the `shell` step key isn't documented as `readonly` on a plan step"
    flows_row = _row(table, "flows")
    for key in ("`web`", "`shell`"):
        assert key in flows_row, f"the `flows` row doesn't list the {key} step key"

    # ---------------------------------------- docs/reference.md: `dependency_sources` again
    dependency = _row(table, "dependency_sources")
    assert "{root}" in dependency, "the `dependency_sources` row doesn't document `{root}`"
    assert re.search(r"globs?|\*", dependency), "the `dependency_sources` row doesn't document globs"

    # ---------------------------------------------------- docs/reference.md: SearXNG setup
    headings = [h for h in re.findall(r"^#{2,4} .+$", ref, re.M) if re.search(r"searxng", h, re.I)]
    assert headings, "reference.md has no SearXNG setup section"
    searxng = "\n\n".join(_section(ref, h) for h in headings)
    assert re.search(r"docker run", searxng, re.I), \
        "the SearXNG section doesn't give the container command"
    assert re.search(r"settings", searxng, re.I), \
        "the SearXNG section doesn't name the settings that enable the JSON format"
    assert re.search(r"formats", searxng, re.I) and re.search(r"json", searxng, re.I), \
        "the SearXNG section doesn't give the settings that enable the JSON format"

    # ---------------------------------------------- docs/reference.md: troubleshooting rows
    trouble = _table(_section(ref, "## Troubleshooting"))
    assert any(re.search(r"refus", r, re.I)
               and re.search(r"web_fetch|web fetch|private|non-public|remote|allow list"
                             r"|block list|content type", r, re.I)
               for r in trouble), \
        "Troubleshooting has no row for a refused fetch"
    assert any(re.search(r"web search uses|_API_KEY", r) for r in trouble), \
        "Troubleshooting has no row for a missing search key"
    assert any(re.search(r"searxng", r, re.I)
               and re.search(r"answer|unreachable|running|reach", r, re.I) for r in trouble), \
        "Troubleshooting has no row for an unreachable SearXNG"
    assert any(re.search(r"fetch limit|search limit|max_fetches|max_searches", r) for r in trouble), \
        "Troubleshooting has no row for a hit search or fetch limit"

    # ------------------------------------------------------------------------- NEXT.md
    nxt = (repo / "NEXT.md").read_text()
    item_rows = [line for line in nxt.splitlines()
                 if line.startswith("|") and ("look anything up" in line
                                               or re.match(r"\| (?:✓ \| )?22[. |]", line))]
    assert item_rows, "NEXT.md's table has no item 22 row (agents can't look anything up)"
    assert item_rows[0].startswith("| ✓ |"), "NEXT.md's item 22 isn't marked done in its table"
    assert "architecture.md#web-access" in item_rows[0], \
        "the done item doesn't link docs/architecture.md#web-access"
    item = _section(nxt, "## 22. Agents can't look anything up")
    assert "**Done.**" in item or "Done:" in item, \
        "NEXT.md's item 22 section doesn't say it is done"
    assert "architecture.md#web-access" in item, \
        "NEXT.md's item 22 section doesn't link docs/architecture.md#web-access"

    # ------------------------------------------------------------------ the session log
    assert sorted((repo / "docs/sessions").glob("*-web-tools-t05.md")), \
        "docs/sessions/ has no entry for this task (docs/sessions/<today>-web-tools-t05.md)"


def test_the_config_template_documents_web_access():
    """`factory init` ships the `web:` block commented out, so a fresh repository keeps today's
    offline behaviour: a prose comment explains it, and every `web` key has its own commented
    example with a one-line explanation. This repository's .factory/config.yaml keeps the
    template's comment lines."""
    repo = PACKAGE.parent
    template = (PACKAGE / "templates" / "config.yaml").read_text()
    lines = template.splitlines()
    assert not re.search(r"^web:", template, re.M), \
        "the template ships `web:` commented out, never active"
    assert any(re.match(r"#\s*web:", line) for line in lines), \
        "the config template has no commented `web:` example"
    for key in ("allow", "block", "max_fetches", "max_searches", "search"):
        line = next((l for l in lines if re.match(rf"#\s*{key}:", l)), "")
        assert line, f"the template's `web:` block has no commented `{key}`"
        assert re.search(rf"#\s*{key}:[^#]*#\s+\S", line), \
            f"the commented `{key}` line carries no one-line explanation"
    prose = [l for l in lines if re.match(r"# [A-Z]", l) and re.search(r"web", l, re.I)]
    assert prose, "the template has no prose comment explaining the `web:` block"
    repo_config = (repo / ".factory/config.yaml").read_text().splitlines()
    for line in prose:
        assert line in repo_config, f".factory/config.yaml lacks the template's comment {line!r}"


def test_the_factory_ops_skill_covers_web_access():
    """The factory-ops skill answers the operator's two web questions: how to turn web on for a
    flow, and how to read a task's web requests. The changed template is installed at
    .claude/skills/factory-ops/ too."""
    repo = PACKAGE.parent
    skill = (PACKAGE / "templates/skills/factory-ops/SKILL.md").read_text()
    slines = skill.splitlines()
    assert any(re.search(r"web: true|`web`", l) and re.search(r"flows?|steps?", l, re.I)
               for l in slines), \
        "the factory-ops skill doesn't cover turning web on for a flow"
    assert any(re.search(r"web", l, re.I)
               and re.search(r"transcript|`factory show`|`factory trace`|requests?", l, re.I)
               for l in slines), \
        "the factory-ops skill doesn't cover reading a task's web requests"
    assert (repo / ".claude/skills/factory-ops/SKILL.md").read_text() == skill, \
        ".claude/skills/factory-ops/SKILL.md is not the shipped factory-ops template"


# The knowledge crew (wiki-t07): the factory's own docs describe the shipped wiki — architecture's
# `## The knowledge crew` section with the three layers, the crew, the check, the standing PR, the
# reading and the `wiki_untouched` gate, reference's configuration, commands, page format and
# troubleshooting rows, README's state paths, NEXT.md's item 4, the factory-ops skill, the agents
# section, and this task's session log entry.


def test_the_docs_describe_the_knowledge_crew():
    """The factory's own docs describe the knowledge crew. docs/architecture.md gains a
    `## The knowledge crew` section covering the three layers (sources, the wiki, the schema), the
    ingester, the linter and the wiki reviewer, the wiki check, the standing PR, how task agents
    read the wiki (from the base commit, the index and their role page) and the `wiki_untouched`
    gate; its Components and Roles mention the crew; its Known limitations say the wiki lags the
    code until a lint runs and the standing PR merges, and that the injected pages cost tokens on
    every step. NEXT.md marks item 4 done through the knowledge crew, linking
    docs/architecture.md#the-knowledge-crew."""
    repo = PACKAGE.parent

    # ------------------------------------------------------- `## The knowledge crew`
    crew = _section(_doc("architecture.md"), "## The knowledge crew")
    assert re.search(r"layers?", crew, re.I), \
        "`## The knowledge crew` doesn't describe the three layers"
    for layer in ("sources", "wiki", "schema"):
        assert re.search(rf"\b{layer}\b", crew, re.I), \
            f"`## The knowledge crew` doesn't describe the {layer} layer"
    for member in ("ingester", "linter"):
        assert re.search(rf"\b{member}\b", crew), \
            f"`## The knowledge crew` doesn't name the {member}"
    assert re.search(r"wiki reviewer|wiki[-_]review", crew), \
        "`## The knowledge crew` doesn't name the wiki reviewer"
    assert any(re.search(r"check", l, re.I) and re.search(r"wiki|page", l, re.I)
               for l in crew.splitlines()), \
        "`## The knowledge crew` doesn't cover the wiki check"
    assert re.search(r"standing PR", crew, re.I), \
        "`## The knowledge crew` doesn't cover the standing PR"
    assert re.search(r"task agents?|agents? read", crew, re.I), \
        "`## The knowledge crew` doesn't say how task agents read the wiki"
    assert re.search(r"base commit|base.s SHA", crew, re.I), \
        "`## The knowledge crew` doesn't say the pages agents read come from the base commit"
    assert re.search(r"index", crew, re.I), \
        "`## The knowledge crew` doesn't say agents read the index"
    assert re.search(r"role pages?|roles/", crew, re.I), \
        "`## The knowledge crew` doesn't say agents read their role page"
    assert "wiki_untouched" in crew, \
        "`## The knowledge crew` doesn't cover the `wiki_untouched` gate"

    # ------------------------------------- Components and Roles mention the crew too
    components = _section(_doc("architecture.md"), "## Components")
    assert re.search(r"wiki", components, re.I), \
        "the Components section doesn't mention the wiki"
    roles = _section(_doc("architecture.md"), "### Roles")
    for member in ("ingester", "linter"):
        assert re.search(rf"\b{member}\b", roles), \
            f"the Roles section doesn't mention the {member}"
    assert re.search(r"wiki reviewer|wiki[-_]review", roles), \
        "the Roles section doesn't mention the wiki reviewer"

    # ----------------------------------------------------------- Known limitations
    known = _section(_doc("architecture.md"), "## Known limitations and next steps")
    wiki_limits = [l for l in known.splitlines() if re.search(r"wiki|crew", l, re.I)]
    assert wiki_limits, "Known limitations says nothing about the wiki"
    assert any(re.search(r"lag|behind|stale", l, re.I) and re.search(r"lint", l, re.I)
               and re.search(r"standing", l, re.I) and re.search(r"merge", l, re.I)
               for l in wiki_limits), \
        "Known limitations doesn't say the wiki lags the code until a lint runs and the standing PR merges"
    assert any(re.search(r"token", l, re.I) and re.search(r"step", l, re.I)
               and re.search(r"page|wiki|inject", l, re.I) for l in wiki_limits), \
        "Known limitations doesn't say the injected pages cost tokens on every step"

    # ------------------------------------------------------------------------- NEXT.md
    nxt = (repo / "NEXT.md").read_text()
    item_rows = [line for line in nxt.splitlines()
                 if line.startswith("|") and re.match(r"\| (?:✓ \| )?4[. |]", line)
                 and "feedback" in line]
    assert item_rows, "NEXT.md's table has no item 4 row (learn from feedback)"
    assert item_rows[0].startswith("| ✓ |"), "NEXT.md's item 4 isn't marked done in its table"
    assert "architecture.md#the-knowledge-crew" in item_rows[0], \
        "the done item doesn't link docs/architecture.md#the-knowledge-crew"
    item = _section(nxt, "## 4. Learn from feedback")
    assert re.search(r"\b[Dd]one\b|shipped|landed", item), \
        "NEXT.md's item 4 section doesn't say it is done"
    assert "architecture.md#the-knowledge-crew" in item, \
        "NEXT.md's item 4 section doesn't link docs/architecture.md#the-knowledge-crew"

    # ------------------------------------------------------------------ the session log
    assert sorted((repo / "docs/sessions").glob("*-wiki-t07.md")), \
        "docs/sessions/ has no entry for this task (docs/sessions/<today>-wiki-t07.md)"


def test_reference_documents_the_wiki():
    """docs/reference.md documents the wiki: the `wiki` configuration key, `factory init --wiki`,
    the `factory wiki check`, `ingest`, `lint` and `status` commands with every flag, the page
    format and its caps, the `ingest`, `lint` and `wiki_review` keys for `models` and `max_steps`,
    `factory prompt` for the crew's roles, the `wiki_untouched` gate, and troubleshooting for a
    refused or rejected ingest, a rebase conflict on the standing branch and a task that fails
    `wiki_untouched`. README.md's `Where things live` lists the crew's worktree, transcripts
    and log."""
    repo = PACKAGE.parent
    ref = _doc("reference.md")

    # ------------------------------------------ the `wiki` key, and `factory init --wiki`
    configure = _section(ref, "## Configure a project")
    table = _table(configure)
    _row(table, "wiki")                                    # the knowledge crew's directory
    init = _section(ref, "## `factory init`")
    assert "--wiki" in init, "the `factory init` section doesn't document `--wiki`"
    assert any(l.startswith("| `factory init") and "--wiki" in l for l in ref.splitlines()), \
        "the Commands table's `factory init` row doesn't list `--wiki`"

    # --------------------------------------------- the wiki commands, with every flag
    def documented(command, flags):
        rows = [l for l in ref.splitlines() if f"`{command}" in l]
        assert rows, f"reference.md doesn't document `{command}`"
        for flag in flags:
            assert flag in rows[0], f"`{command}` documentation doesn't cover {flag}"

    documented("factory wiki check", ["--ref"])
    documented("factory wiki ingest", ["--base", "--model", "--limit", "--no-pr"])
    documented("factory wiki lint", ["--base", "--model", "--no-pr", "--max-pages"])
    documented("factory wiki status", [])

    # ------------------------------------------------ the page format and its caps
    wiki_lines = [l for l in ref.splitlines() if re.search(r"wiki|page", l, re.I)]
    assert any(re.search(r"front[ -]?matter", l, re.I) for l in wiki_lines), \
        "reference.md doesn't document the page's frontmatter"
    for key in ("title", "kind", "sources", "verified"):
        assert any(re.search(rf"\b{key}\b", l) for l in wiki_lines), \
            f"the documented page format doesn't cover the `{key}` frontmatter key"
    for cap, what in ((r"8[,.]?000", "index"), (r"3[,.]?000", "role page"),
                      (r"20[,.]?000", "page")):
        assert any(re.search(cap, l) and re.search(what, l, re.I) for l in wiki_lines), \
            f"the documented caps don't give the {what} cap"

    # ------------------------- the crew's `models` and `max_steps` keys, and `factory prompt`
    for key in ("models", "max_steps"):
        row = _row(table, key)
        for role in ("ingest", "lint", "wiki_review"):
            assert role in row, f"the `{key}` row doesn't document the crew's `{role}` key"
    for role in ("ingest", "lint", "wiki_review"):
        assert any("prompt" in l and role in l for l in ref.splitlines()), \
            f"reference.md doesn't document `factory prompt` for the crew's `{role}` role"

    # ------------------------------------------------------------- the gate list
    gate_lines = [l for l in ref.splitlines() if "wiki_untouched" in l]
    assert gate_lines, "reference.md never names the `wiki_untouched` gate"
    assert any(re.search(r"gate", l, re.I) for l in gate_lines), \
        "the `wiki_untouched` mention isn't documented as a gate"

    # ----------------------------------------------------------------- troubleshooting
    trouble = _table(_section(ref, "## Troubleshooting"))
    assert any(re.search(r"refus|reject", r, re.I) and re.search(r"ingest", r, re.I)
               and re.search(r"wiki", r, re.I) for r in trouble), \
        "Troubleshooting has no row for a refused or rejected ingest"
    assert any(re.search(r"conflict", r, re.I)
               and re.search(r"rebas|standing|factory-wiki", r, re.I) for r in trouble), \
        "Troubleshooting has no row for a rebase conflict on the standing branch"
    assert any("wiki_untouched" in r for r in trouble), \
        "Troubleshooting has no row for a task that fails the `wiki_untouched` gate"

    # ------------------------------------------------------------------ README.md
    where = _section((repo / "README.md").read_text(), "## Where things live")
    for path in ("worktrees/factory-wiki", "transcripts/wiki/", "logs/wiki.log"):
        assert path in where, f"README's Where things live doesn't list {path}"


def test_the_factory_ops_skill_and_agents_section_cover_the_wiki():
    """The factory-ops skill answers how to start and maintain the wiki — `factory init --wiki`,
    `factory wiki ingest`, `lint` and `status` — and how to review the standing PR, with SKILL.md
    naming the wiki commands where it lists them. The shipped agents section says the knowledge
    crew keeps the wiki and that task agents can't edit it. The changed skill is installed at
    .claude/skills/factory-ops/ (as test_this_repository_uses_the_factory_it_ships also requires)."""
    repo = PACKAGE.parent
    skill_dir = PACKAGE / "templates/skills/factory-ops"
    skill = (skill_dir / "SKILL.md").read_text()
    references = "\n".join(p.read_text() for p in sorted((skill_dir / "references").glob("*.md")))
    everything = skill + "\n" + references
    for command in ("init --wiki", "wiki ingest", "wiki lint", "wiki status"):
        assert command in everything, \
            f"the factory-ops skill doesn't cover `{command}`"
    assert re.search(r"wiki\s+lint", skill), \
        "the factory-ops SKILL.md doesn't name `factory wiki lint` where it lists commands"
    assert re.search(r"standing PR|factory-wiki", everything), \
        "the factory-ops skill doesn't cover the standing PR"
    assert any(re.search(r"standing", l, re.I)
               and re.search(r"review|read|inspect|check|diff|look", l, re.I)
               for l in everything.splitlines()), \
        "the factory-ops skill doesn't say how to review the standing PR"
    assert (repo / ".claude/skills/factory-ops/SKILL.md").read_text() == skill, \
        ".claude/skills/factory-ops/SKILL.md is not the shipped factory-ops template"

    section = (PACKAGE / "templates/agents-section.md").read_text()
    assert "knowledge crew" in section, \
        "the agents section doesn't mention the knowledge crew"
    crew_lines = [l for l in section.splitlines() if re.search(r"knowledge crew|wiki", l, re.I)]
    assert any(re.search(r"knowledge crew", l, re.I) and re.search(r"wiki", l, re.I)
               for l in crew_lines), \
        "the agents section doesn't say the knowledge crew keeps the wiki"
    assert any(re.search(r"task|agent", l, re.I)
               and re.search(r"never|don.t|cannot|can.t", l, re.I)
               and re.search(r"edit|write|touch", l, re.I) for l in crew_lines), \
        "the agents section doesn't say task agents can't edit the wiki"
