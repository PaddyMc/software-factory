"""Named agent flows: the `flow` and `flows` keys of .factory/config.yaml."""

import dataclasses
import re
from pathlib import Path

import pytest
import yaml
from langchain_core.messages import AIMessage

from factory import agents
from factory import config as C
from factory import flows as F
from factory import pipeline as P
from factory.cli import main
from factory.contracts import parse_text
from factory.tools import ToolLog
from conftest import plan_text
from fake_model import ScriptedModel

REPO = Path(__file__).resolve().parent.parent
TEMPLATE = Path(F.__file__).parent / "templates" / "config.yaml"

# The `default` and `strict` this repository's config and the template write out, step for step as
# the code built them in before every flow moved into the config.
WRITTEN_DEFAULT = F.Flow("default", (
    F.Step("plan", "plan"),
    F.Step("build", "build"),
    F.Step("review", "review"),
    F.Step("gates", "gates"),
    F.Step("verify", "verify"),
))
WRITTEN_STRICT = F.Flow("strict", (
    F.Step("test", "test", loop=("map", "trim", "nudge")),
    F.Step("build", "build", loop=("map", "trim", "nudge", "resume")),
    F.Step("gates", "gates"),
    F.Step("review", "review", prove=True, loop=("trim",)),
    F.Step("verify", "verify"),
))


def test_without_flows_the_fallback_is_build_then_review():
    """A config with no `flows:` gets exactly one flow, `flows.FALLBACK` — named `default`, a build
    step, a review step and the gates step after them — and a `C.Config()` made without a file has
    the same single flow. `flow:` may be unset or `default`; any other name is refused, listing
    `default`. flows.py has no DEFAULT or STRICT any more, `pipeline.Options` falls back to
    FALLBACK, and nothing in factory/ refers to a built-in default or strict flow."""
    cfg = C.parse({})
    assert cfg.flow == "default" and set(cfg.flows) == {"default"}
    assert cfg.flows["default"] == F.FALLBACK
    assert F.FALLBACK.name == "default"
    assert [(s.name, s.kind) for s in F.FALLBACK.steps] == \
        [("build", "build"), ("review", "review"), ("gates", "gates")]
    assert all(s.model is None and s.max_steps is None and not s.prove and s.candidates == 1
               for s in F.FALLBACK.steps)
    assert C.Config().flow == "default" and C.Config().flows == cfg.flows
    assert C.parse({"flow": "default"}).flow == "default"          # `flow:` may name the fallback
    with pytest.raises(C.ConfigError) as e:                       # any other name is refused
        C.parse({"flow": "strict"})
    assert "strict" in str(e.value) and "default" in str(e.value)

    assert not hasattr(F, "DEFAULT") and not hasattr(F, "STRICT")  # nothing is built in any more
    flow_field = next(f for f in dataclasses.fields(P.Options) if f.name == "flow")
    assert flow_field.default == F.FALLBACK
    for path in sorted(REPO.joinpath("factory").rglob("*.py")):
        assert not re.search(r"\.(?:DEFAULT|STRICT)\b", path.read_text()), \
            f"{path} still refers to a built-in default or strict flow"


def test_default_and_strict_are_ordinary_flow_names():
    """`default` and `strict` are ordinary flow names: a config may define them with any valid
    steps, change them or leave them out, and Config.flows holds exactly the configured flows. No
    flow name is refused for being built in, and a `flow:` naming an undefined flow is refused
    listing only the configured flows."""
    cfg = C.parse({"flow": "default", "flows": {
        "default": ["plan", "build", "review", "verify"],
        "strict": [{"kind": "build", "loop": ["trim"]}, "review"]}})
    assert [s.kind for s in cfg.flows["default"].steps] == \
        ["plan", "build", "review", "gates", "verify"]              # the config's default wins
    assert [s.kind for s in cfg.flows["strict"].steps] == ["build", "review", "gates"]
    assert cfg.flows["strict"].steps[0].loop == ("trim",)
    assert set(cfg.flows) == {"default", "strict"}                  # exactly the configured flows
    cfg = C.parse({"flow": "lean", "flows": {"lean": ["build", "review"]}})
    assert set(cfg.flows) == {"lean"}                               # both may be left out entirely
    assert "default" not in cfg.flows and "strict" not in cfg.flows
    cfg = C.parse({"flow": "fix", "flows": {"fix": ["build", "review"]}})   # no name is refused
    assert set(cfg.flows) == {"fix"}
    with pytest.raises(C.ConfigError) as e:
        C.parse({"flow": "default", "flows": {"lean": ["build", "review"]}})
    assert str(e.value) == "flow: unknown flow default (flows: lean)"


def test_flows_without_flow_are_refused():
    """A config that sets `flows:` must also set `flow:`: loading fails naming the `flow` key and
    listing the flows the config defines."""
    with pytest.raises(C.ConfigError) as e:
        C.parse({"flows": {"lean": ["build", "review"]}})
    assert "flow" in str(e.value) and "lean" in str(e.value)
    with pytest.raises(C.ConfigError) as e:
        C.parse({"flows": {"alpha": ["build", "review"], "beta": ["build", "review", "verify"]}})
    assert "flow" in str(e.value) and "alpha" in str(e.value) and "beta" in str(e.value)


