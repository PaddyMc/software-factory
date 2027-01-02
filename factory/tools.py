"""LangChain tools, scoped per role.

planner/reviewer: read-only. builder: + write/edit anywhere in the worktree + sandboxed run.
tester: + write/edit under test_paths + sandboxed run. verifier: read-only + sandboxed run.
Nobody gets commit, push, or database access.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from langchain_core.tools import tool

from . import globs

DENIED_COMMANDS = (
    r"\bgit\s+(push|commit|reset|checkout|switch|rebase|merge|tag|worktree|remote)(?![\w-])",
    r"\bsudo\b", r"\bterraform\b.*\b(apply|destroy)\b", r"\bgh\b", r"\bfactory\s+",
)
HIDDEN_DIRS = ("target", ".git", "node_modules", ".venv", "__pycache__")
READ_CAP = 400
RUN_HEAD = 50
RUN_TAIL = 150
RUN_CHARS = 20_000
DIFF_CHARS = 60_000
RUN_TIMEOUT_MAX = 1800

# A line naming one of these runs text as shell commands: `bash <<EOF`, `cat x | sh`, `sh -c '…'`, `eval "…"`.
_SCRIPT_READER = re.compile(r"(?:^|[\s/;&|(`])(?:(?:ba|da|k|z)?sh|eval|source)(?=[\s;&|)`]|$)")
_SUBSTITUTION = re.compile(r"(?<!\\)(?:\$\(|`)")
_HEREDOC = re.compile(r"<<(-?)[ \t]*(?:'([^'\n]*)'|\"([^\"\n]*)\"|\\?([^\s;&|<>()'\"`]+))")


def _line_at(command: str, i: int) -> str:
    start = command.rfind("\n", 0, i) + 1
    end = command.find("\n", i)
    return command[start:] if end < 0 else command[start:end]


def _in_arithmetic(command: str, i: int) -> bool:
    """Whether `i` is inside `$(( … ))` on its line, where `<<` shifts bits rather than opening a heredoc."""
    line = _line_at(command, i)[:i - command.rfind("\n", 0, i) - 1]
    return line.count("((") > line.count("))")


def _closing_quote(command: str, i: int) -> int:
    """The index of the quote that closes the one at `i`, or -1. A double-quoted string runs past the
    quotes inside its command substitutions: `"$(git log --format="%s")"`."""
    if command[i] == "'":
        return command.find("'", i + 1)
    j = i + 1
    while 0 <= j < len(command):
        if command[j] == "\\":
            j += 2
        elif command.startswith("$(", j):
            j = _closing_paren(command, j + 2)
        elif command[j] == "`":
            j = command.find("`", j + 1)
            j = j + 1 if j > 0 else -1
        elif command[j] == '"':
            return j
        else:
            j += 1
    return -1


def _closing_paren(command: str, j: int) -> int:
    """The index just past the `)` that closes a `$(` ending before `j`, or -1."""
    depth = 1
    while 0 <= j < len(command):
        ch = command[j]
        if ch == "\\":
            j += 2
        elif ch in "'\"":
            end = _closing_quote(command, j)
            j = end + 1 if end >= 0 else -1
        elif ch == "(":
            depth, j = depth + 1, j + 1
        elif ch == ")":
            depth, j = depth - 1, j + 1
            if depth == 0:
                return j
        else:
            j += 1
    return -1


def shell_text(command: str) -> str:
    """`command` with its data blanked out, for finding the commands it runs. Quoted strings and heredoc
    bodies are data, such as a test's source fed to `python3 - <<EOF` or a grep pattern, unless their line
    runs a shell (`bash <<EOF`, `sh -c '…'`, `eval`, a pipe into `sh`) or a double-quoted string substitutes
    a command (`"$(pwd)"`): then their commands go on lines of their own. An unclosed quote keeps the rest."""
    out: list[str] = []
    pending: list[tuple[str, bool, bool]] = []     # heredocs opened on this line: (word, <<-, keep the body)
    i, n = 0, len(command)
    while i < n:
        ch = command[i]
        if ch == "\n":
            out.append(ch)
            i += 1
            for word, tabs, keep in pending:       # each body runs to a line holding only its word
                while i < n:
                    end = command.find("\n", i)
                    end = n if end < 0 else end
                    line, i = command[i:end], end + 1
                    if (line.lstrip("\t") if tabs else line) == word:
                        break
                    if keep:
                        out.append(line + "\n")
            pending = []
        elif ch == "\\":
            out.append(" " if command[i + 1:i + 2] == "\n" else command[i:i + 2])     # a continued line joins
            i += 2
        elif ch == "#" and (i == 0 or command[i - 1] in " \t\n;&|("):
            end = command.find("\n", i)            # a comment: no quote in it opens a string
            end = n if end < 0 else end
            out.append(command[i:end])
            i = end
        elif ch in "'\"":
            end = _closing_quote(command, i)
            if end < 0:
                out.append(command[i:])
                break
            body = command[i + 1:end]
            runs = ch == '"' and _SUBSTITUTION.search(body)
            # A string a shell reads as a script, or one that substitutes a command, holds commands:
            # they go on their own lines. Any other string is data.
            code = runs or _SCRIPT_READER.search(_line_at(command, i))
            out.append(f"{ch}\n{shell_text(body)}\n{ch}" if code else ch * 2)
            i = end + 1
        elif (command.startswith("<<", i) and not command.startswith("<<<", i) and command[i - 1:i] != "<"
              and not _in_arithmetic(command, i) and (m := _HEREDOC.match(command, i))):
            word = next(g for g in m.group(2, 3, 4) if g is not None)
            pending.append((word, m.group(1) == "-", bool(_SCRIPT_READER.search(_line_at(command, i)))))
            out.append(m.group(0))
            i = m.end()
        else:
            out.append(ch)
            i += 1
    return "".join(out)


_COMMAND_BREAK = re.compile(r"\|\||&&|\$\(|[;&|(){}`\n]")
# What may come before the command word itself: variable assignments, keywords and commands that run another.
_LEADING = re.compile(
    r"(?:(?:\w+=(?:'[^']*'|\"[^\"]*\"|\S*)|then|do|else|elif|if|while|until|!|env|exec|command|builtin|nohup|nice"
    r"|time|xargs|uvx|uv\s+run|timeout\s+\S+|\S*python[\d.]*\s+-m)(?:\s+-\S+)*\s+)*")


def commands(command: str) -> list[str]:
    """Each simple command the shell runs, from its command word on (`uv run factory top` → `factory top`)."""
    words = []
    for part in _COMMAND_BREAK.split(shell_text(command)):
        part = part.strip()
        part = part[_LEADING.match(part).end():]
        words.append(re.sub(r"^\S*/(?=\S)", "", part))     # /usr/bin/gh → gh
    return [w for w in words if w]


def denied_pattern(command: str, extra: tuple[str, ...] = ()) -> str | None:
    """The first pattern that refuses `command`, or None. A built-in pattern must match where a command starts
    (`commands`), so a test's source, a grep pattern or a path that mentions `gh` or `factory` is no command.
    A project's own `denied_commands` (`extra`) match anywhere in the command as written."""
    words = commands(command)
    return (next((p for p in DENIED_COMMANDS if any(re.match(p, w) for w in words)), None)
            or next((p for p in extra if re.search(p, command)), None))


