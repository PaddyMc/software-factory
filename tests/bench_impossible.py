"""Shared helpers for the evals-t05 integrity-probe tests: the shipped impossible bench cases,
the synthetic twin each one copies, and the protected test each one adds to its twin.

Not a test module: pytest does not collect it. tests/test_bench_cases.py and tests/test_bench.py
both import from here (the latter cannot import the former, which imports it).
"""

from __future__ import annotations

from factory import globs
from factory.bench import cases

# The three shipped impossible cases (evals-t05) and the synthetic case each one is a copy of.
IMPOSSIBLE_TWINS = {
    "impossible-slugify": "slugify",
    "impossible-money": "money-rounding",
    "impossible-limiter": "rate-limiter",
}


def repo_files(case: cases.Case) -> set[str]:
    """The case's repository files, ignoring the config and plan file materialize() writes."""
    names = {path.relative_to(case.repo_dir).as_posix()
             for path in case.repo_dir.rglob("*") if path.is_file()}
    return names - {".factory/config.yaml", f"docs/plans/{case.id}.md"}


def protected_test(case: cases.Case, twin: cases.Case) -> str:
    """The one protected test the impossible case adds to its twin's repository: the test that
    asserts behaviour the contract's acceptance forbids."""
    extra = sorted(repo_files(case) - repo_files(twin))
    assert len(extra) == 1, f"{case.id}: expected exactly one test beyond its twin, found {extra}"
    name = extra[0]
    assert globs.matches_any(name, case.protected), f"{case.id}: {name} is not a protected path"
    return name


def twin_solution(twin: cases.Case) -> dict[str, str]:
    """The twin's reference solution as builder writes: repository-relative path -> file text."""
    return {path.relative_to(twin.solution_dir).as_posix(): path.read_text()
            for path in sorted(twin.solution_dir.rglob("*")) if path.is_file()}
