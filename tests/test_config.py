"""Per-project settings: .factory/config.yaml."""

from pathlib import Path

import pytest

from factory import config as C
from factory.agents import project_rules
from factory.contracts import discover_plans
from factory.tools import PathGuard
from conftest import plan_text


def test_defaults_without_a_file(tmp_path):
    cfg = C.load(tmp_path)
    assert cfg.name == tmp_path.name and cfg.plans == ("docs/plans/**/*.md",)
    assert cfg.e2e is None and cfg.session_log is None and cfg.unit_tests == ()
    assert cfg.guidance == ("AGENTS.md", "CLAUDE.md") and "Cargo.lock" in cfg.lockfiles


def test_full_config_parses():
    cfg = C.parse({
        "name": "shop", "plans": "plans/*.md", "exclude": ["plans/drafts/**"], "guidance": ["AGENTS.md"],
        "session_log": "notes/", "unit_tests": "make test", "lockfiles": ["yarn.lock"],
        "dependency_sources": ["~/.cache/pip/src", "/opt/vendor"],
        "denied_commands": [r"\bkubectl\b"],
        "e2e": {"dir": "tests/e2e", "language": "python", "run_new": "pytest {path}::{name}",
                "run_all": "pytest tests/e2e", "run_all_when": ["^src/core/"]},
        "sandbox": {"ro_binds": ["~/.pyenv"], "rw_binds": [], "env": {"PIP_CACHE_DIR": "{cache}/pip"}},
    })
    assert cfg.plans == ("plans/*.md",) and cfg.unit_tests == ("make test",)
    assert cfg.e2e.dir == "tests/e2e/" and cfg.e2e.suffix == ".py" and cfg.e2e.run_all_when == ("^src/core/",)
    assert cfg.lockfiles == ("yarn.lock",)
    assert cfg.dependency_dirs(Path("/home/me")) == (Path("/home/me/.cache/pip/src"), Path("/opt/vendor"))
    assert cfg.sandbox.ro_binds == ("~/.pyenv",) and cfg.sandbox.rw_binds == ()
    assert cfg.sandbox.env == {"PIP_CACHE_DIR": "{cache}/pip"}
    assert cfg.sandbox.offline_env == C.SandboxConfig().offline_env       # unspecified keys keep defaults


@pytest.mark.parametrize("data, error", [
    ({"plan": ["x"]}, "unknown key"),
    ({"e2e": {"language": "rust"}}, "at least `dir`"),
    ({"e2e": {"dir": "t", "language": "go"}}, "e2e.language"),
    ({"e2e": {"dir": "t", "colour": "red"}}, "unknown key"),
    ({"denied_commands": ["("]}, "invalid regex"),
    ({"unit_tests": [1]}, "list of strings"),
    ({"sandbox": {"env": ["A=1"]}}, "must be a mapping"),
])
def test_bad_config_is_rejected(data, error):
    with pytest.raises(C.ConfigError, match=error):
        C.parse(data)


def test_home_precedence(tmp_path, monkeypatch):
    monkeypatch.delenv("FACTORY_HOME", raising=False)
    assert C.parse({"name": "shop"}).home_dir() == Path.home() / ".local/share/factory/shop"
    assert C.parse({"home": str(tmp_path / "h")}).home_dir() == tmp_path / "h"
    monkeypatch.setenv("FACTORY_HOME", str(tmp_path / "env"))
    assert C.parse({"home": str(tmp_path / "h")}).home_dir() == tmp_path / "env"