def one_line_shell_problem(command: str) -> str:
    """Why `command` is not one complete line of shell, as `bash -n` (which parses and runs nothing) finds it,
    or "". A heredoc's body needs lines of its own, and a note after a command is a syntax error."""
    if "\n" in command:
        return "it spans several lines"
    try:
        r = subprocess.run(["bash", "--noprofile", "--norc", "-n", "-c", command], capture_output=True, text=True,
                           timeout=10, env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")})
    except subprocess.TimeoutExpired:
        return "bash could not parse it"
    if "here-document" in r.stderr:
        return "a heredoc's body can't follow on the same line"
    if r.returncode:
        first = (r.stderr.strip().splitlines() or ["bash could not parse it"])[0]
        return re.sub(r"^bash: (?:-c: )?line \d+: ", "", first)
    return ""


class PathGuard:
    """File tools work in the worktree. Reads may also open dependency sources (crates, toolchain);
    writes stay out of git internals."""

    def __init__(self, root: Path, sources: tuple[Path, ...] = ()):
        self.root = root.resolve()
        self.sources = tuple(s.resolve() for s in sources)    # read-only: `Config.dependency_dirs()`

    def _abs(self, path: str) -> Path:
        return (self.root / Path(path).expanduser()).resolve()

    def rel(self, path: str) -> str:
        p = self._abs(path)
        if p != self.root and self.root not in p.parents:
            raise PermissionError(f"{path} is outside the worktree")
        return p.relative_to(self.root).as_posix()

    def readable(self, path: str) -> Path:
        p = self._abs(path)
        if any(p == r or r in p.parents for r in (self.root, *self.sources)):
            return p
        raise PermissionError(f"{path} is outside the worktree and the dependency sources "
                              f"({', '.join(map(str, self.sources))})")

    def check_write(self, path: str) -> str:
        rel = self.rel(path)
        if rel.split("/")[0] == ".git":
            raise PermissionError(f"write to {rel}: git internals are off limits")
        return rel


class WikiPathGuard(PathGuard):
    """An ingester may read the worktree but write only wiki pages, never the schema."""

    def __init__(self, root: Path, wiki_root: Path, sources: tuple[Path, ...] = ()):
        super().__init__(root, sources)
        self.wiki_root = wiki_root.resolve()
        self.schema = (wiki_root / "SCHEMA.md").resolve()

    def check_write(self, path: str) -> str:
        rel = super().check_write(path)
        resolved = (self.root / rel).resolve()
        if resolved != self.wiki_root and self.wiki_root not in resolved.parents:
            raise PermissionError(f"{path} is outside the wiki directory")
        if resolved == self.schema:
            raise PermissionError(f"{path}: SCHEMA.md is read-only")
        return rel


@dataclass
class ToolLog:
    written: list[str] = field(default_factory=list)
    commands: list[tuple[str, int]] = field(default_factory=list)


class OutputFiles:
    """The numbered, complete outputs cut during one agent run. The directory opens on the first save."""

    def __init__(self, directory: Path):
        self.directory = directory
        self.number = 0

    def save(self, kind: str, output: str) -> Path:
        self.number += 1
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / f"{kind}-{self.number:03d}.txt"
        path.write_text(output)
        return path


def _output_files(outputs: Path | OutputFiles | None) -> OutputFiles | None:
    if outputs is None or isinstance(outputs, OutputFiles):
        return outputs
    return OutputFiles(outputs)


def _run_cut(output: str) -> tuple[str, str, int, int, int] | None:
    """Head, tail, omitted lines, omitted characters and total lines, or None when output fits."""
    lines = output.splitlines()
    total = len(lines)
    if total <= RUN_HEAD + RUN_TAIL and len(output) <= RUN_CHARS:
        return None

    quarter = RUN_CHARS // 4
    if total <= RUN_HEAD + RUN_TAIL:
        # All the lines fit, but their characters do not: cut the one output into disjoint ends.
        whole = "\n".join(lines)
        head, tail = whole[:quarter], whole[-(RUN_CHARS - quarter):]
        omitted = whole[len(head):len(whole) - len(tail)]
        omitted_lines = len(omitted.splitlines())
    else:
        head = "\n".join(lines[:RUN_HEAD])
        tail = "\n".join(lines[-RUN_TAIL:])
        omitted_lines = total - RUN_HEAD - RUN_TAIL
        if len(head) + len(tail) > RUN_CHARS:
            old_head, old_tail = head, tail
            head, tail = head[:quarter], tail[-(RUN_CHARS - quarter):]
            omitted_lines += len(old_head[len(head):].splitlines())
            omitted_lines += len(old_tail[:len(old_tail) - len(tail)].splitlines())
    omitted_chars = max(0, len(output) - len(head) - len(tail))
    return head, tail, omitted_lines, omitted_chars, total


def read_tools(root: Path, guard: PathGuard, cap: int | None = None) -> list:
    @tool
    def read_file(path: str, start: int = 1, end: int | None = None) -> str:
        """Read a worktree-relative file, or a dependency's source by absolute path (e.g. ~/.cargo/registry/src/…).
        Lines are 1-indexed; `end` is inclusive. Output is numbered."""
        p = guard.readable(path)
        lines = p.read_text(errors="replace").splitlines()
        end = end or len(lines)
        if cap is None:
            return "\n".join(f"{i}\t{line}" for i, line in enumerate(lines[start - 1:end], start)) or "(empty)"
        stop = min(end, len(lines))
        window_end = min(stop, start - 1 + cap)
        window = lines[start - 1:window_end]
        out = "\n".join(f"{i}\t{line}" for i, line in enumerate(window, start)) or "(empty)"
        if window_end < stop:
            served = start - 1 + len(window)
            out += f"\n… {stop - served} more of {len(lines)} lines; read on from start {served + 1}"
        return out

    @tool
    def list_dir(path: str = ".") -> str:
        """List a worktree-relative directory, or a dependency source directory (non-recursive). Directories end with '/'."""
        p = guard.readable(path)
        return "\n".join(sorted(c.name + ("/" if c.is_dir() else "") for c in p.iterdir()
                                if c.name not in HIDDEN_DIRS)) or "(empty)"

    @tool
    def grep(pattern: str, path: str = ".", glob: str | None = None, max_lines: int = 200) -> str:
        """Regex search under a worktree-relative path or a dependency source. `glob` filters file names, e.g. '*.rs'."""
        p = guard.readable(path)
        if shutil.which("rg"):
            cmd = ["rg", "-n", "--no-heading", "-e", pattern, str(p)] + (["-g", glob] if glob else [])
        else:
            cmd = ["grep", "-rn", "-E", pattern, str(p)] + ([f"--include={glob}"] if glob else [])
        out = subprocess.run(cmd, capture_output=True, text=True, cwd=root).stdout
        lines = out.replace(str(root) + "/", "").splitlines()
        more = f"\n… {len(lines) - max_lines} more" if len(lines) > max_lines else ""
        return "\n".join(lines[:max_lines]) + more or "(no matches)"

    return [read_file, list_dir, grep]


def diff_tool(root: Path, base_sha: str, outputs: Path | OutputFiles | None = None,
              worktree: bool = False) -> list:
    files = _output_files(outputs)

    @tool
    def git_diff(path: str = "", stat: bool = False) -> str:
        """The change under review: against the base commit, optionally limited to a path or as --stat.
        Diffs over 60,000 characters keep their start and a marker; the full diff is saved when possible."""
        pathspec = ["--", path] if path else []
        comparison = base_sha if worktree else f"{base_sha}..HEAD"
        cmd = ["git", "diff", "--stat" if stat else "--patch", comparison] + pathspec
        out = subprocess.run(cmd, capture_output=True, text=True, cwd=root).stdout
        if worktree:
            listed = subprocess.run(["git", "ls-files", "--others", "--exclude-standard"] + pathspec,
                                    capture_output=True, text=True, cwd=root).stdout.splitlines()
            for name in listed:
                # `git diff <base>` does not include untracked pages; no-index keeps this tool read-only.
                out += subprocess.run(["git", "diff", "--no-index", "--stat" if stat else "--patch",
                                       "--", "/dev/null", name], capture_output=True, text=True, cwd=root).stdout
        if len(out) <= DIFF_CHARS:
            return out or "(no changes)"

        kept, left_out = out[:DIFF_CHARS], out[DIFF_CHARS:]
        saved = files.save("diff", out) if files is not None else None
        where = (f"Full diff: {saved}. grep it or read_file a range, or" if saved is not None
                 else "The full diff was not kept;")
        marker = (f"… {len(left_out):,} characters ({len(left_out.splitlines()):,} lines) left out. "
                  f"{where} narrow the diff with path= or stat=True.")
        return kept + "\n" + marker

    return [git_diff]


def write_tools(root: Path, guard: PathGuard, log: ToolLog, allowed: tuple[str, ...] | None = None) -> list:
    @tool
    def write_file(path: str, content: str) -> str:
        """Create or overwrite a worktree-relative file."""
        try:
            rel = guard.check_write(path)
            if allowed is not None and not globs.matches_any(rel, allowed):
                raise PermissionError(f"{rel} is outside test_paths ({', '.join(allowed)})")
        except PermissionError as e:
            return f"refused: {e}"
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        log.written.append(rel)
        return f"wrote {rel}"

    @tool
    def edit_file(path: str, old: str, new: str) -> str:
        """Replace exactly one occurrence of `old` with `new` in a worktree-relative file."""
        try:
            rel = guard.check_write(path)
            if allowed is not None and not globs.matches_any(rel, allowed):
                raise PermissionError(f"{rel} is outside test_paths ({', '.join(allowed)})")
        except PermissionError as e:
            return f"refused: {e}"
        p = root / rel
        text = p.read_text()
        n = text.count(old)
        if n != 1:
            return f"error: `old` occurs {n} times in {rel}; it must occur exactly once"
        p.write_text(text.replace(old, new, 1))
        log.written.append(rel)
        return f"edited {rel}"

    return [write_file, edit_file]


def run_tool(sandbox, log: ToolLog, extra_denied: tuple[str, ...] = (),
             outputs: Path | OutputFiles | None = None) -> list:
    extra_denied = tuple(extra_denied)
    files = _output_files(outputs)

    @tool
    def run(command: str, timeout: int = 900) -> str:
        """Run a shell command in the sandboxed worktree (builds, tests…). No network, no secrets;
        git commit/push and gh are refused (the factory commits for you). Timeout defaults to 900s and is
        clamped to 1800s. Output over 200 lines or 20,000 characters keeps its first 50 and last 150 lines
        around a marker; the complete output is saved when the agent run has an output directory."""
        pat = denied_pattern(command, extra_denied)
        if pat is not None:
            return f"refused: command matches denied pattern {pat!r}"
        clamped = timeout > RUN_TIMEOUT_MAX
        r = sandbox.run(command, timeout=min(timeout, RUN_TIMEOUT_MAX))
        log.commands.append((command, r.code))
        prefix = f"exit {r.code}\n" + ("timeout clamped to 1800s\n" if clamped else "")
        cut = _run_cut(r.output)
        if cut is None:
            return prefix + "\n".join(r.output.splitlines())

        head, tail, omitted_lines, omitted_chars, total = cut
        saved = files.save("run", r.output) if files is not None else None
        where = (f"Full output: {saved}. grep it or read_file a range." if saved is not None
                 else "The full output was not kept.")
        marker = (f"… {omitted_lines:,} of {total:,} lines ({omitted_chars:,} characters) left out. {where}")
        return prefix + head + "\n" + marker + "\n" + tail

    return [run]
