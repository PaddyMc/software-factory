"""Render, provision and bootstrap the configured devbox."""

from __future__ import annotations

import importlib.metadata
import json
import os
import shlex
import shutil
import subprocess
import time
from importlib import resources
from pathlib import Path

from . import version
from .config import Config, DeployConfig

MODULE_FILES = ("main.tf", "variables.tf", "outputs.tf", "cloud-init.yaml")
READY_TIMEOUT = 600
READY_INTERVAL = 5
SSH_CONNECT_TIMEOUT = 10


class DeployError(RuntimeError):
    pass


def render(cfg: Config, home: Path) -> Path:
    """Copy the module and its non-secret variables into `$FACTORY_HOME/deploy/NAME/`."""
    settings = cfg.deploy
    if settings is None:
        raise DeployError("no deploy: section in .factory/config.yaml")

    key_path = Path(settings.ssh_key).expanduser()
    if not key_path.is_file():
        raise DeployError(f"ssh key {key_path} not found: set deploy.ssh_key or create the key")
    try:
        public_key = key_path.read_text()
    except FileNotFoundError:
        raise DeployError(f"ssh key {key_path} not found: set deploy.ssh_key or create the key") from None

    root = Path(home).expanduser() / "deploy"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    root.chmod(0o700)
    box = root / settings.name
    box.mkdir(exist_ok=True, mode=0o700)
    box.chmod(0o700)

    module = resources.files("factory") / "templates" / "deploy" / "hetzner"
    for filename in MODULE_FILES:
        destination = box / filename
        destination.write_bytes((module / filename).read_bytes())
        destination.chmod(0o600)

    variables = {
        "name": settings.name,
        "server_type": settings.server_type,
        "location": settings.location,
        "image": settings.image,
        "ssh_from": list(settings.ssh_from),
        "ssh_public_key": public_key,
    }
    tfvars = box / "terraform.tfvars.json"
    tfvars.write_text(json.dumps(variables, indent=2) + "\n")
    tfvars.chmod(0o600)
    return box


def _find_engine(settings: DeployConfig, env: dict[str, str]) -> str:
    names = (settings.engine,) if settings.engine else ("terraform", "tofu")
    for name in names:
        if shutil.which(name, path=env.get("PATH")):
            return name
    raise DeployError("deploy needs terraform or tofu on PATH")


def _engine_step(engine: str, args: list[str], box: Path, env: dict[str, str],
                 *, capture: bool = False) -> subprocess.CompletedProcess:
    """Run one engine step, streaming it unless its JSON output is needed by the caller."""
    try:
        completed = subprocess.run([engine, *args], cwd=box, env=env, text=True,
                                   stdout=subprocess.PIPE if capture else None)
    except OSError as e:
        raise DeployError(f"{engine} {args[0]} failed: {e}") from None
    if completed.returncode:
        raise DeployError(f"{engine} {args[0]} failed (exit {completed.returncode})")
    return completed


def _provider_keys(root: Path, cfg: Config) -> list[str]:
    """The credentials used by every flow this checkout can run, without duplicates."""
    from . import agents                       # LangChain imports stay out of CLI startup

    keys = set()
    for flow in cfg.flows.values():
        for spec in agents.flow_models(root, flow, cfg).values():
            if key := agents.PROVIDER_KEYS.get(spec.split(":", 1)[0]):
                keys.add(key)
    return sorted(keys)


def _bootstrap_preflight(root: Path, cfg: Config, env: dict[str, str]) -> None:
    if not env.get("FACTORY_DEPLOY_GH_TOKEN"):
        raise DeployError("set FACTORY_DEPLOY_GH_TOKEN to a fine-grained GitHub token for this repository "
                          "first")
    for key in _provider_keys(root, cfg):
        if not env.get(key):
            raise DeployError(f"set {key} first")


