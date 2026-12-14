"""Render and provision the configured devbox with Terraform or OpenTofu."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from importlib import resources
from pathlib import Path

from .config import Config, DeployConfig

MODULE_FILES = ("main.tf", "variables.tf", "outputs.tf", "cloud-init.yaml")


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


def provision(cfg: Config, home: Path, *, dry_run: bool = False, destroy: bool = False,
              yes: bool = False) -> str | None:
    """Run the configured engine and return the new box's IPv4 address, if it was applied."""
    settings = cfg.deploy
    if settings is None:
        raise DeployError("no deploy: section in .factory/config.yaml")

    env = os.environ.copy()
    engine = _find_engine(settings, env)
    if not env.get("HCLOUD_TOKEN"):
        raise DeployError("set HCLOUD_TOKEN to a Hetzner Cloud API token first")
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
