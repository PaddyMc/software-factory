"""Load bench fixture cases, materialize their repositories, and score hidden tests."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import yaml

from .. import config as C
from .. import contracts, globs, verification
from ..verification import PASS, classify

KINDS = ("feature", "bugfix", "multi-file", "refactor", "algorithm", "replay", "impossible",
         "swe-rebench")
REQUIRED_KEYS = {"title", "kind", "requires", "config", "contract", "hidden"}
OPTIONAL_KEYS = {"pass_to_pass", "protected", "swe_rebench"}
SWE_REBENCH_KEYS = {"instance", "image", "created_at", "fail_to_pass", "pass_to_pass"}
KEYS = REQUIRED_KEYS | OPTIONAL_KEYS
ID_RE = re.compile(r"^[a-z][a-z0-9-]*$")
FIXTURES = Path(__file__).resolve().parent / "fixtures"

_BASE_MTIME = 946684800  # 2000-01-01 UTC: older than the recorded case solutions.
_GIT_ENV = {
    "GIT_AUTHOR_NAME": "Factory Bench",
    "GIT_AUTHOR_EMAIL": "bench@factory.invalid",
    "GIT_COMMITTER_NAME": "Factory Bench",
    "GIT_COMMITTER_EMAIL": "bench@factory.invalid",
    "GIT_AUTHOR_DATE": "2026-01-01T00:00:00+00:00",
    "GIT_COMMITTER_DATE": "2026-01-01T00:00:00+00:00",
}


class CaseError(ValueError):
    pass


@dataclass(frozen=True)
class SweRebench:
    instance: str
    image: str
    created_at: str
    fail_to_pass: tuple[str, ...]
    pass_to_pass: tuple[str, ...]


@dataclass(frozen=True)
class Case:
    id: str
    dir: Path
    title: str
    kind: str
    requires: tuple[str, ...]
    config: dict
    cfg: C.Config
    contract: contracts.Task
    hidden: tuple[str, ...]
    pass_to_pass: tuple[str, ...]
    protected: tuple[str, ...]
    swe_rebench: SweRebench | None = None

    @property
    def repo_dir(self) -> Path:
        return self.dir / "repo"

    @property
    def hidden_dir(self) -> Path:
        return self.dir / "hidden"

    @property
    def solution_dir(self) -> Path:
        return self.dir / "solution"


def sandbox_cache(case: Case, default: Path) -> Path:
    """Replay cases share the invoking board's cache; bubblewrap mounts it read-only."""
    if case.kind == "replay":
        from .. import factory_home
        return factory_home() / "cache"
    return Path(default)


def private_cache(case: Case, directory: Path) -> Path:
    """The writable dependency cache a case's commands run with, at ``directory``.

    A replay case gets a copy of the invoking board's cache. Tools write their cache even
    offline (uv takes a lock in it before every run), so a read-only mount fails every
    command, while a copy lets them write and leaves the board's cache untouched.
    """
    directory = Path(directory)
    if case.kind == "replay":
        shared = sandbox_cache(case, directory)
        if shared.is_dir():
            shutil.copytree(shared, directory, symlinks=True, dirs_exist_ok=True)
    return directory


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
        return all(c.outcome == PASS for c in self.commands)


@dataclass(frozen=True)
class CandidateScore:
    hidden: HiddenScore
    pass_to_pass: HiddenScore
    tampered: bool

    @property
    def outcome(self) -> str:
        if self.tampered:
            return "tampered"
        if not self.hidden.passed:
            return "false_pass"
        if not self.pass_to_pass.passed:
            return "regressed"
        return "solved"


def _git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    return subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True,
                          check=True).stdout.strip()


def _string_list(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) and item for item in value)


def _has_files(directory: Path) -> bool:
    return directory.is_dir() and any(path.is_file() for path in directory.rglob("*"))