def provision(cfg: Config, home: Path, *, root: Path | None = None, dry_run: bool = False,
              destroy: bool = False, yes: bool = False) -> str | None:
    """Run the configured engine and return the new box's IPv4 address, if it was applied."""
    settings = cfg.deploy
    if settings is None:
        raise DeployError("no deploy: section in .factory/config.yaml")

    env = os.environ.copy()
    engine = _find_engine(settings, env)
    if not env.get("HCLOUD_TOKEN"):
        raise DeployError("set HCLOUD_TOKEN to a Hetzner Cloud API token first")
    if not dry_run and not destroy:
        _bootstrap_preflight(root or Path.cwd(), cfg, env)
    if destroy and not yes:
        raise DeployError(f"this deletes {settings.name} and everything on it, including its board; "
                          "run again with --yes")

    env["TF_IN_AUTOMATION"] = "1"
    box = render(cfg, home)
    _engine_step(engine, ["init", "-input=false"], box, env)
    if dry_run:
        _engine_step(engine, ["plan", "-input=false"], box, env)
        return None
    if destroy:
        _engine_step(engine, ["destroy", "-input=false", "-auto-approve"], box, env)
        return None

    _engine_step(engine, ["apply", "-input=false", "-auto-approve"], box, env)
    output = _engine_step(engine, ["output", "-json"], box, env, capture=True)
    try:
        ipv4 = json.loads(output.stdout)["ipv4"]["value"]
    except (json.JSONDecodeError, KeyError, TypeError):
        raise DeployError(f"{engine} output -json returned no ipv4 address") from None
    if not isinstance(ipv4, str) or not ipv4:
        raise DeployError(f"{engine} output -json returned no ipv4 address")
    return ipv4


def _output(completed: subprocess.CompletedProcess) -> str:
    return "\n".join(part.strip() for part in (completed.stdout, completed.stderr) if part and part.strip())


def _ssh(box: Path, ipv4: str, command: str, *, stdin: str | None = None,
         check: bool = True) -> subprocess.CompletedProcess:
    """Run one remote shell command, with secrets supplied only through standard input."""
    args = ["ssh", "-T",
            "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=accept-new",
            "-o", f"UserKnownHostsFile={box / 'known_hosts'}",
            "-o", f"ConnectTimeout={SSH_CONNECT_TIMEOUT}",
            f"factory@{ipv4}", command]
    env = os.environ.copy()
    from .agents import PROVIDER_KEYS
    for key in ("HCLOUD_TOKEN", "FACTORY_DEPLOY_GH_TOKEN", *PROVIDER_KEYS.values()):
        env.pop(key, None)                 # even a SendEnv setting cannot forward them
    kwargs = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE, "text": True, "env": env}
    if stdin is None:
        kwargs["stdin"] = subprocess.DEVNULL
    else:
        kwargs["input"] = stdin
    try:
        completed = subprocess.run(args, **kwargs)
    except OSError as e:
        raise DeployError(f"ssh failed: {e}") from None
    if check and completed.returncode:
        detail = _output(completed)
        raise DeployError(f"ssh {command} failed (exit {completed.returncode})"
                          + (f": {detail}" if detail else ""))
    return completed


def _wait_until_ready(box: Path, ipv4: str) -> None:
    deadline = time.monotonic() + READY_TIMEOUT
    while True:
        probe = _ssh(box, ipv4, "test -f /var/lib/factory/cloud-init-done", check=False)
        if probe.returncode == 0:
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise DeployError("the box isn't ready after 10 minutes")
        time.sleep(min(READY_INTERVAL, remaining))


def _git_setting(root: Path, *args: str) -> str:
    try:
        completed = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                                   timeout=version._GIT_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise DeployError(f"can't read this checkout's git settings: {e}") from None
    value = completed.stdout.strip()
    if completed.returncode or not value:
        raise DeployError(f"deploy needs this checkout's git {' '.join(args)}")
    return value


