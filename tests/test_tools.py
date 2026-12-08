import pytest

from factory import config as C
from factory.sandbox import Unsandboxed
from factory.tools import PathGuard, ToolLog, denied_pattern, read_tools, run_tool, write_tools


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
