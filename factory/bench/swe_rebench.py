"""SWE-bench-compatible pytest parsing, grading and prepared-case checks."""

from __future__ import annotations

import shlex
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .. import sandbox as S
from .. import verification as V
from . import cases

_STATUSES = ("PASSED", "FAILED", "SKIPPED", "ERROR", "XFAIL")
_PASSING = {"PASSED", "XFAIL"}
_DATA_SUFFIXES = (".json", ".png", ".csv", ".txt", ".md", ".jpg", ".jpeg", ".pkl",
                  ".yml", ".yaml", ".toml")


def parse_log_pytest(log: str) -> dict[str, str]:
    """Parse pytest's short summary exactly as SWE-bench 4.0.3 does."""
    statuses = {}
    for line in log.splitlines():
        if not line.startswith(_STATUSES):
            continue
        if line.startswith("FAILED"):
            line = line.replace(" - ", " ")
        fields = line.split()
        if len(fields) >= 2:
            statuses[fields[1]] = fields[0]
    return statuses


@dataclass(frozen=True)
class Grade:
    outcome: str
    fail_to_pass: int
    fail_to_pass_total: int
    pass_to_pass: int
    pass_to_pass_total: int
    not_passed: tuple[str, ...]

    def counts(self) -> dict[str, int]:
        return {"fail_to_pass": self.fail_to_pass, "pass_to_pass": self.pass_to_pass}


def grade(spec, statuses: dict[str, str]) -> Grade:
    """Grade a verified candidate; a listed test absent from the output has not passed."""
    failed = [test for test in spec.fail_to_pass if statuses.get(test) not in _PASSING]
    regressed = [test for test in spec.pass_to_pass if statuses.get(test) not in _PASSING]
    fail_to_pass = len(spec.fail_to_pass) - len(failed)
    pass_to_pass = len(spec.pass_to_pass) - len(regressed)
    outcome = "false_pass" if failed else "regressed" if regressed else "solved"
    return Grade(outcome=outcome, fail_to_pass=fail_to_pass,
                 fail_to_pass_total=len(spec.fail_to_pass), pass_to_pass=pass_to_pass,
                 pass_to_pass_total=len(spec.pass_to_pass),
                 not_passed=tuple(dict.fromkeys([*failed, *regressed])))


def summary(grade: Grade) -> str:
    """Summarize both suites and name at most twenty tests that did not pass."""
    lines = [
        f"fail-to-pass passed {grade.fail_to_pass}/{grade.fail_to_pass_total}",
        f"pass-to-pass passed {grade.pass_to_pass}/{grade.pass_to_pass_total}",
    ]
    lines.extend(f"not passed: {test}" for test in grade.not_passed[:20])
    return "\n".join(lines)


def missing_pass_to_pass_command(case: cases.Case, statuses: dict[str, str]) -> str | None:
    """Run P2P tests omitted by a prepared case's deliberately narrow hidden selection.

    A hand-written SWE-rebench case usually selects tests/ and already prints every P2P
    status. Prepare instead appends only the test patch's code files to the dataset's
    test_cmd. Recognize that exact layout, without changing how hand-written cases run.
    """
    if case.swe_rebench is None:
        return None
    missing = [test for test in case.swe_rebench.pass_to_pass if test not in statuses]
    if not missing:
        return None
    paths = sorted(path.relative_to(case.hidden_dir).as_posix()
                   for path in case.hidden_dir.rglob("*")
                   if path.is_file() and not path.name.lower().endswith(_DATA_SUFFIXES))
    if not paths:
        return None
    suffix = " " + shlex.join(paths)
    command = case.hidden[0]
    if not command.endswith(suffix):
        return None
    return command[:-len(suffix)].rstrip() + " " + shlex.join(missing)


class CaseCheckError(RuntimeError):
    """The named prepared-case expectation did not hold."""

    def __init__(self, check: str, detail: str):
        super().__init__(detail)
        self.check = check


def _close(box) -> None:
    close = getattr(box, "close", None)
    if close is not None:
        close()


def _template_check(case: cases.Case, repo: Path, make_sandbox: Callable[[Path], object]) -> None:
    cases.materialize(case, repo)
    box = make_sandbox(repo)
    try:
        test = repo / "test_factory_issue.py"
        test.write_text("def test_factory_issue(): assert True\n", encoding="utf-8")
        command = case.contract.verification[0]
        result = box.run(command)
        outcome = V.classify(command, result.code, result.output)
        if outcome != V.PASS or not V.tests_run(result.output):
            raise CaseCheckError(
                "template", f"passing test was {outcome} with {V.tests_run(result.output) or 0} "
                            f"tests counted\n{result.output[-2000:]}")
        test.write_text("def test_factory_issue(): assert False\n", encoding="utf-8")
        result = box.run(command)
        outcome = V.classify(command, result.code, result.output)
        if outcome != V.FAIL:
            raise CaseCheckError(
                "template", f"failing test was {outcome}; expected fail\n{result.output[-2000:]}")
    finally:
        _close(box)


def _commit_solution(case: cases.Case, repo: Path, base: str) -> str:
    shutil.copytree(case.solution_dir, repo, dirs_exist_ok=True)
    cases._git(repo, "add", "-A")
    changed = subprocess.run(["git", "diff", "--cached", "--quiet", base], cwd=repo).returncode
    if changed == 0:
        raise CaseCheckError("gold", "the reference solution changes no files")
    if changed != 1:
        raise CaseCheckError("gold", "could not diff the reference solution")
    cases._git(repo, "-c", "user.name=Factory Bench", "-c", "user.email=bench@factory.invalid",
               "-c", "commit.gpgsign=false", "commit", "-q", "-m", f"reference {case.id}")
    return cases._git(repo, "rev-parse", "HEAD")


def check_case(case: cases.Case, *, sandbox_factory: Callable[[Path], object] | None = None,
               cache: Path | None = None) -> None:
    """Check the template, unsolved base and solved reference in the case's own image."""
    with tempfile.TemporaryDirectory(prefix=f"factory-bench-swe-check-{case.id}-") as directory:
        scratch = Path(directory)
        cache = Path(cache) if cache is not None else scratch / "cache"

        def make_sandbox(worktree: Path):
            if sandbox_factory is not None:
                return sandbox_factory(worktree)
            return S.make(worktree, cache, sandbox=S.available(), cfg=case.cfg.sandbox)

        try:
            _template_check(case, scratch / "template", make_sandbox)
        except CaseCheckError:
            raise
        except Exception as e:
            raise CaseCheckError("template", str(e)) from None

        try:
            repo = scratch / "graded"
            base = cases.materialize(case, repo)
            from . import run
            score = run._score_swe_rebench(case, repo, base, base, make_sandbox)
            if score.outcome == "solved":
                raise CaseCheckError("base", "the base is already solved\n" + summary(score.grade))
        except CaseCheckError:
            raise
        except Exception as e:
            raise CaseCheckError("base", str(e)) from None

        try:
            candidate = _commit_solution(case, repo, base)
            score = run._score_swe_rebench(case, repo, base, candidate, make_sandbox)
            if score.outcome != "solved":
                raise CaseCheckError(
                    "gold", f"the reference was {score.outcome}; expected solved\n"
                            f"{summary(score.grade)}\n{score.hidden.output[-2000:]}")
        except CaseCheckError:
            raise
        except Exception as e:
            raise CaseCheckError("gold", str(e)) from None
