"""Render the configured devbox module without running Terraform or OpenTofu."""

from __future__ import annotations

import json
from importlib import resources
from pathlib import Path

from .config import Config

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
