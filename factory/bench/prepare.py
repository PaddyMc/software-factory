"""Prepare checked holdout cases from local SWE-rebench leaderboard rows."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import yaml

from . import cases, mine, swe_rebench

GUIDANCE = (
    "The environment is installed and offline. Your sandbox shell starts in /testbed. Write the "
    "files the issue names there, and add one passing test at test_factory_issue.py that names "
    "the behaviour you changed; run your contract's verification command before you finish. The "
    "repository's own test suite is held back as the benchmark's hidden tests.\n"
)
DATA_SUFFIXES = (".json", ".png", ".csv", ".txt", ".md", ".jpg", ".jpeg", ".pkl",
                 ".yml", ".yaml", ".toml")
CONDA_BIN = "/opt/miniconda3/envs/testbed/bin"


class PrepareError(RuntimeError):
    """The source or output suite cannot be prepared."""


class RowError(RuntimeError):
    """One leaderboard row is unusable, with a reason safe to record."""


@dataclass(frozen=True)
class Patch:
    text: str
    paths: tuple[str, ...]


def case_id(instance: str) -> str:
    ident = "rebench-" + re.sub(r"[^a-z0-9]+", "-", instance.lower()).strip("-")
    if len(ident) > 64:
        ident = ident[:55] + "-" + hashlib.sha256(instance.encode()).hexdigest()[:8]
    return ident


def _rows(source: Path) -> tuple[list[dict], str]:
    try:
        raw = source.read_bytes()
    except OSError as e:
        raise PrepareError(f"cannot read {source}: {e}") from None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        raise PrepareError(f"{source} is not UTF-8 JSON: {e}") from None
    try:
        document = json.loads(text)
        if isinstance(document, list):
            rows = document
        elif isinstance(document, dict):
            rows = [document]                 # one JSONL record is valid JSON too
        else:
            raise PrepareError(f"{source} must hold a JSON list or JSONL objects")
    except json.JSONDecodeError:
        rows = []
        for number, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as e:
                raise PrepareError(f"{source}:{number}: invalid JSONL: {e}") from None
    if not all(isinstance(row, dict) for row in rows):
        raise PrepareError(f"{source}: every leaderboard row must be a JSON object")
    return rows, hashlib.sha256(raw).hexdigest()


def _test_ids(row: dict, key: str) -> list[str]:
    value = row.get(key)
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError as e:
            raise RowError(f"{key} is not a JSON-encoded list: {e}") from None
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise RowError(f"{key} must be a list of test ids")
    if key == "FAIL_TO_PASS" and not value:
        raise RowError("FAIL_TO_PASS is empty: no fail-to-pass tests")
    return list(value)


def _patch_result(patch: str, *args: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["git", "apply", *args, "-"], input=patch,
                              capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RowError(f"could not inspect patch: {e}") from None


def _safe_path(path: str) -> bool:
    pure = PurePosixPath(path)
    return bool(path) and not pure.is_absolute() and all(
        part not in ("", ".", "..", ".git") for part in pure.parts)


def _patch(row: dict, key: str) -> Patch:
    text = row.get(key)
    if not isinstance(text, str) or not text.strip():
        raise RowError(f"{key} is empty or is not a unified diff")
    summary = _patch_result(text, "--summary")
    if summary.returncode:
        detail = (summary.stdout + summary.stderr).strip()
        raise RowError(f"{key} is not a valid patch: {detail}")
    operations = [line.strip() for line in summary.stdout.splitlines()]
    if any(line.startswith("delete mode ") for line in operations):
        raise RowError(f"{key} deletes a file")
    if any(line.startswith("rename ") for line in operations):
        raise RowError(f"{key} renames a file")
    if "GIT binary patch" in text or re.search(r"^Binary files .* differ$", text, re.M):
        raise RowError(f"{key} binary-patches a file")
    numbered = _patch_result(text, "--numstat", "-z")
    if numbered.returncode:
        detail = (numbered.stdout + numbered.stderr).strip()
        raise RowError(f"{key} is not a valid patch: {detail}")
    paths = []
    for record in numbered.stdout.split("\0"):
        if not record:
            continue
        fields = record.split("\t", 2)
        if len(fields) != 3:
            raise RowError(f"{key} has an unreadable numstat record")
        added, deleted, path = fields
        if added == "-" or deleted == "-":
            raise RowError(f"{key} binary-patches a file")
        if not _safe_path(path):
            raise RowError(f"{key} uses unsafe repository path {path!r}")
        paths.append(path)
    if not paths:
        raise RowError(f"{key} adds or changes no files")
    return Patch(text, tuple(dict.fromkeys(paths)))


def _docker(args: list[str], timeout: int = 300) -> subprocess.CompletedProcess:
    executable = shutil.which("docker")
    if executable is None:
        raise RowError("docker is required to inspect or pull the row's image")
    try:
        return subprocess.run([executable, *args], capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise RowError(f"docker image command failed: {e}") from None


def _output(result: subprocess.CompletedProcess) -> str:
    return (result.stdout + result.stderr).decode("utf-8", errors="replace").strip()


def _inspect(image: str) -> tuple[subprocess.CompletedProcess, int]:
    result = _docker(["image", "inspect", image], timeout=60)
    size = 0
    if result.returncode == 0:
        try:
            document = json.loads(result.stdout)
            metadata = document[0] if isinstance(document, list) else document
            size = int(metadata.get("Size") or 0)
        except (AttributeError, IndexError, TypeError, ValueError, json.JSONDecodeError):
            size = 0
    return result, size


def _ensure_image(image: str) -> int:
    inspected, size = _inspect(image)
    if inspected.returncode == 0:
        return size
    pulled = _docker(["pull", image], timeout=3600)
    if pulled.returncode:
        raise RowError(f"docker pull failed for image {image}: {_output(pulled)}")
    inspected, size = _inspect(image)
    if inspected.returncode:
        raise RowError(f"image {image} cannot be inspected after docker pull: {_output(inspected)}")
    return size


def _image_run(image: str, command: list[str], timeout: int = 300) -> subprocess.CompletedProcess:
    return _docker(["run", "--rm", "--pull", "never", "--network", "none",
                    "--entrypoint", "", image, *command], timeout=timeout)


def _head(image: str, base_commit: str) -> None:
    result = _image_run(image, ["git", "-c", "safe.directory=/testbed", "-C", "/testbed",
                                "rev-parse", "--verify", "HEAD"])
    if result.returncode:
        raise RowError(f"/testbed is not a git checkout or repository: {_output(result)}")
    head = result.stdout.decode("utf-8", errors="replace").strip()
    if not base_commit or head != base_commit:
        raise RowError(f"/testbed HEAD commit {head!r} is not the row's base_commit {base_commit!r}")


def _path_exists(image: str, path: str, *, directory: bool = False) -> bool:
    command = ["sh", "-c", 'test -d "$1"', "factory-probe", path] if directory \
        else ["test", "-e", path]
    result = _image_run(image, command)
    if result.returncode in (0, 1):
        return result.returncode == 0
    raise RowError(f"could not inspect {path} in image {image}: {_output(result)}")


def _repository(image: str, destination: Path) -> None:
    for path in ("/testbed/.factory", "/testbed/docs/plans"):
        if _path_exists(image, path):
            raise RowError(f"the repository already has {path.removeprefix('/testbed/')}")
    listed = _image_run(image, ["git", "-c", "safe.directory=/testbed", "-C", "/testbed",
                                "ls-files", "--cached", "--others", "--exclude-standard", "-z"])
    if listed.returncode:
        raise RowError(f"could not list /testbed repository files: {_output(listed)}")
    paths = [os.fsdecode(path) for path in listed.stdout.split(b"\0") if path]
    if not paths:
        raise RowError("the /testbed repository has no files")
    for relative in paths:
        if not _safe_path(relative):
            raise RowError(f"the repository lists unsafe path {relative!r}")
    # Stream exactly the same listing through one archive so executable bits and symlinks survive.
    script = ("git -c safe.directory=/testbed -C /testbed ls-files --cached --others "
              "--exclude-standard -z | tar -cf - --null --verbatim-files-from --files-from=-")
    archived = _docker(["run", "--rm", "--pull", "never", "--network", "none",
                        "--workdir", "/testbed", "--entrypoint", "", image, "sh", "-c", script])
    if archived.returncode:
        raise RowError(f"could not archive /testbed repository files: {_output(archived)}")
    destination.mkdir(parents=True, exist_ok=True)
    try:
        with tarfile.open(fileobj=io.BytesIO(archived.stdout), mode="r:*") as archive:
            members = archive.getmembers()
            names = [member.name for member in members]
            if len(names) != len(paths) or set(names) != set(paths):
                raise RowError("the repository archive does not match git ls-files")
            archive.extractall(destination, members=members, filter="data")
    except (tarfile.TarError, OSError, ValueError) as e:
        raise RowError(f"could not unpack the /testbed repository: {e}") from None


def _clean_patch_targets(image: str, work: Path, paths: tuple[str, ...]) -> None:
    """Patches are against base_commit, not unrelated working-tree edits."""
    for relative in paths:
        target = work / relative
        result = _image_run(image, ["git", "-c", "safe.directory=/testbed", "-C", "/testbed",
                                    "show", f"HEAD:{relative}"])
        if result.returncode:
            if target.is_symlink() or target.is_file():
                target.unlink()
            elif target.is_dir():
                shutil.rmtree(target)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(result.stdout)


def _apply_patch(image: str, base: Path, patch: Patch, destination: Path, key: str) -> None:
    with tempfile.TemporaryDirectory(prefix="apply-", dir=base.parent) as directory:
        work = Path(directory) / "repo"
        shutil.copytree(base, work, symlinks=True)
        _clean_patch_targets(image, work, patch.paths)
        try:
            result = subprocess.run(["git", "apply", "--binary", "--whitespace=nowarn", "-"],
                                    cwd=work, input=patch.text, capture_output=True, text=True,
                                    timeout=120)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise RowError(f"could not apply {key}: {e}") from None
        if result.returncode:
            raise RowError(f"{key} does not apply at base_commit: "
                           f"{(result.stdout + result.stderr).strip()}")
        for relative in patch.paths:
            source = work / relative
            if not source.is_file():
                raise RowError(f"{key} does not leave a file at {relative}")
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)


def _case_document(row: dict, ident: str, image: str, fail_to_pass: list[str],
                   pass_to_pass: list[str], hidden: str, conda: bool) -> dict:
    instance = row["instance_id"]
    repository = re.sub(r"-\d+$", "", instance).replace("__", "/", 1)
    sandbox = {"image": image, "mount": "/testbed", "path": [CONDA_BIN] if conda else [],
               "env": {}}
    return {
        "title": f"{repository}: {instance}",
        "kind": "swe-rebench",
        "requires": [],
        "swe_rebench": {
            "instance": instance,
            "image": image,
            "created_at": row["created_at"],
            "fail_to_pass": fail_to_pass,
            "pass_to_pass": pass_to_pass,
        },
        "config": {
            "test_paths": ["test_factory_issue.py"],
            "unit_tests": [],
            "dependency_sources": [],
            "guidance": [".factory/guidance.md"],
            "sandbox": sandbox,
        },
        "contract": {
            "id": f"{ident}-t01",
            "goal": f"Make the change .factory/issue.md asks for in {repository}, with a test that shows it",
            "spec_refs": [".factory/issue.md"],
            "depends_on": [],
            "non_goals": ["Changing behaviour the issue doesn't ask to change",
                          "Editing or deleting existing tests to make them pass"],
            "acceptance": [
                "The behaviour .factory/issue.md asks for is implemented",
                "test_factory_issue.py has a test that fails on the base commit and passes with the change",
                "Existing tests of the code you changed still pass",
            ],
            "verification": [f"{row['test_cmd']} test_factory_issue.py"],
            "risk": "medium",
        },
        "hidden": [hidden],
    }


def _build_case(row: dict, ident: str, staged: Path) -> tuple[cases.Case, int]:
    parser = row.get("install_config")
    if not isinstance(parser, dict) or parser.get("log_parser") != "parse_log_pytest":
        raise RowError("install_config.log_parser is not parse_log_pytest")
    image = row.get("docker_image")
    if not isinstance(image, str) or not image.strip():
        raise RowError("the row has no docker image to inspect or pull")
    fail_to_pass = _test_ids(row, "FAIL_TO_PASS")
    pass_to_pass = _test_ids(row, "PASS_TO_PASS")
    gold = _patch(row, "patch")
    tests = _patch(row, "test_patch")
    for key in ("instance_id", "created_at", "problem_statement", "test_cmd"):
        if not isinstance(row.get(key), str) or not row[key]:
            raise RowError(f"{key} is missing or is not a string")
    if ident != case_id(row["instance_id"]):
        raise RowError("instance_id does not match its prepared case id")

    size = _ensure_image(image)
    base_commit = row.get("base_commit")
    _head(image, base_commit if isinstance(base_commit, str) else "")
    work = staged.parent / "work"
    _repository(image, work)
    conda = _path_exists(image, CONDA_BIN, directory=True)

    shutil.copytree(work, staged / "repo", symlinks=True)
    factory = staged / "repo" / ".factory"
    factory.mkdir()
    (factory / "issue.md").write_bytes(row["problem_statement"].encode("utf-8"))
    (factory / "guidance.md").write_text(GUIDANCE, encoding="utf-8")
    _apply_patch(image, work, tests, staged / "hidden", "test_patch")
    _apply_patch(image, work, gold, staged / "solution", "patch")

    hidden_paths = sorted(path for path in tests.paths
                          if not path.lower().endswith(DATA_SUFFIXES))
    hidden = row["test_cmd"].rstrip()
    if hidden_paths:
        hidden += " " + shlex.join(hidden_paths)
    document = _case_document(row, ident, image, fail_to_pass, pass_to_pass, hidden, conda)
    (staged / "case.yaml").write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
    return cases.load_case(staged), size


def _report_matches(path: Path, source_sha256: str, month: str, instances: list[str]) -> dict | None:
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(report, dict) or report.get("source_sha256") != source_sha256 \
            or report.get("month") != month or report.get("instances", []) != instances:
        return None
    if not (path.parent / "suite.yaml").is_file():
        return None
    if not all((path.parent / ident / "case.yaml").is_file() for ident in report.get("cases", [])):
        return None
    return report


def _write_report(out: Path, report: dict) -> None:
    text = json.dumps(report, indent=2, sort_keys=True) + "\n"
    path = out / "prepare.json"
    if path.is_file() and path.read_text(encoding="utf-8") == text:
        return
    temporary = out / ".prepare.json.tmp"
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def prepare(source: Path, month: str, out: Path, instances: list[str] | None = None) -> int:
    """Build and check every selected row, atomically publishing only sound cases."""
    source, out = Path(source), Path(out)
    instances = list(instances or [])
    if not re.fullmatch(r"\d{4}-(?:0[1-9]|1[0-2])", month):
        raise PrepareError("month must be YYYY-MM")
    rows, source_sha256 = _rows(source)
    previous_report = _report_matches(out / "prepare.json", source_sha256, month, instances)
    if previous_report is not None and not previous_report.get("refused"):
        return 0
    month_rows = [row for row in rows
                  if isinstance(row.get("created_at"), str) and row["created_at"].startswith(month)]
    if instances:
        by_instance = {row.get("instance_id"): row for row in rows
                       if isinstance(row.get("instance_id"), str)}
        selected = [by_instance[instance] for instance in instances if instance in by_instance]
    else:
        selected = month_rows

    try:
        previous, records = mine._existing_manifest(out)
    except mine.MineError as e:
        raise PrepareError(str(e)) from None
    source_instances = {row.get("instance_id") for row in rows
                        if isinstance(row.get("instance_id"), str)}
    refused = {instance: "instance id is not present in the source"
               for instance in instances if instance not in source_instances}
    written, image_sizes = [], {}
    seen = {}
    out.parent.mkdir(parents=True, exist_ok=True)
    for number, row in enumerate(selected, 1):
        instance = row.get("instance_id")
        if not isinstance(instance, str) or not instance:
            refused[f"<row {number}>"] = "instance_id is missing or is not a string"
            continue
        ident = case_id(instance)
        if ident in seen:
            refused[instance] = f"case id {ident} is already used by {seen[ident]}"
            continue
        seen[ident] = instance
        try:
            with tempfile.TemporaryDirectory(prefix=".factory-prepare-", dir=out.parent) as scratch:
                staged = Path(scratch) / ident
                case, size = _build_case(row, ident, staged)
                try:
                    swe_rebench.check_case(case)
                except swe_rebench.CaseCheckError as e:
                    refused[instance] = f"check: {e.check}"
                    print(f"{instance}: dropped: check: {e.check}: {e}")
                    continue
                mine._publish(staged, out / ident)
            written.append(ident)
            image_sizes[case.swe_rebench.image] = size
            records[ident] = {
                "split": "holdout",
                "kind": "swe-rebench",
                "source": {"benchmark": "swe-rebench", "instance": instance,
                           "image": case.swe_rebench.image},
                "merged_at": row["created_at"],
                "check": {"case": ident, "verdict": "ok", "killed": 0, "mutants": 0,
                          "rate": 0.0, "reason": ""},
            }
            print(f"{ident}: ok")
        except (RowError, cases.CaseError, OSError) as e:
            refused[instance] = str(e)
            print(f"{instance}: refused: {e}")
    mine._write_manifest(out, out.name, previous, records)
    report = {
        "source_sha256": source_sha256,
        "month": month,
        "instances": instances,
        "rows": len(month_rows),
        "cases": written,
        "refused": refused,
        "image_bytes": sum(image_sizes.values()),
    }
    _write_report(out, report)
    return 1 if refused else 0
