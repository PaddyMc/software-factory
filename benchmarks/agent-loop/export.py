#!/usr/bin/env python3
"""Rebuild native bench cases from pinned Git objects, without network access.

The case directory supplies the contract, checks and stable manifest. ``repo/``
is extracted from its base commit; ``solution/`` contains only changed, selected
paths from the reference commit. No checkout or Git metadata is copied.
"""

from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys

import yaml

_COMMIT = re.compile(r"[0-9a-f]{40}")
_STATIC_SKIP = {"repo", "solution"}


class ExportError(RuntimeError):
    """A recorded prerequisite or extraction rule cannot be replayed."""


def _git(repo: Path, *args: str) -> bytes:
    result = subprocess.run(["git", *args], cwd=repo, capture_output=True)
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise ExportError(f"git {' '.join(args)} failed in {repo}: {detail}")
    return result.stdout


def _matches(path: str, rules: tuple[str, ...]) -> bool:
    return any(path == rule or path.startswith(rule.rstrip("/") + "/") for rule in rules)


def _safe_path(path: str) -> Path:
    pure = PurePosixPath(path)
    if pure.is_absolute() or not path or any(part in ("", ".", "..") for part in pure.parts):
        raise ExportError(f"unsafe path in recorded Git tree: {path!r}")
    return Path(*pure.parts)


def _tree(repo: Path, sha: str, rules: tuple[str, ...], changed: set[str] | None = None) -> dict[str, tuple[str, bytes]]:
    entries: dict[str, tuple[str, bytes]] = {}
    raw = _git(repo, "ls-tree", "-r", "-z", sha)
    for record in raw.split(b"\0"):
        if not record or b"\t" not in record:
            continue
        metadata, raw_path = record.split(b"\t", 1)
        fields = metadata.split()
        if len(fields) != 3:
            raise ExportError(f"cannot parse Git tree entry at {sha}: {record!r}")
        mode, kind = fields[0].decode("ascii"), fields[1].decode("ascii")
        path = os.fsdecode(raw_path)
        if kind != "blob" or not _matches(path, rules) or (changed is not None and path not in changed):
            continue
        _safe_path(path)
        try:
            content = _git(repo, "show", f"{sha}:{path}")
        except ExportError as error:
            raise ExportError(f"missing Git blob for {path} at {sha}: {error}") from None
        entries[path] = (mode, content)
    return entries


def _write_tree(root: Path, entries: dict[str, tuple[str, bytes]]) -> None:
    root.mkdir(parents=True)
    for name, (mode, content) in sorted(entries.items()):
        path = root / _safe_path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        if mode == "120000":
            path.symlink_to(os.fsdecode(content))
        elif mode in ("100644", "100755"):
            path.write_bytes(content)
            path.chmod(0o755 if mode == "100755" else 0o644)
        else:
            raise ExportError(f"unsupported Git mode {mode} for {name}")


def _heldout_digest(case_dir: Path) -> str:
    digest = hashlib.sha256()
    hidden = case_dir / "hidden"
    for path in sorted(hidden.rglob("*")):
        if path.is_file():
            digest.update(path.relative_to(hidden).as_posix().encode("utf-8"))
            digest.update(b"\0")
            digest.update(path.read_bytes())
            digest.update(b"\0")
    return digest.hexdigest()


def _manifests(suite: Path) -> list[tuple[Path, dict]]:
    if not suite.is_dir():
        raise ExportError(f"case suite is missing: {suite}")
    found = []
    for case_dir in sorted(suite.iterdir()):
        if not case_dir.is_dir() or not (case_dir / "case.yaml").is_file():
            continue
        try:
            manifest = yaml.safe_load((case_dir / "manifest.yaml").read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as error:
            raise ExportError(f"{case_dir.name}: cannot read manifest.yaml: {error}") from None
        if not isinstance(manifest, dict):
            raise ExportError(f"{case_dir.name}: manifest.yaml must be a mapping")
        for key in ("base", "reference"):
            sha = manifest.get(key)
            if not isinstance(sha, str) or not _COMMIT.fullmatch(sha):
                raise ExportError(f"{case_dir.name}: manifest.{key} must be a full Git commit SHA")
        rules = manifest.get("extraction")
        if not isinstance(rules, list) or not rules or not all(isinstance(rule, str) and rule for rule in rules):
            raise ExportError(f"{case_dir.name}: manifest.extraction must be a non-empty list of paths")
        if manifest.get("heldout") != _heldout_digest(case_dir):
            raise ExportError(f"{case_dir.name}: manifest.heldout does not match hidden/")
        found.append((case_dir, manifest))
    if not found:
        raise ExportError(f"no native cases found in {suite}")
    return found


def export(repo: Path | str, suite: Path | str, destination: Path | str) -> list[Path]:
    """Export every case in ``suite`` and return the destination case directories.

    All required commit identities are checked before the destination is written.
    A full local clone is therefore the only source prerequisite; this function
    never fetches and never invokes a model.
    """
    repo, suite, destination = Path(repo), Path(suite), Path(destination)
    manifests = _manifests(suite)
    for case_dir, manifest in manifests:
        for key in ("base", "reference"):
            sha = manifest[key]
            result = subprocess.run(["git", "cat-file", "-e", f"{sha}^{{commit}}"],
                                    cwd=repo, capture_output=True)
            if result.returncode:
                raise ExportError(
                    f"{case_dir.name}: missing Git object {sha} ({key}); "
                    "export requires a full local clone containing the pinned commits")

    if destination.exists() and any(destination.iterdir()):
        raise ExportError(f"export destination is not empty: {destination}")
    destination.mkdir(parents=True, exist_ok=True)
    exported = []
    for case_dir, manifest in manifests:
        base, reference = manifest["base"], manifest["reference"]
        parent = _git(repo, "rev-parse", f"{reference}^1").decode("ascii").strip()
        if parent != base:
            raise ExportError(
                f"{case_dir.name}: reference {reference} has first parent {parent}, not pinned base {base}")
        rules = tuple(manifest["extraction"])
        changed = set(os.fsdecode(name) for name in
                      _git(repo, "diff", "--name-only", "-z", base, reference).split(b"\0") if name)
        base_tree = _tree(repo, base, rules)
        solution_tree = _tree(repo, reference, rules, changed)
        missing = sorted(path for path in changed if _matches(path, rules) and path not in solution_tree)
        if missing:
            raise ExportError(
                f"{case_dir.name}: reference deletes selected paths, which an overlay cannot represent: "
                + ", ".join(missing))

        target = destination / case_dir.name
        shutil.copytree(case_dir, target, symlinks=True,
                        ignore=lambda directory, names: sorted(set(names) & _STATIC_SKIP))
        _write_tree(target / "repo", base_tree)
        _write_tree(target / "solution", solution_tree)
        exported.append(target)
    return exported


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", type=Path, help="full local clone containing the pinned objects")
    parser.add_argument("suite", type=Path, help="native case skeletons and manifests")
    parser.add_argument("destination", type=Path, help="empty export destination")
    args = parser.parse_args(argv)
    try:
        exported = export(args.repo, args.suite, args.destination)
    except ExportError as error:
        print(f"export: {error}", file=sys.stderr)
        return 1
    for path in exported:
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