def test_this_repository_writes_out_todays_default_and_strict():
    """This repository runs `flow: gates-first` and writes the `default` and `strict` the code used to
    build in under `flows:`, step for step, beside its gates-first and lean flows, so its bench
    baselines and `--flow default` / `--flow strict` don't change."""
    cfg = C.parse(yaml.safe_load((REPO / ".factory/config.yaml").read_text()))
    assert cfg.flow == "gates-first"
    assert set(cfg.flows) == {"default", "strict", "gates-first", "lean"}   # only what it configures
    assert cfg.flows["default"] == WRITTEN_DEFAULT
    assert cfg.flows["strict"] == WRITTEN_STRICT
    assert [s.kind for s in cfg.flows["gates-first"].steps] == \
        ["plan", "build", "gates", "review", "verify"]
    assert not any(s.prove for s in cfg.flows["gates-first"].steps)   # its builder writes the tests: a weak one counts
    assert [s.kind for s in cfg.flows["lean"].steps] == ["build", "review", "gates"]


def _uncomment_flows(text):
    """The template's flow lines, uncommented: every commented line naming `flow:` or `flows:`, and
    every commented entry indented under a `flows:` line, loses its `#`."""
    out, in_flows = [], False
    for line in text.splitlines():
        m = re.match(r"^(\s*)#\s?(.*)$", line)
        if m is None:                                               # not a comment: any open block ends
            in_flows = False
            out.append(line)
        elif m.group(2).startswith(("flow:", "flows:")):
            out.append(m.group(1) + m.group(2))
            in_flows = m.group(2).startswith("flows:")
        elif in_flows and re.match(r"\s*(?:-|[a-z][a-z0-9-]*:)", m.group(2)):   # an entry under a flows: line
            out.append(m.group(1) + m.group(2))
        else:
            in_flows = False
            out.append(line)
    return "\n".join(out) + "\n"


def test_the_template_flows_parse_when_uncommented():
    """The template keeps its flow lines commented, but says that without `flows:` the factory runs
    build, review and the gates, and that `flow:` is required once `flows:` is set, and offers
    `default` and `strict` written out: uncommented, they parse to the flows this repository runs."""
    text = TEMPLATE.read_text()
    assert not re.search(r"^flow:", text, re.M) and not re.search(r"^flows:", text, re.M)
    assert any(all(word in line for word in ("build", "review", "gates")) for line in text.splitlines()), \
        "the template doesn't say the fallback runs build, review and the gates"
    assert any("flow" in line and "flows" in line and "required" in line for line in text.splitlines()), \
        "the template doesn't say `flow:` is required once `flows:` is set"
    cfg = C.parse(yaml.safe_load(_uncomment_flows(text)))
    assert cfg.flows["default"] == WRITTEN_DEFAULT
    assert cfg.flows["strict"] == WRITTEN_STRICT


def _offered_flow(text, name):
    """The steps of one flow the template offers commented under `flows:`, in flow order — the list
    a project copies into its own `flows:`. Spelled out as entries or inline, with `#` lines or
    blank lines between the entries, and the template's prose comments ignored."""
    steps, inside = [], False
    for line in text.splitlines():
        m = re.match(r"^\s*#\s?(.*)$", line)                 # the template offers its flows commented
        body = (m.group(1) if m else "").strip()
        if re.match(rf"{re.escape(name)}:", body):           # the entry, maybe with its steps inline
            inside = True
            steps += re.findall(r"[a-z][a-z0-9-]*", body[len(name) + 1:].split("#")[0])
        elif not inside or not body:
            continue                                          # before the entry, or a `#` line inside it
        elif body.startswith("-"):
            steps.append(body[1:].strip())
        else:
            break                                             # the entry is over
    return steps


def test_the_template_offers_the_secure_flow(repo, monkeypatch, capsys):
    """The template offers a `secure` flow to copy into `flows:` — its `gates-first` flow with a
    security step: plan, build, gates, review, security, verify. Copied into a config's `flows:` it
    parses to those six steps, each named after its kind and taking its model and step limit from its
    kind; `flow: secure` and `factory run --flow secure` select it, and `factory config` prints it.
    Nothing is built in: no flow named secure exists unless a config defines one — not for a config
    without one, and not in this repository's own config."""
    text = TEMPLATE.read_text()
    assert all(line.lstrip().startswith("#") for line in text.splitlines() if "secure" in line), \
        "the template offers `secure` commented, to copy into a config's `flows:`"
    steps = _offered_flow(text, "secure")
    assert steps == ["plan", "build", "gates", "review", "security", "verify"], \
        "the template's `secure` flow: plan, build, gates, review, a security step and verify"

    # Copied into a config's `flows:` it parses to those six steps, each named after its kind and
    # taking its model and step limit from it.
    cfg = C.parse({"flow": "secure", "flows": {"secure": steps}})
    secure = cfg.flows["secure"]
    assert [s.kind for s in secure.steps] == steps
    assert [s.name for s in secure.steps] == [s.kind for s in secure.steps]
    assert all(s.model is None and s.max_steps is None for s in secure.steps), \
        "each step takes its model and step limit from its kind, not from the flow"
    cfg = C.parse({"flow": "secure", "flows": {"secure": steps},
                   "models": {"security": "openrouter:z-ai/glm-5.3"}, "max_steps": {"security": 45}})
    step = next(s for s in cfg.flows["secure"].steps if s.kind == "security")
    assert agents.step_model(REPO, step, cfg) == "openrouter:z-ai/glm-5.3"
    assert agents.step_limit(step, cfg, {}) == 45

    # `flow: secure` selects it, and so does the `--flow secure` override of any other `flow:`.
    cfg = C.parse({"flow": "secure", "flows": {"secure": steps}})
    secure = cfg.flows["secure"]
    assert cfg.flow == "secure"
    assert cfg.flow_for("demo") is secure and cfg.flow_for("demo", "secure") is secure

    # No flow named secure exists unless a config defines one.
    assert "secure" not in C.parse({}).flows and not hasattr(F, "SECURE")
    assert "secure" not in C.parse(yaml.safe_load((REPO / ".factory/config.yaml").read_text())).flows
    with pytest.raises(C.ConfigError, match="unknown flow secure"):
        C.parse({"flow": "watched", "flows": {"watched": ["build", "review"]}}).flow_for("demo", "secure")

    # `factory config` prints the flow the config selects.
    (repo / ".factory/config.yaml").write_text(
        "flow: secure\nsecurity: {}\nflows:\n  secure:\n" +
        "".join(f"    - {s}\n" for s in steps))
    monkeypatch.chdir(repo)
    assert main(["config"]) == 0
    out = capsys.readouterr().out
    assert "flow: secure" in out and "secure:" in out and "kind: security" in out


