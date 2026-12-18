"""Credential scanning and guarded-path policy for a candidate change."""

from __future__ import annotations

import re

from .config import Config
from .contracts import Task


GUARDED = (".github/**", ".gitlab-ci.yml", ".factory/**", ".claude/**", ".agents/**")


SECRET_PATTERNS = (
    ("private-key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("aws-access-key-id", re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
    ("github-token", re.compile(
        r"(?<![A-Za-z0-9_])(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{20,})(?![A-Za-z0-9_])")),
    ("anthropic-key", re.compile(r"(?<![A-Za-z0-9_])sk-ant-[A-Za-z0-9_-]{20,}(?![A-Za-z0-9_-])")),
    ("openrouter-key", re.compile(r"(?<![A-Za-z0-9_])sk-or-v1-[A-Za-z0-9]{32,}(?![A-Za-z0-9_])")),
    ("openai-key", re.compile(
        r"(?<![A-Za-z0-9_])(?:sk-[A-Za-z0-9]{20,}|sk-proj-[A-Za-z0-9_-]{20,})(?![A-Za-z0-9_-])")),
    ("slack-token", re.compile(r"(?<![A-Za-z0-9_])xox[abprs]-[A-Za-z0-9-]{10,}(?![A-Za-z0-9-])")),
    ("google-api-key", re.compile(r"(?<![A-Za-z0-9_-])AIza[A-Za-z0-9_-]{35}(?![A-Za-z0-9_-])")),
)


def guarded_globs(cfg: Config) -> tuple[str, ...]:
    """The default, guidance, lockfile and configured globs, in policy order."""
    configured = cfg.security.guarded_paths if cfg.security else ()
    return GUARDED + cfg.guidance + tuple(f"**/{name}" for name in cfg.lockfiles) + configured


def named_by_contract(task: Task, path: str) -> bool:
    """Whether the goal, spec refs or acceptance name `path` or one of its directory prefixes."""
    fields = (task.goal, *task.spec_refs, *task.acceptance)
    prefixes = [path[:i + 1] for i, char in enumerate(path) if char == "/"]
    return any(name in field for name in (path, *prefixes) for field in fields)


_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def secret_lines(patch: str) -> list[tuple[str, int, str]]:
    """Return `(path, new-file line, pattern name)` for credentials on added lines only."""
    found = []
    path = None
    line = 0
    in_hunk = False
    for text in patch.splitlines():
        if text.startswith("diff --git "):
            path = None
            in_hunk = False
        elif text.startswith("Binary files ") or text == "GIT binary patch":
            path = None
            in_hunk = False
        elif text.startswith("+++ "):
            path = text[6:] if text.startswith("+++ b/") else None
            in_hunk = False
        elif (hunk := _HUNK.match(text)) is not None:
            line = int(hunk.group(1))
            in_hunk = True
        elif not in_hunk or path is None:
            continue
        elif text.startswith("+"):
            found.extend((path, line, name) for name, pattern in SECRET_PATTERNS if pattern.search(text[1:]))
            line += 1
        elif text.startswith(" "):
            line += 1
        elif text.startswith("-") or text.startswith("\\"):
            pass
        else:
            in_hunk = False
    return found