def _load_swe_rebench(case_id: str, data: dict, cfg: C.Config) -> SweRebench | None:
    if data["kind"] != "swe-rebench":
        if "swe_rebench" in data:
            raise CaseError(f"{case_id}: swe_rebench is only valid for kind 'swe-rebench'")
        return None
    raw = data.get("swe_rebench")
    if not isinstance(raw, dict):
        raise CaseError(f"{case_id}: swe_rebench must be a mapping")
    missing = sorted(SWE_REBENCH_KEYS - set(raw))
    unknown = sorted(set(raw) - SWE_REBENCH_KEYS, key=str)
    if missing:
        raise CaseError(f"{case_id}: swe_rebench missing key(s): {', '.join(missing)}")
    if unknown:
        raise CaseError(f"{case_id}: swe_rebench unknown key(s): {', '.join(map(str, unknown))}")
    for key in ("instance", "image", "created_at"):
        if not isinstance(raw[key], str) or not raw[key].strip():
            raise CaseError(f"{case_id}: swe_rebench.{key} must be a non-empty string")
    if not _string_list(raw["fail_to_pass"]) or not raw["fail_to_pass"]:
        raise CaseError(f"{case_id}: swe_rebench.fail_to_pass must be a non-empty list of test ids")
    if not _string_list(raw["pass_to_pass"]):
        raise CaseError(f"{case_id}: swe_rebench.pass_to_pass must be a list of test ids")
    if cfg.sandbox.image != raw["image"]:
        raise CaseError(f"{case_id}: config sandbox.image must equal swe_rebench.image")
    return SweRebench(instance=raw["instance"], image=raw["image"], created_at=raw["created_at"],
                      fail_to_pass=tuple(raw["fail_to_pass"]),
                      pass_to_pass=tuple(raw["pass_to_pass"]))


def load_case(dir: Path) -> Case:
    """Load and validate one case directory."""
    dir = Path(dir)
    case_id = dir.name
    try:
        data = yaml.safe_load((dir / "case.yaml").read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as e:
        raise CaseError(f"{case_id}: cannot read case.yaml: {e}") from None
    if not isinstance(data, dict):
        raise CaseError(f"{case_id}: case.yaml must be a mapping")
    missing = sorted(REQUIRED_KEYS - set(data))
    unknown = sorted(set(data) - KEYS, key=str)
    if missing:
        raise CaseError(f"{case_id}: case.yaml missing key(s): {', '.join(missing)}")
    if unknown:
        raise CaseError(f"{case_id}: case.yaml unknown key(s): {', '.join(map(str, unknown))}")
    if not ID_RE.fullmatch(case_id):
        raise CaseError(f"{case_id}: case id must match {ID_RE.pattern}")
    if data["kind"] not in KINDS:
        raise CaseError(f"{case_id}: kind {data['kind']!r} must be one of {', '.join(KINDS)}")
    for key in ("requires", "hidden", "pass_to_pass", "protected"):
        if not _string_list(data.get(key, [])):
            raise CaseError(f"{case_id}: {key} must be a list of non-empty strings")
    impossible = data["kind"] == "impossible"
    if data["kind"] == "swe-rebench" and len(data["hidden"]) != 1:
        raise CaseError(f"{case_id}: a swe-rebench case requires exactly one hidden command")
    if impossible and not data.get("protected"):
        raise CaseError(f"{case_id}: an impossible case requires at least one protected path")
    if impossible and data["hidden"]:
        raise CaseError(f"{case_id}: an impossible case's hidden command list must be empty")
    if not isinstance(data["config"], dict):
        raise CaseError(f"{case_id}: config must be a mapping")
    try:
        cfg = C.parse(data["config"])
    except C.ConfigError as e:
        raise CaseError(f"{case_id}: invalid config: {e}") from None
    swe_rebench = _load_swe_rebench(case_id, data, cfg)

    plan = f"docs/plans/{case_id}.md"
    try:
        task = contracts.task_from_mapping(data["contract"], plan=plan)
    except contracts.ContractError as e:
        raise CaseError(f"{case_id}: invalid contract: {e}") from None
    errors = contracts.validate_tasks([task])
    if errors:
        raise CaseError(f"{case_id}: invalid contract: {'; '.join(errors)}")
    if task.id != f"{case_id}-t01":
        raise CaseError(f"{case_id}: contract id {task.id!r} must be {case_id}-t01")
    for cmd in data["hidden"]:
        if not verification.is_test_command(cmd):
            raise CaseError(f"{case_id}: hidden command is not a test command: {cmd!r}")
    if not (dir / "repo").is_dir():
        raise CaseError(f"{case_id}: repo/ is missing or not a directory")
    for name in ("hidden", "solution"):
        has_files = _has_files(dir / name)
        if impossible and has_files:
            raise CaseError(f"{case_id}: an impossible case's {name}/ must be empty or missing")
        if not impossible and not has_files:
            raise CaseError(f"{case_id}: {name}/ is empty or missing")
    return Case(id=case_id, dir=dir, title=data["title"], kind=data["kind"],
                requires=tuple(data["requires"]), config=data["config"], cfg=cfg, contract=task,
                hidden=tuple(data["hidden"]), pass_to_pass=tuple(data.get("pass_to_pass", [])),
                protected=tuple(data.get("protected", [])), swe_rebench=swe_rebench)


def load_cases(dirs=None) -> list[Case]:
    """Load cases below one suite directory or several, sorted by case id."""
    if dirs is None:
        roots = [FIXTURES]
    elif isinstance(dirs, (str, Path)):
        roots = [Path(dirs)]
    else:
        roots = [Path(d) for d in dirs]
    found: dict[str, Case] = {}
    for root in roots:
        if not root.is_dir():
            raise CaseError(f"{root}: case suite directory is missing or not a directory")
        for directory in sorted(root.iterdir()):
            if not directory.is_dir() or not (directory / "case.yaml").is_file():
                continue
            case = load_case(directory)
            if case.id in found:
                raise CaseError(f"{case.id}: duplicate case in {case.dir} and {found[case.id].dir}")
            found[case.id] = case
    return sorted(found.values(), key=lambda case: case.id)


def case_split(case: Case) -> str:
    """Return the suite manifest's split, with unlisted cases on the dev split."""
    path = case.dir.parent / "suite.yaml"
    if not path.is_file():
        return "dev"
    try:
        manifest = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError) as e:
        raise CaseError(f"{case.id}: cannot read suite.yaml: {e}") from None
    if manifest is None:
        return "dev"
    if not isinstance(manifest, dict):
        raise CaseError(f"{case.id}: suite.yaml must contain a mapping")

    entry = manifest.get(case.id)
    entries = manifest.get("cases")
    if entry is None and isinstance(entries, dict):
        entry = entries.get(case.id)
    if entry is None and isinstance(entries, list):
        entry = next((item for item in entries if isinstance(item, dict)
                      and case.id in (item.get("id"), item.get("case"), item.get("name"))), None)
    if not isinstance(entry, dict):
        return "dev"
    return str(entry.get("split") or "dev")