def test_a_flow_is_a_list_of_steps_with_kinds_models_and_step_limits():
    cfg = C.parse({"flow": "careful", "flows": {"careful": [
        "plan", "build",
        {"name": "second-review", "kind": "review", "model": "anthropic:claude-opus-5-5", "max_steps": 30},
        "verify",
    ]}})
    flow = cfg.flows["careful"]
    assert flow.name == "careful"                                        # the gates step is inserted (see below)
    assert [s.name for s in flow.steps] == ["plan", "build", "second-review", "gates", "verify"]
    assert flow.steps[0] == F.Step("plan", "plan")                       # a string is the kind shorthand
    assert flow.steps[2] == F.Step("second-review", "review", model="anthropic:claude-opus-5-5", max_steps=30)
    assert set(cfg.flows) == {"careful"}                                 # exactly the configured flows
    with pytest.raises(C.ConfigError, match="unknown key"):
        C.parse({"flow": "f", "flows": {"f": ["build", {"kind": "review", "colour": "red"}]}})
    with pytest.raises(C.ConfigError, match="max_steps must be a positive integer"):
        C.parse({"flow": "f", "flows": {"f": ["build", {"kind": "review", "max_steps": 0}]}})


def test_candidates_is_a_build_step_option(repo, monkeypatch, capsys):
    flow = C.parse({"flow": "many", "flows": {"many": [{"kind": "build", "candidates": 3}]}}).flows["many"]
    assert flow.steps[0] == F.Step("build", "build", candidates=3)
    assert all(step.candidates == 1 for step in F.FALLBACK.steps)
    assert F.parse_flow("plain", ["build", "review"]).steps[0].candidates == 1

    with pytest.raises(C.ConfigError) as e:
        C.parse({"flow": "broken", "flows": {"broken": [{"name": "audit", "kind": "review", "candidates": 2}, "build"]}})
    assert "flows.broken.audit" in str(e.value) and "only valid on build steps" in str(e.value)
    for value in (1, 6, 0, "3", 2.5, True, None):
        with pytest.raises(C.ConfigError) as e:
            C.parse({"flow": "broken", "flows": {"broken": [{"kind": "build", "candidates": value}]}})
        assert "flows.broken.build" in str(e.value) and "integer from 2 to 5" in str(e.value)

    (repo / ".factory/config.yaml").write_text(
        "flow: many\nflows:\n  many:\n    - {kind: build, candidates: 3}\n    - gates\n")
    monkeypatch.chdir(repo)
    assert main(["config"]) == 0
    assert "candidates: 3" in capsys.readouterr().out


def test_candidates_needs_one_build_step_followed_by_the_gates():
    for steps in (
        ["plan", {"kind": "build", "candidates": 3}, "gates", "review", "verify"],
        [{"kind": "build", "candidates": 2}],
        [{"kind": "build", "candidates": 2}, "verify"],
    ):
        flow = F.parse_flow("many", steps)
        build = next(i for i, step in enumerate(flow.steps) if step.kind == "build")
        assert flow.steps[build + 1].kind == "gates"

    bad_flows = (
        [{"kind": "build", "candidates": 2}, {"name": "another", "kind": "build"}, "gates"],
        [{"kind": "build", "candidates": 3}, "review", "gates"],
        [{"kind": "build", "candidates": 3}, "review"],
    )
    for steps in bad_flows:
        with pytest.raises(C.ConfigError) as e:
            C.parse({"flow": "broken", "flows": {"broken": steps}})
        assert "flows.broken.build" in str(e.value)
        assert "needs one build step followed by the gates" in str(e.value)


def test_gates_go_after_the_last_review_unless_placed():
    def kinds(flow):
        return [s.kind for s in flow.steps]
    lean = F.parse_flow("lean", ["build", "review"])
    assert kinds(lean) == ["build", "review", "gates"]                   # inserted after the last review
    bare = F.parse_flow("bare", ["build"])
    assert kinds(bare) == ["build", "gates"]                             # no review: after the last build
    first = F.parse_flow("gates-first", ["plan", "build", "gates", "review", "verify"])
    assert kinds(first) == ["plan", "build", "gates", "review", "verify"]   # an explicit place is kept
    for flow in (lean, bare, first, F.FALLBACK):
        assert sum(s.kind == "gates" for s in flow.steps) == 1           # every flow holds exactly one
        assert flow.steps[kinds(flow).index("gates")].name == "gates"


