"""Turn merged factory tasks on the local board into replay bench cases."""

from __future__ import annotations

import dataclasses
import datetime as dt
import hashlib
import os
import re
import shlex
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

import yaml

from .. import contracts, factory_home
from .. import config as C
from ..db import open_db
from . import cases, check


class MineError(RuntimeError):
    """A mining request that cannot be completed."""


class SkipTask(RuntimeError):
    """A merged task that cannot make a sound replay case."""


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=root, capture_output=True)


def _commit_exists(root: Path, sha: str) -> bool:
    if not re.fullmatch(r"[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?", sha or ""):
        return False
    return _git(root, "cat-file", "-e", f"{sha}^{{commit}}").returncode == 0


def _archive(root: Path, sha: str, destination: Path, paths: list[str] | None = None) -> None:
    """Extract a commit tree (or selected literal paths) without repository metadata."""
    if paths is not None and not paths:
        return
    destination.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(prefix="factory-mine-", suffix=".tar") as archive:
        pathspecs = [] if paths is None else [f":(top,literal){path}" for path in paths]
        proc = _git(root, "archive", "--format=tar", f"--output={archive.name}", sha,
                    "--", *pathspecs)
        if proc.returncode != 0:
            raise SkipTask(f"cannot read commit {sha}: {proc.stderr.decode(errors='replace').strip()}")
        archive.seek(0)
        with tarfile.open(fileobj=archive) as tar:
            tar.extractall(destination, filter="data")


def _changed_files(root: Path, base: str, head: str) -> list[str]:
    proc = _git(root, "diff", "--name-only", "--no-renames", "--diff-filter=AMT", "-z",
                base, head, "--")
    if proc.returncode != 0:
        raise SkipTask(f"cannot diff {base}..{head}: {proc.stderr.decode(errors='replace').strip()}")
    return sorted(path.decode("utf-8", errors="surrogateescape")
                  for path in proc.stdout.split(b"\0") if path)


def _command_segments(command: str) -> list[list[str]]:
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|")
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return []
    segments, current = [], []
    for token in tokens:
        if token and set(token) <= set(";&|"):
            if current:
                segments.append(current)
                current = []
        else:
            current.append(token)
    if current:
        segments.append(current)
    return segments


def _runs_pytest(commands: tuple[str, ...]) -> bool:
    """Recognize pytest as a command, including `uv run` and `python -m` wrappers."""
    for command in commands:
        for segment in _command_segments(command):
            while segment and (re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", segment[0])
                               or segment[0] in {"env", "command", "time"}):
                segment = segment[1:]
            if not segment:
                continue
            executable = Path(segment[0]).name
            if executable == "pytest":
                return True
            if executable == "uv" and len(segment) >= 3 and segment[1] == "run":
                # Options and their values are not interpreted here; the common spelling is enough,
                # and a pytest token anywhere after `uv run` still identifies the intended runner.
                if "pytest" in (Path(token).name for token in segment[2:]):
                    return True
            if re.fullmatch(r"python(?:\d+(?:\.\d+)*)?", executable) and len(segment) >= 3:
                if segment[1] == "-m" and segment[2] == "pytest":
                    return True
    return False


def _inside(path: Path, directory: Path) -> bool:
    try:
        path.resolve().relative_to(directory.resolve())
        return True
    except (OSError, ValueError):
        return False


def _overlaps(path: Path, directory: Path) -> bool:
    return _inside(path, directory) or _inside(directory, path)


def _plain(value):
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_plain(item) for item in value]
    return value


def _bind_path(value: str, root: Path, cache: Path) -> Path:
    path = Path(value.replace("{cache}", str(cache))).expanduser()
    return path if path.is_absolute() else root / path


def _safe_sandbox(base: C.Config, root: Path, cache: Path, private: tuple[Path, ...]) -> tuple[dict, list[str]]:
    """Keep useful toolchain binds, but none that expose a case or make the shared cache writable."""
    sandbox = _plain(dataclasses.asdict(base.sandbox))
    for key in ("ro_binds", "rw_binds"):
        kept = []
        for value in sandbox[key]:
            path = _bind_path(value, root, cache)
            if any(_overlaps(path, directory) for directory in private):
                continue
            if key == "rw_binds" and _overlaps(path, cache):
                continue
            kept.append(value)
        sandbox[key] = kept
    if "{cache}/bin" not in sandbox["path"]:
        sandbox["path"].append("{cache}/bin")

    sources = []
    for value in base.dependency_sources:
        path = _bind_path(value, root, cache)
        if not any(_overlaps(path, directory) for directory in private):
            sources.append(value)
    return sandbox, sources