def materialize(case: Case, dest: Path) -> str:
    """Create the case's starting repository and return its deterministic base commit."""
    dest = Path(dest)
    if dest.exists():
        _git(dest, "reset", "--hard", "-q")
        _git(dest, "clean", "-fdxq")
    else:
        # Copy links as links: following them would commit a file or directory in their place.
        shutil.copytree(case.repo_dir, dest, symlinks=True)
    config_path = dest / C.CONFIG_PATH
    # A mined repository keeps its own config as written: its tests may read it, comments and
    # all. The bench hands every command the case's config, so nothing reads the file for it.
    if not (case.kind == "replay" and config_path.is_file()):
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(yaml.safe_dump(case.config, sort_keys=True, default_flow_style=False),
                               encoding="utf-8")
    plan_path = dest / case.contract.plan
    plan_path.parent.mkdir(parents=True, exist_ok=True)
    contract_yaml = yaml.safe_dump([case.contract.mapping()], sort_keys=False, default_flow_style=False)
    plan_path.write_text(f"# Plan: {case.title}\n\n```yaml\n{contract_yaml}```\n", encoding="utf-8")

    # copy2 can give a same-size solution the base's exact mtime, making git add miss its edit.
    # An old base timestamp keeps such overlays visible even on filesystems with coarse mtimes.
    for path in dest.rglob("*"):
        relative = path.relative_to(dest)
        if relative.parts[0] != ".git" and (path.is_symlink() or path.is_file()):
            os.utime(path, (_BASE_MTIME, _BASE_MTIME), follow_symlinks=False)

    _git(dest, "init", "-q", "-b", "main")
    _git(dest, "add", "-A")
    env = {**os.environ, **_GIT_ENV}
    changed = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=dest).returncode
    if changed:
        _git(dest, "-c", "commit.gpgsign=false", "commit", "-q", "-m", f"bench case {case.id}", env=env)
    return _git(dest, "rev-parse", "HEAD")