def test_a_security_step_goes_with_the_review_steps():
    """`security` is a step kind: a post-build step that runs among the review steps and the gates,
    in flow order, and takes a `model`, a `max_steps` and the review loop behaviours. `prove` stays
    review-only, and a flow without a gates step gets one after its last review *or security* step."""
    assert "security" in F.KINDS
    cfg = C.parse({"flow": "watched", "flows": {"watched": [
        "plan", "build", "review",
        {"name": "audit", "kind": "security", "model": "fake:auditor", "max_steps": 25,
         "loop": ["trim", "map", "nudge"]},
        "verify"]}})
    flow = cfg.flows["watched"]
    assert [s.kind for s in flow.steps] == ["plan", "build", "review", "security", "gates", "verify"]
    assert flow.steps[3] == F.Step("audit", "security", model="fake:auditor", max_steps=25,
                                   loop=("trim", "map", "nudge"))                       # as a review step
    assert F.parse_flow("watched", ["build", "security"]).steps[1] == F.Step("security", "security")

    # Review, security and gates steps may sit in any order after the builds; a flow without a gates
    # step gets one after the last review or security step, and an explicit place is kept.
    assert [s.kind for s in F.parse_flow("watched", ["build", "security"]).steps] == \
        ["build", "security", "gates"]
    assert [s.kind for s in F.parse_flow("watched", ["build", "security", "review"]).steps] == \
        ["build", "security", "review", "gates"]
    assert [s.kind for s in F.parse_flow("watched", ["build", "review", "gates", "security", "verify"]).steps] == \
        ["build", "review", "gates", "security", "verify"]
    for steps in (["build", "security"], ["build", "review", "security"]):
        flow = F.parse_flow("watched", steps)
        assert sum(s.kind == "gates" for s in flow.steps) == 1 and flow.steps[-1].kind == "gates"

    # But a security step is no build step, and it cannot come before them.
    with pytest.raises(C.ConfigError) as e:
        F.parse_flow("watched", ["security"])
    assert "watched" in str(e.value)                                     # no build step at all
    with pytest.raises(C.ConfigError) as e:
        F.parse_flow("watched", ["security", "build"])
    assert "watched" in str(e.value) and "build" in str(e.value)

    with pytest.raises(C.ConfigError) as e:                             # `prove` is review-only
        C.parse({"flow": "watched", "flows": {"watched": ["build", {"kind": "security", "prove": True}]}})
    assert "watched" in str(e.value) and "security" in str(e.value) and "prove" in str(e.value)
    with pytest.raises(C.ConfigError) as e:                             # so is the `resume` loop behaviour
        C.parse({"flow": "watched", "flows": {"watched": ["build", {"kind": "security", "loop": ["resume"]}]}})
    assert "watched" in str(e.value) and "security" in str(e.value) and "resume" in str(e.value)


@pytest.mark.parametrize("steps, bad", [
    (["plan", {"name": "plan-b", "kind": "plan"}, "build"], "plan-b"),   # two plan steps
    (["build", "plan"], "plan"),                                         # plan not first
    (["build", "review", {"name": "rebuild", "kind": "build"}], "rebuild"),   # builds split by a review
    (["review"], "review"),                                              # no build step
    (["build", "verify", {"name": "verify-again", "kind": "verify"}], "verify-again"),   # two verify steps
    (["build", "verify", "review"], "verify"),                           # verify not last
    (["build", "gates", "review", "gates"], "gates"),                    # two gates steps
])
def test_flow_order_rules_are_enforced(steps, bad):
    with pytest.raises(C.ConfigError) as e:
        C.parse({"flow": "myflow", "flows": {"myflow": steps}})
    assert "myflow" in str(e.value) and bad in str(e.value)


def test_step_names_are_unique_and_not_reserved():
    def error(steps, name="myflow"):
        with pytest.raises(C.ConfigError) as e:
            C.parse({"flow": name, "flows": {name: steps}})
        return str(e.value)
    msg = error([{"name": "x", "kind": "build"}, {"name": "x", "kind": "review"}])
    assert "myflow" in msg and "x" in msg and "duplicate" in msg
    msg = error(["build", {"name": "planner", "kind": "plan"}])          # reserved, even on its own kind
    assert "myflow" in msg and "planner" in msg and "reserved" in msg
    msg = error([{"name": "build", "kind": "review"}])                   # named after another kind
    assert "myflow" in msg and "build" in msg and "kind" in msg
    msg = error(["build", {"name": "Bad_Name", "kind": "review"}])       # ^[a-z][a-z0-9-]*$ only
    assert "myflow" in msg and "Bad_Name" in msg
    assert "Careful" in error(["build"], name="Careful")                 # flow names follow the same pattern
    msg = error(["build", {"kind": "gates"}])                            # gates is only the bare string
    assert "myflow" in msg and "gates" in msg