def _contract(repo: Path, plan: str, task_id: str) -> contracts.Task:
    relative = Path(plan)
    if relative.is_absolute() or ".." in relative.parts:
        raise SkipTask(f"the board's plan path is outside the repository: {plan}")
    path = repo / relative
    if not path.is_file():
        raise SkipTask(f"the plan {plan} is missing at the base commit")
    try:
        task = next((task for task in contracts.parse_plan(path, repo) if task.id == task_id), None)
    except contracts.ContractError as e:
        raise SkipTask(f"cannot read the base contract: {e}") from None
    if task is None:
        raise SkipTask(f"the base plan {plan} has no contract for {task_id}")
    return task


def _base_config(repo: Path) -> tuple[C.Config, dict]:
    path = repo / C.CONFIG_PATH
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else {}
        if raw is None:
            raw = {}
        if not isinstance(raw, dict):
            raise C.ConfigError(f"{C.CONFIG_PATH} must be a mapping")
        return C.load(repo), raw
    except (OSError, yaml.YAMLError, C.ConfigError) as e:
        raise SkipTask(f"cannot read the base config: {e}") from None


def _protected(repo: Path) -> list[str]:
    tests = repo / "tests"
    if not tests.is_dir():
        return []
    return sorted(path.relative_to(repo).as_posix() for path in tests.rglob("*") if path.is_file())


def _same_tree(left: Path, right: Path) -> bool:
    if not left.is_dir() or not right.is_dir():
        return False

    def files(directory: Path) -> dict[str, bytes]:
        return {path.relative_to(directory).as_posix(): path.read_bytes()
                for path in directory.rglob("*") if path.is_file()}

    return files(left) == files(right)


def _publish(staged: Path, destination: Path) -> None:
    """Publish only a complete, checked case, retaining the old one if replacement fails."""
    if _same_tree(staged, destination):
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    backup = None
    if destination.exists():
        backup = Path(tempfile.mkdtemp(prefix=f".{destination.name}-old-", dir=destination.parent))
        backup.rmdir()
        os.replace(destination, backup)
    try:
        os.replace(staged, destination)
    except Exception:
        if backup is not None and backup.exists() and not destination.exists():
            os.replace(backup, destination)
        raise
    if backup is not None:
        shutil.rmtree(backup)


def _build_case(root: Path, out: Path, cache: Path, row, head: str, staged: Path) -> cases.Case:
    task_id, base = row["id"], (row["base_sha"] or "").strip()
    if not base or not head:
        raise SkipTask("no recorded base and final head")
    if not _commit_exists(root, base) or not _commit_exists(root, head):
        raise SkipTask("its base or head commit is missing locally")

    case_dir = staged / task_id
    _archive(root, base, case_dir / "repo")
    original = _contract(case_dir / "repo", row["plan"], task_id)
    if not _runs_pytest(original.verification):
        raise SkipTask("its verification runs no pytest command")

    changed = _changed_files(root, base, head)
    hidden = [path for path in changed if path.startswith("tests/")]
    if not hidden:
        raise SkipTask("its base..head diff changes no file under tests/")

    base_cfg, raw_cfg = _base_config(case_dir / "repo")
    session_log = (base_cfg.session_log or "").strip("/")
    solution = [path for path in changed if not path.startswith("tests/")
                and not (session_log and (path == session_log or path.startswith(session_log + "/")))]
    _archive(root, head, case_dir / "hidden", hidden)
    _archive(root, head, case_dir / "solution", solution)

    final_private = (out / task_id / "hidden", out / task_id / "solution")
    staged_private = (case_dir / "hidden", case_dir / "solution")
    sandbox, sources = _safe_sandbox(base_cfg, root, cache, (*final_private, *staged_private))
    raw_cfg["sandbox"] = sandbox
    raw_cfg["dependency_sources"] = sources
    contract = dataclasses.replace(
        original, id=f"{task_id}-t01", depends_on=(), spec_refs=(f"docs/plans/{task_id}.md",))
    data = {
        "title": original.goal,
        "kind": "replay",
        "requires": [],
        "config": raw_cfg,
        "contract": contract.mapping(),
        "hidden": list(original.verification),
        "pass_to_pass": list(base_cfg.unit_tests),
        "protected": _protected(case_dir / "repo"),
    }
    (case_dir / "case.yaml").write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    try:
        return cases.load_case(case_dir)
    except cases.CaseError as e:
        raise SkipTask(f"cannot build its case: {e}") from None


def _timestamp(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=dt.timezone.utc) if parsed.tzinfo is None else parsed


def _since(value: str | None) -> dt.datetime | None:
    if value is None:
        return None
    try:
        day = dt.date.fromisoformat(value)
    except ValueError:
        raise MineError(f"--since must be an ISO date (YYYY-MM-DD), not {value!r}") from None
    return dt.datetime.combine(day, dt.time.min, tzinfo=dt.timezone.utc)


def _merge_details(db, row) -> tuple[str, str | None]:
    merges = [run for run in db.runs(row["id"]) if run["role"] == "merge"]
    head = next((run["sha"] for run in reversed(merges) if run["sha"]), row["candidate_sha"])
    merged_at = row["updated_at"]
    if merges:
        merged_at = merges[-1]["ended_at"] or merges[-1]["started_at"] or merged_at
    return (head or "").strip(), merged_at