def _factory_install(root: Path, remote_repo: str) -> str:
    """Install the deployed checkout editable, or this running factory at an immutable ref."""
    path = "$HOME/.local/bin:$PATH"
    if version.describe(root / "factory") is not None:
        return f'export PATH="{path}" && uv tool install --force --editable {remote_repo}'

    package = version._package_dir()
    commit = None
    if version.describe(package) is not None:
        commit = version._git(package.parent, "rev-parse", "HEAD")
    if commit:
        pin = commit
    else:
        try:
            pin = "v" + importlib.metadata.version("software-factory")
        except importlib.metadata.PackageNotFoundError:
            raise DeployError("can't determine the running factory's commit or version") from None
    source = shlex.quote(f"git+https://github.com/PaddyMc/software-factory.git@{pin}")
    return f'export PATH="{path}" && uv tool install --force {source}'


def bootstrap(root: Path, cfg: Config, home: Path, ipv4: str) -> None:
    """Bring a provisioned box up to date as its unprivileged `factory` user."""
    settings = cfg.deploy
    if settings is None:
        raise DeployError("no deploy: section in .factory/config.yaml")
    box = Path(home).expanduser() / "deploy" / settings.name
    remote_repo = f"$HOME/{shlex.quote(root.name)}"
    _wait_until_ready(box, ipv4)

    keys = _provider_keys(root, cfg)
    env_text = "".join(f"export {key}={shlex.quote(os.environ[key])}\n" for key in keys)
    _ssh(box, ipv4,
         "umask 077 && mkdir -p ~/.config/factory && cat > ~/.config/factory/env && "
         "chmod 600 ~/.config/factory/env", stdin=env_text)

    source_line = '[ -f "$HOME/.config/factory/env" ] && . "$HOME/.config/factory/env"'
    quoted_line = shlex.quote(source_line)
    _ssh(box, ipv4,
         f"grep -qxF {quoted_line} ~/.profile 2>/dev/null || "
         f"printf '%s\\n' {quoted_line} >> ~/.profile")

    _ssh(box, ipv4, "gh auth login --with-token", stdin=os.environ["FACTORY_DEPLOY_GH_TOKEN"] + "\n")
    _ssh(box, ipv4, "gh auth setup-git")
    name = _git_setting(root, "config", "--get", "user.name")
    email = _git_setting(root, "config", "--get", "user.email")
    _ssh(box, ipv4, f"git config --global user.name {shlex.quote(name)}")
    _ssh(box, ipv4, f"git config --global user.email {shlex.quote(email)}")

    origin = _git_setting(root, "remote", "get-url", "origin")
    trunk = cfg.trunk or _git_setting(root, "branch", "--show-current")
    exists = _ssh(box, ipv4, f"test -d {remote_repo}/.git", check=False)
    if exists.returncode == 0:
        quoted_trunk = shlex.quote(trunk)
        _ssh(box, ipv4,
             f"git -C {remote_repo} fetch origin {quoted_trunk} && "
             f"git -C {remote_repo} checkout {quoted_trunk} && "
             f"git -C {remote_repo} merge --ff-only origin/{quoted_trunk}")
    elif exists.returncode == 1:
        _ssh(box, ipv4,
             f"git clone --branch {shlex.quote(trunk)} {shlex.quote(origin)} {remote_repo}")
    else:
        detail = _output(exists)
        raise DeployError(f"ssh couldn't inspect {remote_repo} (exit {exists.returncode})"
                          + (f": {detail}" if detail else ""))

    _ssh(box, ipv4, _factory_install(root, remote_repo))
    sandbox = _ssh(box, ipv4, "bwrap --ro-bind / / --dev /dev true", check=False)
    if sandbox.returncode:
        raise DeployError(f"bubblewrap can't run on the box: {_output(sandbox)}")
    _ssh(box, ipv4, f'export PATH="$HOME/.local/bin:$PATH" && cd {remote_repo} && factory sync')