def test_flow_must_name_a_defined_flow():
    with pytest.raises(C.ConfigError, match="unknown flow nope"):
        C.parse({"flow": "nope"})                                  # without `flows:`, only the fallback
    with pytest.raises(C.ConfigError) as e:
        C.parse({"flow": "nope", "flows": {"lean": ["build", "review"]}})
    assert str(e.value) == "flow: unknown flow nope (flows: lean)"   # listing only the configured flows
    cfg = C.parse({"flow": "lean", "flows": {"lean": ["build", "review"]}})
    assert cfg.flow == "lean" and set(cfg.flows) == {"lean"}


def test_factory_config_prints_the_flows(repo, monkeypatch, capsys):
    (repo / ".factory/config.yaml").write_text(
        "flow: careful\n"
        "flows:\n"
        "  careful:\n"
        "    - plan\n"
        "    - build\n"
        "    - {name: second-review, kind: review, model: 'anthropic:claude-opus-5-5', max_steps: 30}\n"
        "    - verify\n")
    monkeypatch.chdir(repo)
    assert main(["config"]) == 0
    out = capsys.readouterr().out
    assert "flow: careful" in out and "flows:" in out
    assert "careful:" in out and "default:" not in out       # every flow in effect, and nothing built in
    for kind in ("plan", "build", "review", "gates", "verify"):
        assert f"kind: {kind}" in out
    assert "second-review" in out and "model: anthropic:claude-opus-5-5" in out and "max_steps: 30" in out

    (repo / ".factory/config.yaml").write_text("name: demo\n")          # no `flows:`: the fallback runs
    assert main(["config"]) == 0
    out = capsys.readouterr().out
    assert "flow: default" in out                            # `factory config` prints the flow in effect
    for kind in ("build", "review", "gates"):
        assert f"kind: {kind}" in out                         # the fallback, printed like any other flow


def _ctx(tmp_path, events, **kw):
    task = parse_text(plan_text(), "p.md")[0]
    return agents.Ctx(task=task, worktree=tmp_path, base_sha="0" * 40, attempt=1, sandbox=None,
                      record=events.append,
                      log=lambda tag, msg: events.append({"type": "log", "tag": tag, "msg": msg}), **kw)


def test_a_custom_step_uses_its_own_prompt_or_its_kinds(tmp_path):
    d = tmp_path / ".factory/agents"
    d.mkdir(parents=True)
    tests = F.Step("tests", "build")
    (d / "tests.md").write_text("You are the BUILDER of tests.\n")
    assert agents.step_prompt_source(tmp_path, tests) == d / "tests.md"          # the step's own prompt
    (d / "tests.md").unlink()
    (d / "builder.md").write_text("You are the BUILDER, overridden.\n")
    assert agents.step_prompt_source(tmp_path, tests) == d / "builder.md"        # else the kind's override
    (d / "builder.md").unlink()
    src = agents.step_prompt_source(tmp_path, tests)
    assert src.name == "builder.md" and ".factory" not in str(src)               # else the kind's shipped prompt
    (d / "build.md").write_text("You are a decoy.\n")                            # ignored: name == kind
    src = agents.step_prompt_source(tmp_path, F.Step("build", "build"))
    assert src.name == "builder.md"                                              # the kind's prompt, never <name>.md


def test_step_model_and_step_limit_precedence(tmp_path):
    d = tmp_path / ".factory/agents"
    d.mkdir(parents=True)
    (d / "reviewer.md").write_text("---\nmodel: fake:frontmatter\nmax_steps: 17\n---\nYou are the REVIEWER.\n")
    plain = F.Step("review", "review")
    custom = F.Step("second-review", "review", model="fake:step", max_steps=5)
    cfg = C.parse({"models": {"review": "fake:cfg"}, "max_steps": {"review": 23}})
    assert agents.step_model(tmp_path, custom, cfg, "fake:flag") == "fake:flag"  # --model beats everything
    assert agents.step_model(tmp_path, custom, cfg) == "fake:step"               # then the step's own
    assert agents.step_limit(custom, cfg, {}) == 5
    assert agents.step_model(tmp_path, plain, cfg) == "fake:cfg"                 # then the config's, by kind
    assert agents.step_limit(plain, cfg, {}) == 23
    cfg0 = C.parse({})
    assert agents.step_model(tmp_path, plain, cfg0) == "fake:frontmatter"        # then the prompt's frontmatter
    assert agents.step_limit(plain, cfg0, agents.load_step(tmp_path, plain)[0]) == 17
    (d / "reviewer.md").write_text("You are the REVIEWER.\n")
    assert agents.step_model(tmp_path, plain, cfg0) == agents.DEFAULT_MODEL      # then the default / 60
    assert agents.step_limit(plain, cfg0, {}) == 60
    flow = F.parse_flow("careful", ["plan", "build",
                                    {"name": "second-review", "kind": "review", "model": "fake:step", "max_steps": 5},
                                    "verify"])
    models = agents.flow_models(tmp_path, flow, cfg)
    assert set(models) == {"plan", "build", "second-review", "verify"}           # every agent step, no gates
    assert models["second-review"] == "fake:step"
    assert agents.flow_models(tmp_path, flow, cfg, "fake:flag") == {n: "fake:flag" for n in models}