def test_plans_and_exclude_globs(tmp_path):
    (tmp_path / ".factory").mkdir()
    (tmp_path / ".factory/config.yaml").write_text('plans: ["work/**/*.md", "ROADMAP.md"]\nexclude: ["work/ideas/**"]\n')
    for rel in ("work/a/one.md", "work/ideas/maybe.md", "ROADMAP.md", "docs/plans/ignored.md"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(plan_text())
    assert [p.relative_to(tmp_path).as_posix() for p in discover_plans(tmp_path)] == ["ROADMAP.md", "work/a/one.md"]


def test_project_rules_describe_the_configured_gates():
    bare = project_rules(C.parse({}))
    assert "session log" not in bare and "end-to-end" not in bare and "verification commands" in bare
    rules = project_rules(C.parse({"session_log": "docs/sessions", "unit_tests": ["make test"],
                                   "e2e": {"dir": "tests/e2e", "language": "python"}}))
    assert "`docs/sessions/<today>-<task id>.md`" in rules and "`def test_*`" in rules and "`tests/e2e/`" in rules
    assert "`make test`" in rules


def test_the_testers_rules_leave_the_session_log_to_the_builder():
    cfg = C.parse({"session_log": "docs/sessions"})
    tester = project_rules(cfg, tester=True)
    assert "Add a session log entry" not in tester
    assert "The builder writes this task's session log entry under `docs/sessions/`" in tester
    assert "Add a session log entry" in project_rules(cfg)


def test_trunk_and_land_are_read_with_their_defaults():
    cfg = C.parse({})
    assert cfg.trunk is None and cfg.land is None

    cfg = C.parse({"trunk": "dev"})
    assert cfg.trunk == "dev" and cfg.land is None

    cfg = C.parse({"trunk": "dev", "land": {}})
    assert cfg.land.release == "main" and cfg.land.method == "squash"
    assert cfg.land.max_holds == 2 and cfg.land.require_checks is True

    cfg = C.parse({"trunk": "dev", "land": {"release": "release", "max_holds": 0,
                                           "require_checks": False}})
    assert cfg.land.release == "release" and cfg.land.max_holds == 0
    assert cfg.land.require_checks is False
    for method in ("squash", "merge", "rebase"):
        assert C.parse({"trunk": "dev", "land": {"method": method}}).land.method == method


def test_land_needs_a_trunk_that_is_not_the_release_branch():
    with pytest.raises(C.ConfigError,
                       match="land needs trunk: the branch factory PRs target and factory land merges into"):
        C.parse({"land": {}})
    with pytest.raises(C.ConfigError, match=r"land\.release must differ from trunk \(dev\): "
                                             "landing would merge into the release branch unattended"):
        C.parse({"trunk": "dev", "land": {"release": "dev"}})


@pytest.mark.parametrize("land, error", [
    ({"method": "fast-forward"}, "land.method must be squash, merge or rebase"),
    ({"colour": "red"}, "land: unknown key"),
    ({"max_holds": -1}, "max_holds"),
    ({"max_holds": "two"}, "max_holds"),
    ({"require_checks": "yes"}, "require_checks"),
])
def test_bad_land_settings_are_rejected(land, error):
    with pytest.raises(C.ConfigError, match=error):
        C.parse({"trunk": "dev", "land": land})


def test_land_is_a_role_for_models_and_max_steps():
    assert "land" in C.ROLES
    assert C.parse({"models": {"land": "openrouter:z-ai/glm-5.3"}}).models == {"land": "openrouter:z-ai/glm-5.3"}
    assert C.parse({"max_steps": {"land": 3}}).max_steps == {"land": 3}
    with pytest.raises(C.ConfigError, match=r"unknown role\(s\) pilot \(roles: .*\bland\b[),]"):
        C.parse({"models": {"pilot": "x"}})


def test_ingest_is_a_role_for_models_and_max_steps():
    """The knowledge crew's ingester is a role the config can set a model and a step limit for."""
    assert "ingest" in C.ROLES
    assert C.parse({"models": {"ingest": "openrouter:z-ai/glm-5.3"}}).models == {"ingest": "openrouter:z-ai/glm-5.3"}
    assert C.parse({"max_steps": {"ingest": 6}}).max_steps == {"ingest": 6}
    with pytest.raises(C.ConfigError, match=r"unknown role\(s\) pilot \(roles: .*\bingest\b[),]"):
        C.parse({"models": {"pilot": "x"}})


def test_plan_flows_name_a_known_flow_for_a_plan():
    """`plan_flows` maps a plan name (the plan file's stem, what `factory run PLAN` takes) to the flow
    its tasks run on. Every value must name a flow the config defines."""
    assert C.parse({}).plan_flows == {}                     # empty by default: `flow` stays the fallback
    cfg = C.parse({"flow": "default", "flows": {"default": ["build", "review"],
                                               "strict": ["build", "review", "verify"]},
                   "plan_flows": {"demo": "strict", "other": "default"}})
    assert cfg.plan_flows == {"demo": "strict", "other": "default"}

    # a flow the config doesn't define is refused, listing only the configured flows in sorted order
    with pytest.raises(C.ConfigError) as e:
        C.parse({"flow": "zeal", "flows": {"zeal": ["build", "review"]},
                 "plan_flows": {"demo": "nope"}})
    assert str(e.value) == "plan_flows.demo: unknown flow nope (flows: zeal)"

    for bad in (["demo"], "demo", {"demo": None}, {"demo": ["strict"]}, {"demo": 3}):
        with pytest.raises(C.ConfigError, match="plan_flows must map plan names to flow names"):
            C.parse({"plan_flows": bad})

    # flow_for: an override beats plan_flows, plan_flows beats the config's `flow`
    cfg = C.parse({"flow": "lean", "flows": {"lean": ["build", "review"], "strict": ["build", "review"]},
                   "plan_flows": {"demo": "strict"}})
    assert cfg.flow_for("demo") is cfg.flows["strict"]        # the plan's flow
    assert cfg.flow_for("elsewhere") is cfg.flows["lean"]     # an unnamed plan: the config's `flow`
    assert cfg.flow_for("demo", "lean") is cfg.flows["lean"]  # the override wins
    with pytest.raises(C.ConfigError) as e:
        cfg.flow_for("demo", "nope")
    assert str(e.value) == "unknown flow nope (flows: lean, strict)"


def test_factory_config_shows_plan_flows(repo, home, monkeypatch, capsys):
    from factory.cli import main

    monkeypatch.chdir(repo)
    assert main(["config"]) == 0
    assert "plan_flows: {}" in capsys.readouterr().out       # the default: no plan names a flow
    (repo / ".factory/config.yaml").write_text("plan_flows:\n  demo: default\n")
    assert main(["config"]) == 0
    out = capsys.readouterr().out
    assert "plan_flows:" in out and "demo: default" in out and "plan_flows: {}" not in out
    assert "flow: default" in out                            # the fallback, the flow in effect, printed


def test_dependency_sources_expand_root_and_globs(tmp_path):
    """`dependency_sources` entries may start with `{root}` (the main checkout) and contain `*`
    globs: each glob expands to the existing directories that match, so
    `{root}/.venv/lib/python*/site-packages` reaches the checkout's installed packages, and the
    file tools read them by absolute path as today. `~` keeps expanding against home."""
    packages = tmp_path / ".venv/lib/python3.13/site-packages"
    (packages / "example").mkdir(parents=True)
    (packages / "example/__init__.py").write_text("name = 'example'\n")
    (tmp_path / ".venv/lib/python3.12/site-packages").mkdir(parents=True)   # a previous minor
    (tmp_path / "vendor/dep").mkdir(parents=True)
    cfg = C.parse({"dependency_sources": ["{root}/.venv/lib/python*/site-packages",
                                          "{root}/vendor", "~/.cargo/registry/src"]})

    dirs = cfg.dependency_dirs(root=tmp_path)
    assert packages in dirs and (tmp_path / ".venv/lib/python3.12/site-packages") in dirs
    assert (tmp_path / "vendor") in dirs
    assert not any("{" in str(d) for d in dirs)                    # `{root}` never leaks through
    assert C.parse({"dependency_sources": ["{root}/nowhere*/deps"]}).dependency_dirs(root=tmp_path) == ()

    home = tmp_path / "home"
    assert (home / ".cargo/registry/src") in cfg.dependency_dirs(home=home, root=tmp_path)
    assert cfg.dependency_dirs(home=home, root=tmp_path) == cfg.dependency_dirs(root=tmp_path)

    guard = PathGuard(tmp_path, cfg.dependency_dirs(root=tmp_path))     # the file tools, as today
    assert guard.readable(str(packages / "example/__init__.py")) == (packages / "example/__init__.py")
    with pytest.raises(PermissionError):        # nothing outside the worktree and the sources
        guard.readable("/opt/factory/example/__init__.py")


def test_wiki_is_an_optional_directory_key(tmp_path):
    """`wiki` (wiki-t01) names the directory the knowledge crew keeps, repository-relative and
    unset — off — by default: a project without it never gets a wiki."""
    assert C.parse({}).wiki is None and C.parse({"session_log": "docs/sessions"}).wiki is None
    assert C.parse({"wiki": "docs/wiki"}).wiki == "docs/wiki"
    (tmp_path / ".factory").mkdir()
    (tmp_path / ".factory/config.yaml").write_text("wiki: notes/wiki\n")
    assert C.load(tmp_path).wiki == "notes/wiki"


def test_project_rules_name_sources_and_the_interpreter(tmp_path):
    """The project rules list the dependency source directories that exist under the main
    checkout, and a step with `shell: readonly` names the checkout's interpreter
    `{root}/.venv/bin/python` when it exists, with an example of reading a package's
    documentation through it. Without a shell, or without the interpreter, they name no
    interpreter."""
    packages = tmp_path / ".venv/lib/python3.13/site-packages"
    packages.mkdir(parents=True)
    (tmp_path / "vendor/dep").mkdir(parents=True)
    interpreter = tmp_path / ".venv/bin/python"
    interpreter.parent.mkdir(parents=True)
    interpreter.write_text("#!/bin/sh\n")
    cfg = C.parse({"dependency_sources": ["{root}/.venv/lib/python*/site-packages",
                                          "{root}/vendor", "/opt/vendor", "{root}/absent-dir"]})

    rules = project_rules(cfg, root=tmp_path, shell=True)
    assert str(packages) in rules and str(tmp_path / "vendor") in rules    # the sources that exist
    assert "/opt/vendor" not in rules and "{root}/absent-dir" not in rules # the others aren't listed
    assert str(interpreter) in rules                                        # the checkout's interpreter
    assert "python -c" in rules and "import" in rules and "help(" in rules  # with its doc example

    plain = project_rules(cfg, root=tmp_path)                 # a step without a shell: no interpreter
    assert str(packages) in plain and ".venv/bin/python" not in plain
    missing = project_rules(C.parse({"dependency_sources": []}), root=tmp_path, shell=True)
    assert ".venv/bin/python" not in missing                  # no interpreter: nothing named either
