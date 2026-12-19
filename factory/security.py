"""Credential scanning, guarded-path policy, and findings for a candidate security review."""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .config import Config
from .contracts import Task
from .globs import matches_any


GUARDED = (".github/**", ".gitlab-ci.yml", ".factory/**", ".claude/**", ".agents/**")
THREAT_MODEL_CAP = 8000
PR_FINDINGS = 20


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


def security_rules(cfg: Config) -> str:
    """The findings contract every security prompt carries, including repository prompt overrides."""
    lines = [
        "# Security rules (enforced by the factory)",
        "",
        "Report in exactly this Markdown shape, replacing the uppercase placeholders:",
        "",
        "```text",
        "## Findings",
        "1. [SEVERITY] [confidence: LEVEL] LOCATION — TITLE",
        "   Exploit: who controls the input, and how they exploit the weakness",
        "   Fix: the change that removes the weakness",
        "```",
        "",
        "SEVERITY is critical, high, medium or low; LEVEL is high, medium or low. Exploit and Fix "
        "are optional continuation lines under their finding. Write `None.` under the heading when "
        "there are no findings. A numbered line that cannot be parsed is kept as an unrated finding "
        "and never blocks.",
        "",
        "Only a critical or high finding with confidence high and a non-empty Exploit line blocks. "
        "All other findings are below the threshold. Any VERDICT line is ignored: the factory "
        "computes the verdict from the findings. A report without the `## Findings` heading is "
        "unparsed and fails safe to CHANGES.",
    ]
    if cfg.security:
        lines.extend(["", "Guarded path globs for this repository:"])
        lines.extend(f"- `{pattern}`" for pattern in guarded_globs(cfg))
    return "\n".join(lines)


def threat_model(root: Path, cfg: Config) -> str:
    """The configured main-checkout threat model, capped for the security step's system prompt."""
    if not cfg.security or not cfg.security.threat_model:
        return ""
    name = cfg.security.threat_model
    path = root / name
    if not path.is_file():
        return ""
    text = path.read_text()
    if len(text) > THREAT_MODEL_CAP:
        text = (text[:THREAT_MODEL_CAP] + f"\n\n[Threat model cut at {THREAT_MODEL_CAP} characters; "
                "the remainder is omitted.]")
    return f"# Threat model ({name})\n\n{text}"


def changed_guarded_paths(worktree: Path, base: str, cfg: Config) -> list[str]:
    """Guarded paths in base..HEAD, with renames disabled so the old path remains visible."""
    if not cfg.security:
        return []
    try:
        result = subprocess.run(["git", "diff", "--name-only", "--no-renames", f"{base}..HEAD"],
                                cwd=worktree, capture_output=True, text=True)
    except OSError:
        return []
    if result.returncode:
        return []
    globs = guarded_globs(cfg)
    return [path for path in result.stdout.splitlines() if path and matches_any(path, globs)]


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


@dataclass(frozen=True)
class Finding:
    """One numbered report finding; an unrated line has no severity or confidence."""
    severity: str | None = None
    confidence: str | None = None
    location: str = ""
    title: str = ""
    exploit: str = ""
    fix: str = ""
    raw: str = ""

    @property
    def blocking(self) -> bool:
        return (self.severity in ("critical", "high") and self.confidence == "high"
                and bool(self.exploit.strip()))


_FINDINGS_HEADING = re.compile(r"^##[ \t]+Findings[ \t]*\r?$", re.M)
_NUMBERED = re.compile(r"^[ \t]*(\d+)\.[ \t]+(.*)$")
_RATED = re.compile(
    r"\[(critical|high|medium|low)\][ \t]+\[confidence:[ \t]*(high|medium|low)\][ \t]+"
    r"(.+?)[ \t]*—[ \t]*(.+)", re.I)
_EXPLOIT = re.compile(r"^[ \t]*Exploit:[ \t]*(.*?)[ \t]*$", re.I)
_FIX = re.compile(r"^[ \t]*Fix:[ \t]*(.*?)[ \t]*$", re.I)


def _findings_section(report: str) -> str | None:
    heading = _FINDINGS_HEADING.search(report)
    if heading is None:
        return None
    rest = report[heading.end():]
    if rest.startswith("\n"):
        rest = rest[1:]
    end = re.search(r"^#{1,2}[ \t]+", rest, re.M)
    return rest[:end.start()] if end else rest


def parse_findings(report: str) -> list[Finding]:
    """Parse numbered findings in `## Findings`, retaining malformed numbers as unrated findings."""
    section = _findings_section(report)
    if section is None:
        return []
    entries: list[list[str]] = []
    for line in section.splitlines():
        if _NUMBERED.match(line):
            entries.append([line])
        elif entries:
            entries[-1].append(line)
    findings = []
    for lines in entries:
        body = _NUMBERED.match(lines[0]).group(2).strip()
        rated = _RATED.fullmatch(body)
        values = {}
        if rated:
            values = {"severity": rated.group(1).lower(), "confidence": rated.group(2).lower(),
                      "location": rated.group(3).strip(), "title": rated.group(4).strip()}
        else:
            values = {"title": body}
        for line in lines[1:]:
            if match := _EXPLOIT.match(line):
                values["exploit"] = match.group(1).strip()
            elif match := _FIX.match(line):
                values["fix"] = match.group(1).strip()
        findings.append(Finding(**values, raw="\n".join(lines).rstrip()))
    return findings


def verdict(report: str) -> tuple[str, str]:
    """The factory's verdict and run outcome, derived only from the structured findings."""
    if _findings_section(report) is None:
        return "CHANGES", "CHANGES (unparsed)"
    findings = parse_findings(report)
    blocking = [finding for finding in findings if finding.blocking]
    if blocking:
        return "CHANGES", f"CHANGES ({len(blocking)} blocking)"
    if findings:
        return "APPROVE", f"APPROVE ({len(findings)} below threshold)"
    return "APPROVE", "APPROVE"