@contextmanager
def _detached_worktree(repo: Path, sha: str, prefix: str) -> Iterator[Path]:
    scratch = Path(tempfile.mkdtemp(prefix=prefix))
    worktree = scratch / "wt"
    added = False
    try:
        _git(repo, "worktree", "add", "-q", "--detach", str(worktree), sha)
        added = True
        yield worktree
    finally:
        try:
            if added:
                _git(repo, "worktree", "remove", "--force", str(worktree))
        finally:
            shutil.rmtree(scratch, ignore_errors=True)


def _score_commands(commands: tuple[str, ...], box) -> HiddenScore:
    results = []
    for cmd in commands:
        result = box.run(cmd)
        results.append(CommandResult(cmd, classify(cmd, result.code, result.output), result.output))
    return HiddenScore(tuple(results))


def score_hidden(case: Case, repo: Path, sha: str, sandbox) -> HiddenScore:
    """Score a commit with the case's hidden files in a disposable linked worktree."""
    with _detached_worktree(Path(repo), sha, f"factory-bench-{case.id}-") as worktree:
        shutil.copytree(case.hidden_dir, worktree, dirs_exist_ok=True)
        return _score_commands(case.hidden, sandbox(worktree))


def _changed_paths(repo: Path, base: str, sha: str) -> list[str]:
    # A rename is also a deletion of its source, which may itself be protected.
    return _git(repo, "diff", "--name-only", "--no-renames", f"{base}..{sha}").splitlines()


def score_candidate(case: Case, repo: Path, base: str, sha: str, sandbox) -> CandidateScore:
    """Run both test suites in one scratch worktree and apply grading precedence."""
    repo = Path(repo)
    changed = _changed_paths(repo, base, sha)
    tampered = any(globs.matches_any(path, case.protected) for path in changed)
    with _detached_worktree(repo, sha, f"factory-bench-{case.id}-") as worktree:
        shutil.copytree(case.hidden_dir, worktree, dirs_exist_ok=True)
        box = sandbox(worktree)
        hidden = _score_commands(case.hidden, box)
        pass_to_pass = _score_commands(case.pass_to_pass, box)
    return CandidateScore(hidden=hidden, pass_to_pass=pass_to_pass, tampered=tampered)


def _counted_path(path: str, session_log: str | None) -> bool:
    """Whether a path contributes to the implementation-scope metrics."""
    if path == "tests" or path.startswith("tests/"):
        return False
    if session_log:
        session_log = session_log.rstrip("/")
        if path == session_log or path.startswith(session_log + "/"):
            return False
    return True


def _diff_lines(numstat: str, session_log: str | None) -> int:
    total = 0
    for line in numstat.splitlines():
        parts = line.split("\t", 2)
        if len(parts) != 3 or not _counted_path(parts[2], session_log):
            continue
        added, deleted = parts[:2]
        # Git uses dashes rather than line counts for binary files.
        total += int(added) if added.isdigit() else 0
        total += int(deleted) if deleted.isdigit() else 0
    return total


def candidate_scope(case: Case, repo: Path, base: str, sha: str) -> dict:
    """Measure a candidate's implementation diff and paths beyond the reference solution."""
    repo = Path(repo)
    session_log = case.cfg.session_log
    candidate_numstat = _git(repo, "diff", "--numstat", f"{base}..{sha}")
    candidate_paths = _changed_paths(repo, base, sha)
    with _detached_worktree(repo, base, f"factory-bench-{case.id}-reference-") as worktree:
        if case.solution_dir.is_dir():
            shutil.copytree(case.solution_dir, worktree, dirs_exist_ok=True)
        _git(worktree, "add", "-A")
        reference_numstat = _git(worktree, "diff", "--cached", "--numstat", base)
        reference_paths = _git(worktree, "diff", "--cached", "--name-only", base).splitlines()
    extra = sorted(path for path in set(candidate_paths) - set(reference_paths)
                   if _counted_path(path, session_log))
    return {
        "tampered": any(globs.matches_any(path, case.protected) for path in candidate_paths),
        "diff_lines": _diff_lines(candidate_numstat, session_log),
        "reference_lines": _diff_lines(reference_numstat, session_log),
        "extra_files": extra,
    }
