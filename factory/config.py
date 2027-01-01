"""Per-project settings: `.factory/config.yaml` in the target repository.

Everything project-specific lives here: where plans are, which test every task must add, what
runs as the unit and e2e gates, and what the sandbox mounts. The factory itself stays generic.
Every key is optional. A repository without the file gets plans from `docs/plans/**/*.md` and
only the universal gates (clean, diff, conflict_markers, plan_untouched, verification).

The config is always read from the main checkout, never from a task worktree, so an agent
cannot weaken its own gates.
"""

from __future__ import annotations

import glob
import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

if TYPE_CHECKING:
    from .flows import Flow                       # imported lazily below: flows.py needs ConfigError

CONFIG_PATH = ".factory/config.yaml"
E2E_LANGUAGES = ("rust", "python")
ROLES = ("plan", "test", "build", "review", "security", "verify", "select", "land", "release", "ingest", "lint",
         "wiki_review")


class ConfigError(ValueError):
    pass


def _default_flows() -> dict[str, Flow]:
    from .flows import FALLBACK                   # lazy: flows.py imports ConfigError from this module
    return {"default": FALLBACK}


@dataclass(frozen=True)
class E2E:
    """The test every task must add, and how the e2e gate runs it."""
    dir: str                                     # e.g. "crates/e2e/tests/"
    language: str = "rust"                       # how new tests are found: rust (#[test]) | python (def test_)
    run_new: str | None = None                   # per new test; {target} {name} {path} are filled in
    run_all: str | None = None                   # the whole suite
    run_all_when: tuple[str, ...] = ()           # regexes over changed paths that trigger run_all

    @property
    def suffix(self) -> str:
        return ".rs" if self.language == "rust" else ".py"


_BWRAP_PATH = ("~/.cargo/bin", "~/.local/bin")
_BWRAP_ENV = {"CARGO_HOME": "~/.cargo", "RUSTUP_HOME": "~/.rustup",
              "CARGO_TARGET_DIR": "{cache}/target", "UV_CACHE_DIR": "{cache}/uv"}
_BWRAP_OFFLINE_ENV = {"CARGO_NET_OFFLINE": "true", "UV_OFFLINE": "1"}


@dataclass(frozen=True)
class SecurityConfig:
    """Opt-in credential and sensitive-path checks for every candidate."""
    guarded_paths: tuple[str, ...] = ()
    allow_secrets: tuple[str, ...] = ()
    threat_model: str | None = None


@dataclass(frozen=True)
class WebConfig:
    """Factory-run web tools, shared by the steps that opt into them."""
    allow: tuple[str, ...] = ()
    block: tuple[str, ...] = ()
    max_fetches: int = 20
    max_searches: int = 10
    search: dict[str, str] | None = None       # search backends are configured by web-tools-t02


@dataclass(frozen=True)
class SandboxConfig:
    """What a sandbox exposes. `~` is the user's home, `{cache}` is $FACTORY_HOME/cache."""
    ro_binds: tuple[str, ...] = ("~/.rustup", "~/.local/bin", "~/.local/share/uv")
    rw_binds: tuple[str, ...] = ("~/.cargo",)
    hide: tuple[str, ...] = ("~/.cargo/credentials", "~/.cargo/credentials.toml")
    path: tuple[str, ...] | None = None
    env: dict[str, str] | None = None
    offline_env: dict[str, str] | None = None
    cache_dirs: tuple[str, ...] = ("target", "uv")
    image: str | None = None                 # a local Docker image; selects the Docker sandbox
    mount: str | None = None                 # a second, absolute worktree mount inside that image

    def __post_init__(self) -> None:
        """Docker gets no bubblewrap path or environment unless the config supplies one."""
        object.__setattr__(self, "path", self.path if self.path is not None else
                           (() if self.image is not None else _BWRAP_PATH))
        object.__setattr__(self, "env", self.env if self.env is not None else
                           ({} if self.image is not None else dict(_BWRAP_ENV)))
        object.__setattr__(self, "offline_env", self.offline_env if self.offline_env is not None else
                           ({} if self.image is not None else dict(_BWRAP_OFFLINE_ENV)))
        if self.mount is not None:
            if self.image is None:
                raise ConfigError("sandbox.mount requires sandbox.image")
            if not Path(self.mount).is_absolute():
                raise ConfigError("sandbox.mount must be an absolute path inside the container")


