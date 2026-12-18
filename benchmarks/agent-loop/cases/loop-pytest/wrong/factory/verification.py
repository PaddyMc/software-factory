"""Plausible wrong parser: every summary-looking line is treated as a real summary."""

import re

PASS, FAIL, INCONCLUSIVE = "pass", "fail", "inconclusive"
_CARGO_RESULT = re.compile(r"^test result: \w+\. (\d+) passed; (\d+) failed", re.M)
_UNITTEST_RAN = re.compile(r"^Ran (\d+) tests? in\b", re.M)
_PYTEST_COUNTS = re.compile(r"(\d+) (passed|failed|error|errors)\b")
_PYTEST_SUMMARY = re.compile(
    r"^\s*(?:=+ )?(no tests ran|\d+ \w+(?:, \d+ \w+)*) in \d+(?:\.\d+)?s(?: \(\d+:\d\d:\d\d\))?(?: =+)?\s*$",
    re.M)
_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def tests_run(output):
    cargo = _CARGO_RESULT.findall(output)
    if cargo:
        return sum(int(p) + int(f) for p, f in cargo)
    unittest = _UNITTEST_RAN.search(output)
    if unittest:
        return int(unittest.group(1))
    summaries = _PYTEST_SUMMARY.findall(_ANSI.sub("", output))
    counts = [int(n) for summary in summaries for n, _ in _PYTEST_COUNTS.findall(summary)]
    if counts:
        return sum(counts)
    if any(summary == "no tests ran" or "deselected" in summary for summary in summaries):
        return 0
    return None


def is_test_command(cmd):
    return ("pytest" in cmd or re.search(r"\bcargo (\S+ )*test\b", cmd) is not None
            or re.search(r"-m\s+unittest\b", cmd) is not None)


def classify(cmd, exit_code, output):
    if exit_code != 0:
        return INCONCLUSIVE if exit_code == 5 and "pytest" in cmd else FAIL
    if is_test_command(cmd) and tests_run(output) == 0:
        return INCONCLUSIVE
    return PASS