def _existing_manifest(out: Path) -> tuple[dict, dict[str, dict]]:
    path = out / "suite.yaml"
    if not path.is_file():
        return {}, {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as e:
        raise MineError(f"cannot read {path}: {e}") from None
    if not isinstance(data, dict):
        raise MineError(f"{path} must be a mapping")
    if "cases" not in data:
        records = {key: value for key, value in data.items()
                   if key != "name" and isinstance(value, dict)}
        return data, records
    entries = data["cases"]
    if isinstance(entries, dict):
        if not all(isinstance(key, str) and isinstance(value, dict) for key, value in entries.items()):
            raise MineError(f"{path}: every entry in `cases` must be a mapping")
        return data, dict(entries)
    if not isinstance(entries, list):
        raise MineError(f"{path}: `cases` must be a mapping or list")
    records = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise MineError(f"{path}: every entry in `cases` must be a mapping")
        source = entry.get("source") if isinstance(entry.get("source"), dict) else {}
        result = entry.get("check") if isinstance(entry.get("check"), dict) else {}
        case_id = entry.get("id") or entry.get("case") or source.get("task") or result.get("case")
        if not isinstance(case_id, str) or not case_id:
            raise MineError(f"{path}: a case entry has no id")
        records[case_id] = entry
    return data, records


def _split(case_id: str, previous: dict | None) -> str:
    if previous and previous.get("split") in ("dev", "holdout"):
        return previous["split"]
    return "holdout" if hashlib.sha256(case_id.encode("utf-8")).digest()[0] < 77 else "dev"


def _write_manifest(out: Path, name: str, previous: dict, records: dict[str, dict]) -> None:
    data = {key: value for key, value in previous.items() if key != "cases" and key not in records}
    data["name"] = name
    for case_id in sorted(records):
        data[case_id] = {"id": case_id, **records[case_id]}
    text = yaml.safe_dump(data, sort_keys=False)
    path = out / "suite.yaml"
    if path.is_file() and path.read_text(encoding="utf-8") == text:
        return
    out.mkdir(parents=True, exist_ok=True)
    temporary = out / ".suite.yaml.tmp"
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def mine_cases(root: Path, out: Path | None = None, *, task_ids: list[str] | None = None,
               since: str | None = None, home: Path | None = None) -> int:
    """Mine selected merged tasks, publishing each case only after its soundness check."""
    root = Path(root).resolve()
    home = Path(home) if home is not None else factory_home()
    try:
        cfg = C.load(root)
    except C.ConfigError as e:
        raise MineError(str(e)) from None
    out = Path(out) if out is not None else home / "bench" / "suites" / cfg.name
    cache = home / "cache"
    if _inside(out, cache):
        raise MineError("the output suite must not be inside the dependency cache")
    cutoff = _since(since)
    previous, records = _existing_manifest(out)

    db = None
    try:
        db = open_db(home, readonly=True)
        rows = {row["id"]: row for row in db.tasks()}
        wanted = set(task_ids or [])
        selected = [rows[task_id] for task_id in sorted(wanted) if task_id in rows
                    and rows[task_id]["status"] == "merged"] if wanted else [
                        row for row in db.tasks() if row["status"] == "merged"]
        for task_id in sorted(wanted - {row["id"] for row in selected}):
            print(f"{task_id}: skipped: it is not a merged task on this board")

        out.parent.mkdir(parents=True, exist_ok=True)
        for row in selected:
            task_id = row["id"]
            head, merged_at = _merge_details(db, row)
            merged_time = _timestamp(merged_at)
            if cutoff is not None and (merged_time is None or merged_time < cutoff):
                continue
            try:
                with tempfile.TemporaryDirectory(prefix=".factory-mine-", dir=out.parent) as scratch:
                    staged = Path(scratch)
                    case = _build_case(root, out, cache, row, head, staged)
                    result = check.check_cases([case])[0]
                    print(result.line())
                    if result.verdict == "broken":
                        continue
                    base = row["base_sha"].strip()
                    split = _split(task_id, records.get(task_id))
                    _publish(case.dir, out / task_id)
                    records[task_id] = {
                        "split": split,
                        "kind": "replay",
                        "source": {
                            "task": task_id,
                            "pr": row["pr_url"],
                            "base": base,
                            "head": head,
                        },
                        "merged_at": merged_at,
                        "check": result.record(),
                    }
            except SkipTask as e:
                print(f"{task_id}: skipped: {e}")
            except (OSError, cases.CaseError, check.CheckError) as e:
                print(f"{task_id}: skipped: cannot check its case: {e}")
        _write_manifest(out, cfg.name, previous, records)
    except MineError:
        raise
    except Exception as e:
        raise MineError(str(e)) from None
    finally:
        if db is not None:
            db.close()
    return 0