@dataclass(frozen=True)
class LandConfig:
    """How factory land merges into the trunk and promotes it to the release branch."""
    release: str = "main"
    method: str = "squash"
    max_holds: int = 2
    require_checks: bool = True
    max_fixes: int = 2
    fix_max_cost: float = 3.0
    fix_parallel: int = 2


@dataclass(frozen=True)
class DeployConfig:
    """The one Hetzner devbox described by `deploy:`."""
    provider: str
    name: str = "factory-devbox"
    server_type: str = "cx33"
    location: str = "fsn1"
    image: str = "ubuntu-24.04"
    ssh_key: str = "~/.ssh/id_ed25519.pub"
    ssh_from: tuple[str, ...] = ("0.0.0.0/0", "::/0")
    engine: str | None = None


@dataclass(frozen=True)
class Config:
    name: str = "default"
    home: str | None = None                      # $FACTORY_HOME default; else ~/.local/share/factory/<name>
    plans: tuple[str, ...] = ("docs/plans/**/*.md",)
    exclude: tuple[str, ...] = ()                # globs never read as backlog (e.g. "docs/user/**")
    test_paths: tuple[str, ...] = ()             # globs a test step may write (e.g. "tests/**")
    guidance: tuple[str, ...] = ("AGENTS.md", "CLAUDE.md")   # the first that exists joins every agent's prompt
    session_log: str | None = None               # e.g. "docs/sessions": every task adds <dir>/<today>-<task id>.md
    wiki: str | None = None                      # repository-relative wiki directory; unset leaves it off
    e2e: E2E | None = None
    security: SecurityConfig | None = None       # absent, no security gates run
    unit_tests: tuple[str, ...] = ()             # commands for the unit_tests gate
    lockfiles: tuple[str, ...] = ("Cargo.lock", "uv.lock", "package-lock.json", "poetry.lock", "go.sum")
    denied_commands: tuple[str, ...] = ()        # extra regexes the agents' `run` tool refuses
    # Directories the agents' file tools may also read by absolute path (dependency sources), never write.
    dependency_sources: tuple[str, ...] = ("~/.cargo/registry/src", "~/.cargo/git/checkouts", "~/.rustup/toolchains")
    models: dict[str, str] = field(default_factory=dict)      # role -> `provider:model`, over the prompt's own
    max_steps: dict[str, int] = field(default_factory=dict)   # role -> model calls allowed per agent run
    flow: str = "default"                                     # the flow `factory run` uses; a key of `flows`
    plan_flows: dict[str, str] = field(default_factory=dict)  # plan name -> flow; `flow` is the fallback
    flows: dict[str, Flow] = field(default_factory=_default_flows)   # configured name -> flow; else FALLBACK
    web: WebConfig = field(default_factory=WebConfig)
    sandbox: SandboxConfig = field(default_factory=SandboxConfig)
    trunk: str | None = None                   # branch factory PRs build on and target; else the checkout's branch
    deploy: DeployConfig | None = None          # one Hetzner devbox; absent, deploy is not configured
    land: LandConfig | None = None              # landing and promotion settings; absent, neither command runs

    def dependency_dirs(self, home: Path | None = None, root: Path | None = None) -> tuple[Path, ...]:
        """Readable source directories; `{root}` is the main checkout and `*` globs keep only matches."""
        if root is None:
            root = Path.cwd().resolve()
            home = home or Path.home()
        else:
            root = root.resolve()
            home = home or root / "home"
        dirs = []
        for source in self.dependency_sources:
            if source.startswith("{root}"):
                expanded = str(root) + source[len("{root}"):]
            elif source.startswith("~/"):
                expanded = str(home / source[2:])
            else:
                expanded = source
            if "*" in expanded:
                dirs.extend(Path(match) for match in sorted(glob.glob(expanded)) if Path(match).is_dir())
            else:
                dirs.append(Path(expanded))
        return tuple(dirs)

    def flow_for(self, plan: str | None, override: str | None = None) -> Flow:
        """The command-line override, else the plan's flow, else the configured flow."""
        name = override if override is not None else self.plan_flows.get(plan, self.flow)
        flow = self.flows.get(name)
        if flow is None and name == "fix":
            from .flows import FIX                   # lazy: flows.py imports ConfigError from this module
            flow = FIX
        if flow is None:
            raise ConfigError(f"unknown flow {name} (flows: {', '.join(sorted(self.flows))})")
        return flow

    def home_dir(self) -> Path:
        if os.environ.get("FACTORY_HOME"):
            return Path(os.environ["FACTORY_HOME"])
        if self.home:
            return Path(self.home).expanduser()
        return Path.home() / ".local/share/factory" / self.name


