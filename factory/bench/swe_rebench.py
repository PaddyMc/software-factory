"""SWE-bench-compatible pytest parsing and SWE-rebench grading."""

from __future__ import annotations

from dataclasses import dataclass

_STATUSES = ("PASSED", "FAILED", "SKIPPED", "ERROR", "XFAIL")
_PASSING = {"PASSED", "XFAIL"}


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
