import re
import subprocess
from pathlib import Path

import pytest

from conftest import git

from factory import config as C
from factory import tools
from factory.sandbox import Result, Unsandboxed
from factory.tools import (PathGuard, ToolLog, denied_pattern, diff_tool, read_tools, run_tool,
                           write_tools)


@pytest.fixture
def wt(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/a.rs").write_text("fn a() {}\n")
    return tmp_path


def _tools(wt, home=None):
    log, guard = ToolLog(), PathGuard(wt, C.Config().dependency_dirs(home) if home else ())
    ts = read_tools(wt, guard) + write_tools(wt, guard, log) + run_tool(Unsandboxed(wt), log)
    return {t.name: t for t in ts}, log


def test_writes_go_anywhere_in_the_worktree_but_git(wt):
    t, log = _tools(wt)
    assert t["write_file"].invoke({"path": "src/b.rs", "content": "x"}) == "wrote src/b.rs"
    assert t["write_file"].invoke({"path": "Cargo.toml", "content": "x"}) == "wrote Cargo.toml"
    assert t["write_file"].invoke({"path": ".git/config", "content": "x"}).startswith("refused")
    assert t["write_file"].invoke({"path": "../escape.txt", "content": "x"}).startswith("refused")
    assert not (wt.parent / "escape.txt").exists() and log.written == ["src/b.rs", "Cargo.toml"]


def test_edit_requires_unique_match(wt):
    t, _ = _tools(wt)
    assert t["edit_file"].invoke({"path": "src/a.rs", "old": "fn a", "new": "fn b"}) == "edited src/a.rs"
    assert "occurs 0 times" in t["edit_file"].invoke({"path": "src/a.rs", "old": "nope", "new": "x"})


def test_reads_cannot_escape_worktree(wt):
    t, _ = _tools(wt)
    assert "fn a" in t["read_file"].invoke({"path": "src/a.rs"})
    with pytest.raises(PermissionError):
        t["read_file"].invoke({"path": "../../etc/passwd"})


def test_reads_reach_dependency_sources_only(wt, tmp_path_factory):
    home = tmp_path_factory.mktemp("home")
    crate = home / ".cargo/registry/src/index.crates.io-x/serde-1.0.0/src"
    crate.mkdir(parents=True)
    (crate / "lib.rs").write_text("pub mod message;\n")
    (home / ".cargo/credentials.toml").write_text("token = 'secret'\n")
    t, _ = _tools(wt, home)
    assert t["read_file"].invoke({"path": str(crate / "lib.rs")}) == "1\tpub mod message;"
    assert t["list_dir"].invoke({"path": str(crate)}) == "lib.rs"
    assert "lib.rs:1:pub mod message;" in t["grep"].invoke({"pattern": "message", "path": str(crate)})
    for outside in (home / ".cargo/credentials.toml", home / ".cargo/registry/src/../../credentials.toml"):
        with pytest.raises(PermissionError, match="outside the worktree and the dependency sources"):
            t["read_file"].invoke({"path": str(outside)})
    assert t["write_file"].invoke({"path": str(crate / "lib.rs"), "content": "x"}).startswith("refused")


@pytest.mark.parametrize("cmd", ["git commit -am x", "git push origin x", "gh pr create", "sudo ls",
                                 "terraform apply", "factory status"])
def test_run_refuses_privileged_commands(wt, cmd):
    t, log = _tools(wt)
    assert t["run"].invoke({"command": cmd}).startswith("refused") and log.commands == []


@pytest.mark.parametrize("cmd", [
    "uv run factory top",
    "cd src && gh pr list",
    "FACTORY_HOME=$(mktemp -d) uv run --offline factory run demo-t01",
    "uv run python -m factory run demo-t01",
    "/usr/bin/gh pr list",
    "if true; then gh pr list; fi",
    "bash -c 'gh pr merge 1'",
    "bash <<'EOF'\ngit push origin main\nEOF",
    "cat <<EOF | sh\ngh pr merge 1\nEOF",
    'echo "$(factory run demo-t01)"',
    "ls  # don't\nfactory run demo-t01",
    "echo 'unclosed\nfactory run demo-t01",
    "ls\n# a comment, don't\nfactory run demo-t01",
    "echo $((1<<2))\nfactory run demo-t01\n2",
])
def test_run_refuses_a_denied_command_wherever_the_shell_runs_it(wt, cmd):
    t, log = _tools(wt)
    assert t["run"].invoke({"command": cmd}).startswith("refused") and log.commands == []


@pytest.mark.parametrize("cmd", [
    "python3 - <<'EOF'\nfrom factory import agents\nprint(agents.READ_CAP)\nEOF",
    'python3 -c "from factory import agents"',
    'grep -rn "factory run\\|gh pr view" docs',
    "cat > /tmp/fake_gh.py <<'PY'\nsubprocess.run(['gh', 'pr', 'view'])\ngit commit -qm init\nPY",
    'cd "$(pwd)" && cat >> tests/test_x.py <<\'PY\'\nassert "factory run" in out\nPY',
    "cd /work/software-factory 2>/dev/null; ruff check factory tests",
    "git merge-base HEAD origin/main",
    "which gh; cat bin/gh-state.json",
    "ruff check \\\n  factory tests",
])
def test_text_that_only_mentions_a_denied_command_is_no_command(cmd):
    # Test sources, grep patterns, paths and heredoc bodies: the board's testers were refused 113 of these.
    assert denied_pattern(cmd) is None


def test_a_projects_own_denied_commands_match_anywhere():
    assert denied_pattern('psql -c "DROP TABLE users"', (r"DROP TABLE",)) == "DROP TABLE"


def test_run_executes_in_worktree(wt):
    t, log = _tools(wt)
    assert t["run"].invoke({"command": "ls src"}).startswith("exit 0\na.rs")
    assert log.commands == [("ls src", 0)]


# Output too long for the agent to read whole: a cut keeps its head and tail around one marker
# line, and the complete output is saved beside the run's transcript where the agent can read and
# grep it (run-output-t01).


def _numbers(marker: str) -> list[int]:
    """The integers a marker line states, however their thousands are grouped (1,250 or 1250)."""
    return [int(n) for n in re.findall(r"\d+", marker.replace(",", ""))]


def _cut(result: str, full: str) -> tuple[str, str, str]:
    """The (head, marker, tail) a cut result kept of `full`, the complete output the sandbox
    returned: a prefix of it, the one marker line between, then a suffix of it."""
    lines = result.split("\n")
    assert lines[0] == "exit 0", lines[0]
    for m in range(1, len(lines) - 1):
        marker, head, tail = lines[m], "\n".join(lines[1:m]), "\n".join(lines[m + 1:])
        if not marker or not head or not tail:
            continue
        if not full.startswith(head):
            continue
        if not (full.endswith(tail) or full.rstrip("\n").endswith(tail)):
            continue
        return head, marker, tail
    pytest.fail(f"no marker line between a kept head and tail of the output: {result[:120]!r}")


def _capped_lines() -> tuple[list[str], str]:
    """300 lines of 999 characters: kept as head and tail they are 199,998 characters, so the
    20,000-character cap keeps a quarter from the head's start and the rest from the tail's end,
    and both cuts land exactly between lines."""
    lines = [f"{i:03d}" + "x" * 996 for i in range(1, 301)]
    return lines, "\n".join(lines) + "\n"


def _diff_repo(root: Path) -> tuple[Path, str]:
    """A throwaway git repository on an empty base commit, ready for a `git_diff`."""
    repo = root / "diff-repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "commit", "-q", "--allow-empty", "-m", "base")
    return repo, git(repo, "rev-parse", "HEAD")


def _diff_output(repo: Path, base: str) -> str:
    """The complete `git diff --patch <base>..HEAD` the tool reads."""
    return subprocess.run(["git", "diff", "--patch", f"{base}..HEAD"], cwd=repo,
                          capture_output=True, text=True).stdout


def test_a_long_run_output_keeps_head_and_tail_and_says_what_was_cut(wt):
    t, _ = _tools(wt)              # no output directory: nothing keeps this run's full output
    short = t["run"].invoke({"command": "seq 1 5"})            # within every limit: returned whole
    assert short.rstrip("\n").split("\n") == ["exit 0", "1", "2", "3", "4", "5"]

    long = t["run"].invoke({"command": "seq 1 1000"})          # 1,000 lines: longer than head + tail
    lines = long.splitlines()
    assert lines[0] == "exit 0"
    assert lines[1:51] == [str(i) for i in range(1, 51)]        # the first tools.RUN_HEAD lines
    assert lines[52:-150] == []                                # one marker line between them
    assert lines[-150:] == [str(i) for i in range(851, 1001)]   # the last tools.RUN_TAIL lines
    marker = lines[51]
    numbers = _numbers(marker)
    assert 800 in numbers and 1000 in numbers     # the lines left out, and the output's total lines
    shown = sum(len("\n".join(chunk)) for chunk in (lines[1:51], lines[52:]))
    left_out = len("".join(f"{i}\n" for i in range(1, 1001))) - shown
    assert any(abs(n - left_out) <= 2 for n in numbers)         # the characters left out
    assert "not kept" in marker.lower()          # no output directory: the full output was not kept


def test_run_output_is_capped_in_characters(wt):
    lines, full = _capped_lines()
    (wt / "cap.txt").write_text(full)
    t, _ = _tools(wt)
    result = t["run"].invoke({"command": "cat cap.txt"})

    head, marker, tail = _cut(result, full)         # a prefix, one marker line, then a suffix
    quarter = tools.RUN_CHARS // 4                  # a quarter of the cap from the head's start
    assert len(head) + len(tail) <= tools.RUN_CHARS  # the kept output never exceeds the cap
    assert quarter - 2 <= len(head) <= quarter      # a quarter of RUN_CHARS from the start
    assert tools.RUN_CHARS - quarter - 2 <= len(tail) <= tools.RUN_CHARS - quarter   # the rest from the end
    left_out = len(full) - len(head) - len(tail)
    assert any(abs(n - left_out) <= 2 for n in _numbers(marker))   # the marker counts what the cap removed


def test_a_cut_run_output_is_saved_readable_and_not_writable(wt, tmp_path_factory):
    out = tmp_path_factory.mktemp("agent") / "out"    # the agent run's output directory, outside the worktree
    guard = PathGuard(wt, (out,))                      # the agent may read it, as a dependency source
    log = ToolLog()
    ts = read_tools(wt, guard) + write_tools(wt, guard, log) + run_tool(Unsandboxed(wt), log, outputs=out)
    t = {x.name: x for x in ts}
    whole = "".join(f"{i}\n" for i in range(1, 301))    # what `seq 1 300` prints

    first = t["run"].invoke({"command": "seq 1 300"})   # cut: 300 lines is longer than head + tail
    assert "run-001.txt" in first                       # the marker names the saved file
    assert "grep" in first.lower() and "read_file" in first     # and says to grep it or read a range
    assert (out / "run-001.txt").read_text() == whole   # the complete output, as the sandbox returned it

    second = t["run"].invoke({"command": "seq 1 300"})
    assert "run-002.txt" in second and (out / "run-002.txt").read_text() == whole

    t["run"].invoke({"command": "seq 1 5"})              # within the limits: nothing saved for it
    assert sorted(p.name for p in out.iterdir()) == ["run-001.txt", "run-002.txt"]

    saved = out / "run-001.txt"
    assert t["read_file"].invoke({"path": str(saved), "start": 298}) == "298\t298\n299\t299\n300\t300"
    assert t["list_dir"].invoke({"path": str(out)}) == "run-001.txt\nrun-002.txt"
    found = t["grep"].invoke({"pattern": "^300$", "path": str(out)})
    assert "run-001.txt" in found and "run-002.txt" in found and ":300:300" in found
    assert t["write_file"].invoke({"path": str(saved), "content": "clobbered"}).startswith("refused")
    assert t["edit_file"].invoke({"path": str(saved), "old": "1", "new": "2"}).startswith("refused")
    assert saved.read_text() == whole                    # refused: the saved output is intact


class _Recording:
    """A sandbox that records the timeout each command ran with, returning a fixed output."""

    def __init__(self, output: str = "ok\n"):
        self.output, self.timeouts = output, []

    def run(self, cmd: str, timeout: int = 1800):
        self.timeouts.append(timeout)
        return Result(0, self.output)


def test_run_timeout_is_clamped_to_the_gate_limit():
    box = _Recording()
    run = {x.name: x for x in run_tool(box, ToolLog())}["run"]

    desc = run.description
    assert "1800" in desc                            # the model reads the timeout ceiling it clamps at
    assert "last 200" not in desc                   # the old claim about long output is gone
    assert "saved" in desc.lower() or "kept" in desc.lower()

    assert run.invoke({"command": "true"}).startswith("exit 0")
    assert box.timeouts == [900]                    # the default timeout stays 900

    clamped = run.invoke({"command": "true", "timeout": 3600})
    assert box.timeouts[-1] == tools.RUN_TIMEOUT_MAX == 1800   # a request over the ceiling is clamped
    assert "clamped to 1800s" in clamped.splitlines()[1]        # the line after `exit N` says so

    plain = run.invoke({"command": "true", "timeout": 120})
    assert box.timeouts[-1] == 120 and "clamp" not in plain.lower()   # under it: no note


def test_a_cut_git_diff_says_so_and_saves_the_whole_diff(tmp_path):
    repo, base = _diff_repo(tmp_path)
    out = tmp_path / "agent-out"                     # the agent run's output directory

    (repo / "small.txt").write_text("hello\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "small")
    t = {x.name: x for x in diff_tool(repo, base, outputs=out)}
    small = _diff_output(repo, base)
    assert 0 < len(small) < tools.DIFF_CHARS
    assert t["git_diff"].invoke({}) == small         # a diff within the cut is returned as today
    assert not out.exists() or not any(out.iterdir())  # and nothing is saved for it

    (repo / "big.txt").write_text("x" * 70000 + "\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "big")
    whole = _diff_output(repo, base)
    assert len(whole) > tools.DIFF_CHARS             # the patch is longer than the cut

    result = t["git_diff"].invoke({})
    kept = whole[:tools.DIFF_CHARS]
    assert result.startswith(kept)                   # the first DIFF_CHARS characters…
    marker = result[len(kept):].strip("\n")
    assert marker and "\n" not in marker             # …then one marker line
    numbers = _numbers(marker)
    assert len(whole) - len(kept) in numbers         # the characters left out
    assert re.search(r"\d+ lines?", marker.replace(",", ""))    # and the lines left out
    assert "diff-001.txt" in marker                   # the saved file
    assert "path" in marker and "stat=True" in marker  # `path` or `stat=True` narrows the diff
    assert (out / "diff-001.txt").read_text() == whole  # the complete diff, saved