def _strs(d: dict, key: str, where: str) -> tuple[str, ...] | None:
    if key not in d:
        return None
    v = d[key]
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, list) or not all(isinstance(i, str) and i for i in v):
        raise ConfigError(f"{where}.{key} must be a string or a list of strings")
    return tuple(v)


def _dict(d: dict, key: str, where: str) -> dict[str, str] | None:
    if key not in d:
        return None
    v = d[key] or {}
    if not isinstance(v, dict):
        raise ConfigError(f"{where}.{key} must be a mapping")
    return {str(k): str(x) for k, x in v.items()}


def _known(d: dict, keys: set[str], where: str) -> None:
    extra = sorted(set(d) - keys)
    if extra:
        raise ConfigError(f"{where}: unknown key(s) {', '.join(extra)}")


def parse(data: dict | None, default_name: str = "default") -> Config:
    d = data or {}
    if not isinstance(d, dict):
        raise ConfigError(f"{CONFIG_PATH} must be a mapping")
    _known(d, {f for f in Config.__dataclass_fields__}, CONFIG_PATH)
    kw: dict = {"name": str(d.get("name") or default_name)}
    for key in ("home", "session_log", "trunk"):
        if d.get(key) is not None:
            kw[key] = str(d[key])
    if d.get("wiki") is not None:
        wiki = d["wiki"]
        if (not isinstance(wiki, str) or not wiki or Path(wiki).is_absolute()
                or ".." in Path(wiki).parts):
            raise ConfigError("wiki must be a repository-relative directory")
        kw["wiki"] = wiki
    for key in ("plans", "exclude", "test_paths", "guidance", "unit_tests", "lockfiles", "denied_commands",
                "dependency_sources"):
        v = _strs(d, key, CONFIG_PATH)
        if v is not None:
            kw[key] = v
    for pat in kw.get("denied_commands", ()):
        _regex(pat, "denied_commands")
    for key in ("models", "max_steps"):
        v = _dict(d, key, CONFIG_PATH)
        if v is None:
            continue
        unknown = sorted(set(v) - set(ROLES))
        if unknown:
            raise ConfigError(f"{key}: unknown role(s) {', '.join(unknown)} (roles: {', '.join(ROLES)})")
        if key == "max_steps":
            if not all(x.isdigit() and int(x) > 0 for x in v.values()):
                raise ConfigError("max_steps values must be positive integers")
            v = {k: int(x) for k, x in v.items()}
        kw[key] = v
    if "plan_flows" in d:
        plan_flows = d["plan_flows"]
        if not isinstance(plan_flows, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                                       for k, v in plan_flows.items()):
            raise ConfigError("plan_flows must map plan names to flow names")
        kw["plan_flows"] = dict(plan_flows)
    if d.get("security") is not None:
        security = d["security"]
        if not isinstance(security, dict):
            raise ConfigError("security must be a mapping")
        _known(security, set(SecurityConfig.__dataclass_fields__), "security")
        values = {}
        for key in ("guarded_paths", "allow_secrets"):
            if key not in security:
                continue
            globs = security[key]
            if not isinstance(globs, list) or not all(isinstance(p, str) and p for p in globs):
                raise ConfigError(f"security.{key} must be a list of path globs")
            values[key] = tuple(globs)
        threat_model = security.get("threat_model")
        if threat_model is not None:
            if (not isinstance(threat_model, str) or not threat_model or Path(threat_model).is_absolute()
                    or ".." in Path(threat_model).parts):
                raise ConfigError("security.threat_model must be a repository-relative path")
            values["threat_model"] = threat_model
        kw["security"] = SecurityConfig(**values)
    if d.get("deploy") is not None:
        deploy = d["deploy"]
        if not isinstance(deploy, dict):
            raise ConfigError("deploy must be a mapping")
        _known(deploy, set(DeployConfig.__dataclass_fields__), "deploy")
        if deploy.get("provider") != "hetzner":
            raise ConfigError("deploy.provider must be hetzner")
        name = deploy.get("name", "factory-devbox")
        if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9-]{1,63}", name):
            raise ConfigError("deploy.name must be 1-63 lowercase letters, digits and hyphens")
        engine = deploy.get("engine")
        if engine not in (None, "terraform", "tofu"):
            raise ConfigError("deploy.engine must be terraform or tofu")
        ssh_from = _strs(deploy, "ssh_from", "deploy")
        values = {
            "provider": "hetzner",
            "name": name,
            "server_type": str(deploy.get("server_type") or "cx33"),
            "location": str(deploy.get("location") or "fsn1"),
            "image": str(deploy.get("image") or "ubuntu-24.04"),
            "ssh_key": str(deploy.get("ssh_key") or "~/.ssh/id_ed25519.pub"),
            "engine": engine,
        }
        if ssh_from is not None:
            values["ssh_from"] = ssh_from
        kw["deploy"] = DeployConfig(**values)
    if d.get("land") is not None:
        land = d["land"]
        if not isinstance(land, dict):
            raise ConfigError("land must be a mapping")
        _known(land, {"release", "method", "max_holds", "require_checks", "max_fixes", "fix_max_cost",
                      "fix_parallel"}, "land")
        release = str(land.get("release") or "main")
        method = land.get("method", "squash")
        if method not in ("squash", "merge", "rebase"):
            raise ConfigError("land.method must be squash, merge or rebase")
        max_holds = land.get("max_holds", 2)
        if type(max_holds) is not int or max_holds < 0:
            raise ConfigError("land.max_holds must be a non-negative integer")
        require_checks = land.get("require_checks", True)
        if type(require_checks) is not bool:
            raise ConfigError("land.require_checks must be a boolean")
        max_fixes = land.get("max_fixes", 2)
        if type(max_fixes) is not int or max_fixes < 0:
            raise ConfigError("land.max_fixes must be a non-negative integer")
        fix_max_cost = land.get("fix_max_cost", 3.0)
        if type(fix_max_cost) not in (int, float) or not math.isfinite(fix_max_cost) or fix_max_cost <= 0:
            raise ConfigError("land.fix_max_cost must be a positive number")
        fix_parallel = land.get("fix_parallel", 2)
        if type(fix_parallel) is not int or fix_parallel <= 0:
            raise ConfigError("land.fix_parallel must be a positive integer")
        trunk = kw.get("trunk")
        if trunk is None:
            raise ConfigError("land needs trunk: the branch factory PRs target and factory land merges into")
        if release == trunk:
            raise ConfigError(f"land.release must differ from trunk ({trunk}): "
                              "landing would merge into the release branch unattended")
        kw["land"] = LandConfig(release=release, method=method, max_holds=max_holds,
                                require_checks=require_checks, max_fixes=max_fixes,
                                fix_max_cost=float(fix_max_cost), fix_parallel=fix_parallel)
    if d.get("web") is not None:
        web = d["web"]
        if not isinstance(web, dict):
            raise ConfigError("web must be a mapping")
        _known(web, set(WebConfig.__dataclass_fields__), "web")
        values = {}
        for key in ("allow", "block"):
            if key not in web:
                continue
            patterns = web[key]
            if not isinstance(patterns, list) or not all(isinstance(p, str) and p for p in patterns):
                raise ConfigError(f"web.{key} must be a list of host or URL globs")
            values[key] = tuple(patterns)
        for key in ("max_fetches", "max_searches"):
            if key not in web:
                continue
            limit = web[key]
            if type(limit) is not int or limit <= 0:
                raise ConfigError(f"web.{key} must be a positive integer")
            values[key] = limit
        search = web.get("search")
        if search is not None:
            if not isinstance(search, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                                       for k, v in search.items()):
                raise ConfigError("web.search must be a mapping of string settings")
            engine = search.get("engine")
            if engine not in {"searxng", "brave", "exa", "tavily"}:
                raise ConfigError("web.search.engine must be one of: searxng, brave, exa, tavily")
            _known(search, {"engine", "url"} if engine == "searxng" else {"engine"}, "web.search")
            if engine == "searxng" and not search.get("url"):
                raise ConfigError("web.search.url is required for searxng")
            values["search"] = dict(search)
        kw["web"] = WebConfig(**values)
    from . import flows as F                                  # lazy: flows.py imports ConfigError from this module
    kw["flows"] = F.parse_flows(d.get("flows") or {})
    if "flows" in d and not d.get("flow"):
        raise ConfigError(f"flow is required when flows is set (flows: {', '.join(sorted(kw['flows']))})")
    kw["flow"] = str(d.get("flow") or "default")
    if kw["flow"] not in kw["flows"] and kw["flow"] != "fix":
        raise ConfigError(f"flow: unknown flow {kw['flow']} (flows: {', '.join(sorted(kw['flows']))})")
    for plan, name in kw.get("plan_flows", {}).items():
        if name not in kw["flows"] and name != "fix":
            raise ConfigError(f"plan_flows.{plan}: unknown flow {name} "
                              f"(flows: {', '.join(sorted(kw['flows']))})")
    if d.get("e2e") is not None:
        e = d["e2e"]
        if not isinstance(e, dict) or not e.get("dir"):
            raise ConfigError("e2e must be a mapping with at least `dir`")
        _known(e, {"dir", "language", "run_new", "run_all", "run_all_when"}, "e2e")
        lang = e.get("language", "rust")
        if lang not in E2E_LANGUAGES:
            raise ConfigError(f"e2e.language must be one of {E2E_LANGUAGES}")
        when = _strs(e, "run_all_when", "e2e") or ()
        for pat in when:
            _regex(pat, "e2e.run_all_when")
        kw["e2e"] = E2E(dir=str(e["dir"]).rstrip("/") + "/", language=lang, run_new=e.get("run_new"),
                        run_all=e.get("run_all"), run_all_when=when)
    if d.get("sandbox") is not None:
        s = d["sandbox"]
        if not isinstance(s, dict):
            raise ConfigError("sandbox must be a mapping")
        fields = SandboxConfig.__dataclass_fields__
        _known(s, set(fields), "sandbox")
        skw = {}
        for key in ("ro_binds", "rw_binds", "hide", "path", "cache_dirs"):
            v = _strs(s, key, "sandbox")
            if v is not None:
                skw[key] = v
        for key in ("env", "offline_env"):
            v = _dict(s, key, "sandbox")
            if v is not None:
                skw[key] = v
        for key in ("image", "mount"):
            if s.get(key) is not None:
                skw[key] = str(s[key])
        kw["sandbox"] = SandboxConfig(**skw)
    return Config(**kw)


def _regex(pat: str, where: str) -> None:
    try:
        re.compile(pat)
    except re.error as e:
        raise ConfigError(f"{where}: invalid regex {pat!r}: {e}") from None


def load(root: Path) -> Config:
    """The project's config (defaults when the file is absent). `name` defaults to the repo directory."""
    path = root / CONFIG_PATH
    data = yaml.safe_load(path.read_text()) if path.is_file() else None
    return parse(data, default_name=root.name)
