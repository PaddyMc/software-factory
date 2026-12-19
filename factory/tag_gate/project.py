"""Materialize and score the tag gate's self-contained notes project."""

from __future__ import annotations

import copy
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

import yaml

from .. import config as C
from ..verification import PASS, classify

NOTES = Path(__file__).resolve().parent / "notes"
REPO = NOTES / "repo"
HIDDEN = NOTES / "hidden"

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "Factory Tag Gate",
    "GIT_AUTHOR_EMAIL": "tag-gate@factory.invalid",
    "GIT_COMMITTER_NAME": "Factory Tag Gate",
    "GIT_COMMITTER_EMAIL": "tag-gate@factory.invalid",
    # Newer Git renders zero-offset %aI/%cI dates with a Z suffix, which Python 3.10
    # cannot parse. This non-zero offset represents the same fixed midnight-UTC instant.
    "GIT_AUTHOR_DATE": "2026-01-01T01:00:00+01:00",
    "GIT_COMMITTER_DATE": "2026-01-01T01:00:00+01:00",
}


@dataclass(frozen=True)
class CommandResult:
    cmd: str
    outcome: str
    output: str


@dataclass(frozen=True)
class HiddenScore:
    commands: tuple[CommandResult, ...]

    @property
    def passed(self) -> bool:
        return all(command.outcome == PASS for command in self.commands)


def _git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    return subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True,
                          check=True).stdout.strip()


def _merge(base: dict, overrides: dict) -> dict:
    """Recursively merge mappings without mutating either caller-owned value."""
    merged = copy.deepcopy(base)
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def materialize(dest: Path, config_overrides: dict) -> str:
    """Build a fresh deterministic origin and a dev checkout; return the base commit."""
    dest = Path(dest).absolute()
    notes = dest / "notes"
    origin = dest / "origin.git"
    dest.mkdir(parents=True)
    shutil.copytree(REPO, notes, symlinks=True)

    config_path = notes / C.CONFIG_PATH
    config = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    if not isinstance(config, dict) or not isinstance(config_overrides, dict):
        raise TypeError("the notes config and config_overrides must be mappings")
    config_path.write_text(yaml.safe_dump(_merge(config, config_overrides), sort_keys=True,
                                          default_flow_style=False), encoding="utf-8")

    _git(notes, "init", "-q", "-b", "dev")
    _git(notes, "add", "-A")
    env = {**os.environ, **_GIT_ENV}
    _git(notes, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "notes starting point", env=env)
    sha = _git(notes, "rev-parse", "HEAD")

    _git(dest, "init", "-q", "--bare", "-b", "main", str(origin))
    _git(notes, "remote", "add", "origin", str(origin))
    _git(notes, "push", "-q", "origin", "dev:main", "dev:dev")
    _git(notes, "branch", "--set-upstream-to=origin/dev", "dev")
    return sha


def score(origin: Path, ref: str, sandbox, commands) -> HiddenScore:
    """Run hidden commands against a disposable clone of ``origin`` at ``ref``."""
    origin = Path(origin).absolute()
    with tempfile.TemporaryDirectory(prefix="factory-tag-gate-") as scratch:
        worktree = Path(scratch) / "notes"
        _git(Path(scratch), "clone", "-q", "--no-checkout", str(origin), str(worktree))
        _git(worktree, "checkout", "-q", "--detach", ref)
        shutil.copytree(HIDDEN, worktree, dirs_exist_ok=True)
        box = sandbox(worktree)
        results = []
        for cmd in commands:
            result = box.run(cmd)
            results.append(CommandResult(cmd, classify(cmd, result.code, result.output), result.output))
        return HiddenScore(tuple(results))