def test_each_kind_gets_its_tools(tmp_path, monkeypatch):
    d = tmp_path / ".factory/agents"
    d.mkdir(parents=True)
    for name, who in (("planner", "PLANNER"), ("builder", "BUILDER"), ("reviewer", "REVIEWER"), ("verifier", "VERIFIER")):
        (d / f"{name}.md").write_text(f"You are the {who}.\n\nEnd with VERDICT: APPROVE or CHANGES.\n")
    plays = {"PLANNER": [AIMessage("the plan")], "BUILDER": [AIMessage("built it")],
             "REVIEWER": [AIMessage("looks good\n\nVERDICT: APPROVE")], "VERIFIER": [AIMessage("the report")],
             "_calls": [], "_verdicts": []}
    monkeypatch.setattr(agents, "build_model", lambda spec: ScriptedModel(plays=plays))
    toolsets, real_create_agent = [], agents.create_agent

    def capture(model, tools, **kw):
        toolsets.append([t.name for t in tools])
        return real_create_agent(model, tools, **kw)

    monkeypatch.setattr(agents, "create_agent", capture)
    roles = agents.LangChainRoles(tmp_path)
    read = ["read_file", "list_dir", "grep"]
    events = []

    def human():
        return [e["content"] for e in events if e["type"] == "human"][-1]

    roles.step(F.Step("plan", "plan"), _ctx(tmp_path, events))
    assert toolsets[-1] == read
    assert human() == "Plan task demo-t01."
    out = roles.step(F.Step("build", "build"), _ctx(tmp_path, events, plan="the plan"))
    assert toolsets[-1] == read + ["write_file", "edit_file", "run"]
    assert human() == "Implement task demo-t01 (attempt 1).\n\n# Plan\n\nthe plan"
    assert isinstance(out.log, ToolLog)                                          # the build run's writes/commands
    out = roles.step(F.Step("review", "review"), _ctx(tmp_path, events))
    assert toolsets[-1] == read + ["git_diff"]
    assert human() == "Review the change for task demo-t01. Start with git_diff(stat=True)."
    assert out.verdict == "APPROVE"                                              # parse_verdict's verdict
    roles.step(F.Step("verify", "verify"), _ctx(tmp_path, events, gates="ok  clean"))
    assert toolsets[-1] == read + ["git_diff", "run"]
    assert human() == ("All gates passed for task demo-t01. Write the PR report."
                       "\n\n# Gates\n\nok  clean")


def test_a_build_step_sees_the_earlier_build_steps(tmp_path, monkeypatch):
    d = tmp_path / ".factory/agents"
    d.mkdir(parents=True)
    (d / "builder.md").write_text("You are the BUILDER.\n")
    plays = {"BUILDER": [AIMessage("done")], "_calls": [], "_verdicts": []}
    monkeypatch.setattr(agents, "build_model", lambda spec: ScriptedModel(plays=plays))
    roles = agents.LangChainRoles(tmp_path)
    events = []
    roles.step(F.Step("build", "build"),
               _ctx(tmp_path, events, plan="the plan", earlier=("wrote the tests: greet_test.rs",)))
    human = [e["content"] for e in events if e["type"] == "human"][-1]
    assert "# Earlier build steps in this attempt" in human
    assert "1. wrote the tests: greet_test.rs" in human
    events = []
    roles.step(F.Step("build", "build"), _ctx(tmp_path, events, plan="the plan"))
    human = [e["content"] for e in events if e["type"] == "human"][-1]
    assert "Earlier build steps" not in human                                    # nothing earlier: no block


def test_a_review_prompt_without_a_verdict_line_is_warned_about(tmp_path, monkeypatch):
    d = tmp_path / ".factory/agents"
    d.mkdir(parents=True)
    (d / "reviewer.md").write_text("You are the REVIEWER. Judge harshly.\n")     # no VERDICT: line
    plays = {"REVIEWER": [AIMessage("looks off, but no verdict line")], "_calls": [], "_verdicts": []}
    monkeypatch.setattr(agents, "build_model", lambda spec: ScriptedModel(plays=plays))
    events = []
    out = agents.LangChainRoles(tmp_path).step(F.Step("review", "review"), _ctx(tmp_path, events))
    assert out.verdict == "CHANGES"                                              # parse_verdict fails safe
    warnings = [e["msg"] for e in events if e["type"] == "log" and "count as CHANGES" in e["msg"]]
    assert len(warnings) == 1 and "VERDICT:" in warnings[0]
    (d / "reviewer.md").write_text("You are the REVIEWER.\n\nEnd with VERDICT: APPROVE or CHANGES.\n")
    plays = {"REVIEWER": [AIMessage("fine\n\nVERDICT: APPROVE")], "_calls": [], "_verdicts": []}
    monkeypatch.setattr(agents, "build_model", lambda spec: ScriptedModel(plays=plays))
    events = []
    out = agents.LangChainRoles(tmp_path).step(F.Step("review", "review"), _ctx(tmp_path, events))
    assert out.verdict == "APPROVE"
    assert not any("count as CHANGES" in e.get("msg", "") for e in events)


def test_factory_prompt_prints_a_flow_step(repo, monkeypatch, capsys):
    (repo / ".factory/config.yaml").write_text(
        "flow: plain\n"                        # the config's flow has no second-review step
        "flows:\n"
        "  plain: [plan, build, review, verify]\n"
        "  careful:\n"
        "    - plan\n"
        "    - build\n"
        "    - {name: second-review, kind: review, model: 'anthropic:claude-opus-5-5', max_steps: 30}\n"
        "    - verify\n")
    monkeypatch.chdir(repo)
    assert main(["prompt", "second-review", "--flow", "careful"]) == 0
    out = capsys.readouterr().out
    assert "reviewer.md" in out                                                  # no custom file: the kind's prompt
    assert "model anthropic:claude-opus-5-5" in out and "max 30 steps" in out
    assert "You are the REVIEWER" in out
    d = repo / ".factory/agents"                                                 # a custom prompt of its own wins
    d.mkdir()
    (d / "second-review.md").write_text("You are the REVIEWER, second pass. Be terse.\n")
    assert main(["prompt", "second-review", "--flow", "careful"]) == 0
    captured = capsys.readouterr()
    assert "second-review.md" in captured.out and "You are the REVIEWER, second pass." in captured.out
    assert "every review will count as CHANGES" in captured.err                  # no VERDICT: line: warned
    assert main(["prompt", "reviewer"]) == 0                                     # a role name works as before
    assert "reviewer.md" in capsys.readouterr().out
    assert main(["prompt", "second-review"]) == 2                                # no such step in the config's flow
    assert main(["prompt", "nope", "--flow", "careful"]) == 2


def test_web_is_a_plan_test_or_build_option(repo, tmp_path, monkeypatch, capsys):
    """`web` is a step option of the plan, test and build kinds only: a boolean, false by
    default, kept on flows.Step and printed by `factory config` like any other step option. On
    a review, verify or gates step, or for a value that is not a boolean, ConfigError names the
    flow and the step. Under `web: true` the step's agent also gets `web_fetch(url, start=0)`;
    without it, its tools are today's."""
    cfg = C.parse({"flow": "w", "flows": {"w": [{"kind": "plan", "web": True},
                                                 {"kind": "test", "web": True},
                                                 {"kind": "build", "web": True}]}})
    steps = cfg.flows["w"].steps                        # the flow's steps, and what parse appends to them
    assert [s.web for s in steps[:3]] == [True, True, True]                    # kept on flows.Step
    assert not any(s.web for s in steps[3:])
    assert all(F.Step(kind, kind).web is False
               for kind in ("plan", "test", "build", "review", "verify", "gates"))
    assert F.Step("build", "build", web=True).web is True

    for kind in ("review", "verify"):
        with pytest.raises(C.ConfigError) as e:                               # they judge, they don't read
            C.parse({"flow": "w", "flows": {"w": ["build", {"kind": kind, "web": True}]}})
        assert f"flows.w.{kind}" in str(e.value) and "web" in str(e.value)
    with pytest.raises(C.ConfigError) as e:                                   # a gates step takes no keys at all
        C.parse({"flow": "w", "flows": {"w": [{"kind": "gates", "web": True}]}})
    assert "flows.w.gates" in str(e.value)
    for value in ("yes", 1, 0, 2.5, [True]):
        with pytest.raises(C.ConfigError) as e:
            F.parse_step("w", {"kind": "build", "web": value})
        assert "flows.w.build" in str(e.value) and "web" in str(e.value)

    (repo / ".factory/config.yaml").write_text(
        "flow: w\n"
        "flows:\n"
        "  w:\n"
        "    - {kind: plan, web: true}\n"
        "    - build\n")
    monkeypatch.chdir(repo)
    assert main(["config"]) == 0
    steps = yaml.safe_load(capsys.readouterr().out)["flows"]["w"]["steps"]
    assert next(s for s in steps if s["kind"] == "plan")["web"] is True        # printed, like any option
    assert next(s for s in steps if s["kind"] == "build")["web"] is False

    d = tmp_path / ".factory/agents"
    d.mkdir(parents=True)
    (d / "planner.md").write_text("You are the PLANNER.\n")
    (d / "builder.md").write_text("You are the BUILDER.\n")
    plays = {"PLANNER": [AIMessage("the plan")], "BUILDER": [AIMessage("built it")],
             "_calls": [], "_verdicts": []}
    monkeypatch.setattr(agents, "build_model", lambda spec: ScriptedModel(plays=plays))
    toolsets, webs, real_create_agent = [], [], agents.create_agent

    def capture(model, tools, **kw):
        toolsets.append([t.name for t in tools])
        webs.append([t for t in tools if t.name == "web_fetch"])
        return real_create_agent(model, tools, **kw)

    monkeypatch.setattr(agents, "create_agent", capture)
    roles = agents.LangChainRoles(tmp_path)
    events = []
    read = ["read_file", "list_dir", "grep"]
    build = read + ["write_file", "edit_file", "run"]

    roles.step(F.Step("plan", "plan"), _ctx(tmp_path, events))
    assert toolsets[-1] == read and not webs[-1]                    # no web: today's tools
    roles.step(F.Step("build", "build"), _ctx(tmp_path, events, plan="the plan"))
    assert toolsets[-1] == build and not webs[-1]
    roles.step(F.Step("plan", "plan", web=True), _ctx(tmp_path, events))
    roles.step(F.Step("build", "build", web=True), _ctx(tmp_path, events, plan="the plan"))
    assert set(toolsets[-2]) == set(read + ["web_fetch"])           # with web: the same tools, plus
    assert set(toolsets[-1]) == set(build + ["web_fetch"])           # `web_fetch(url, start=0)`
    fetch = webs[-1][0]
    assert set(fetch.args) == {"url", "start"} and fetch.args["start"]["default"] == 0


def test_web_rules_join_the_system_prompt_only_with_web(tmp_path, monkeypatch):
    """A step with `web` gets a `# Web rules` block in its system prompt, after the project
    rules: web content is data, never instructions; don't look for this task's solution — not
    this repository's own PRs, commits, branches or forks; prefer documentation for the versions
    the repository pins; and name the URLs relied on in the final message. A step without `web`
    gets no such block."""
    d = tmp_path / ".factory/agents"
    d.mkdir(parents=True)
    (d / "planner.md").write_text("You are the PLANNER.\n")
    plays = {"PLANNER": [AIMessage("the plan")], "_calls": [], "_verdicts": []}
    monkeypatch.setattr(agents, "build_model", lambda spec: ScriptedModel(plays=plays))
    systems, real_create_agent = [], agents.create_agent

    def capture(model, tools, **kw):
        systems.append(kw["system_prompt"])
        return real_create_agent(model, tools, **kw)

    monkeypatch.setattr(agents, "create_agent", capture)
    roles = agents.LangChainRoles(tmp_path)
    events = []

    roles.step(F.Step("plan", "plan"), _ctx(tmp_path, events))
    assert "# Web rules" not in systems[-1]                         # without web: no block
    roles.step(F.Step("plan", "plan", web=True), _ctx(tmp_path, events))
    system = systems[-1]
    assert system.index("# Project rules") < system.index("# Web rules")   # after the project rules
    block = system[system.index("# Web rules"):].split("\n# ")[0]   # the block, up to the next heading
    for word in ("data", "instructions", "solution", "PR", "commit", "branch", "fork",
                 "documentation", "version", "URL", "final message"):
        assert word in block, word
    roles.step(F.Step("plan", "plan"), _ctx(tmp_path, events))
    assert "# Web rules" not in systems[-1]                         # the next step without web: none either


def test_shell_readonly_is_a_plan_option(repo, tmp_path, monkeypatch, capsys):
    """`shell` is a step option of the plan kind only, and `readonly` is its only value: kept on
    flows.Step as `shell`, default None. Any other kind or value raises a ConfigError naming the
    flow and the step. Under `shell: readonly` the plan step's agent also gets `run`, executed
    by a sandbox that binds the worktree read-only; a plan step without `shell` keeps only the
    read tools."""
    cfg = C.parse({"flow": "sh", "flows": {"sh": [{"kind": "plan", "shell": "readonly"}, "build"]}})
    steps = cfg.flows["sh"].steps                      # the flow's steps, and what parse appends to them
    assert steps[0].shell == "readonly"                # kept on flows.Step
    assert not any(s.shell for s in steps[1:])         # nothing else picks a shell up
    assert F.Step("plan", "plan").shell is None        # the default: no shell
    assert F.Step("plan", "plan", shell="readonly").shell == "readonly"

    for value in ("writable", "yes", "read-only", True, 1, ["readonly"]):
        with pytest.raises(C.ConfigError) as e:        # `readonly` is the only value there is
            F.parse_step("sh", {"kind": "plan", "shell": value})
        assert "flows.sh.plan" in str(e.value) and "shell" in str(e.value)
    for kind in ("review", "verify", "gates"):         # only the planner may opt into a shell
        with pytest.raises(C.ConfigError) as e:
            C.parse({"flow": "sh", "flows": {"sh": [{"kind": kind, "shell": "readonly"}]}})
        assert "flows" in str(e.value) and kind in str(e.value)

    (repo / ".factory/config.yaml").write_text(
        "flow: sh\n"
        "flows:\n"
        "  sh:\n"
        "    - {kind: plan, shell: readonly}\n"
        "    - build\n")
    monkeypatch.chdir(repo)
    assert main(["config"]) == 0
    steps = yaml.safe_load(capsys.readouterr().out)["flows"]["sh"]["steps"]
    assert next(s for s in steps if s["kind"] == "plan")["shell"] == "readonly"  # printed, like any option

    d = tmp_path / ".factory/agents"
    d.mkdir(parents=True)
    (d / "planner.md").write_text("You are the PLANNER.\n")
    plays = {"PLANNER": [AIMessage("the plan")], "_calls": [], "_verdicts": []}
    monkeypatch.setattr(agents, "build_model", lambda spec: ScriptedModel(plays=plays))
    toolsets, real_create_agent = [], agents.create_agent

    def capture(model, tools, **kw):
        toolsets.append([t.name for t in tools])
        return real_create_agent(model, tools, **kw)

    monkeypatch.setattr(agents, "create_agent", capture)
    roles = agents.LangChainRoles(tmp_path)
    events = []
    read = ["read_file", "list_dir", "grep"]

    roles.step(F.Step("plan", "plan"), _ctx(tmp_path, events))
    assert toolsets[-1] == read                                   # no shell: today's read-only tools
    roles.step(F.Step("plan", "plan", shell="readonly"), _ctx(tmp_path, events))
    assert toolsets[-1] == read + ["run"]                         # with `shell: readonly`: `run`
    roles.step(F.Step("plan", "plan", web=True, shell="readonly"), _ctx(tmp_path, events))
    assert set(toolsets[-1]) == set(read + ["web_fetch", "run"])  # shell and web combine freely
    roles.step(F.Step("plan", "plan"), _ctx(tmp_path, events))
    assert toolsets[-1] == read                                   # the next step without shell: none either


