import shutil
from pathlib import Path

import pytest

from factory.sandbox import Bwrap
from conftest import git

pytestmark = pytest.mark.skipif(shutil.which("bwrap") is None, reason="bubblewrap not installed")


@pytest.fixture
def sbx(tmp_path, monkeypatch):
    monkeypatch.setenv("FACTORY_TEST_SECRET_TOKEN", "leak")
    wt = tmp_path / "wt"
    wt.mkdir()
    return Bwrap(wt, tmp_path / "cache")


def test_worktree_is_writable(sbx):
    r = sbx.run("echo hi > out.txt && cat out.txt")
    assert r.code == 0 and r.output.strip() == "hi"
    assert (sbx.worktree / "out.txt").read_text() == "hi\n"


def test_home_and_secrets_are_hidden(sbx):
    r = sbx.run("ls -A ~ ; env")
    assert "FACTORY_TEST_SECRET_TOKEN" not in r.output and "leak" not in r.output
    for hidden in (".ssh", ".config", ".aws", ".local/share/factory"):
        assert sbx.run(f"test -e ~/{hidden}").code != 0, hidden


def test_host_filesystem_is_read_only(sbx):
    assert sbx.run("touch /etc/factory-test").code != 0
    assert sbx.run("touch /usr/factory-test").code != 0


def test_no_network_by_default(sbx):
    r = sbx.run("cat /proc/net/dev | tail -n +3 | cut -d: -f1 | tr -d ' '")
    assert r.output.split() == ["lo"]


def test_network_when_asked(tmp_path):
    wt = tmp_path / "wt2"
    wt.mkdir()
    r = Bwrap(wt, tmp_path / "cache", network=True).run("cat /proc/net/dev | tail -n +3 | wc -l")
    assert int(r.output.strip()) >= 1


def test_sandbox_settings_come_from_config(tmp_path, monkeypatch):
    from factory.config import SandboxConfig
    home = tmp_path / "home"
    (home / ".tool").mkdir(parents=True)
    (home / ".tool/secret").write_text("x")
    monkeypatch.setattr("factory.sandbox._home", lambda: home)
    wt = tmp_path / "wt3"
    wt.mkdir()
    cfg = SandboxConfig(ro_binds=("~/.tool", "~/.absent"), rw_binds=(), hide=("~/.tool/secret",), path=("~/.tool/bin",),
                        env={"TOOL_CACHE": "{cache}/tool"}, offline_env={"TOOL_OFFLINE": "1"}, cache_dirs=("tool",))
    b = Bwrap(wt, tmp_path / "cache", cfg=cfg)
    argv = b.argv("true")
    assert ["--ro-bind", str(home / ".tool"), str(home / ".tool")] == argv[argv.index(str(home / ".tool")) - 1:][:3]
    assert str(home / ".absent") not in argv                                   # missing paths are skipped
    assert ["--ro-bind", "/dev/null", str(home / ".tool/secret")] == argv[argv.index("/dev/null") - 1:][:3]
    env = b.env()
    assert env["TOOL_CACHE"] == str(tmp_path / "cache/tool") and env["TOOL_OFFLINE"] == "1"
    assert env["PATH"].startswith(f"{home}/.tool/bin:") and "CARGO_HOME" not in env
    assert (tmp_path / "cache/tool").is_dir()
    assert "TOOL_OFFLINE" not in Bwrap(wt, tmp_path / "cache", network=True, cfg=cfg).env()


def _mounts(argv):
    """Every --bind/--ro-bind an argument list carries, as its (flag, source, destination)."""
    return [(argv[i], argv[i + 1], argv[i + 2])
            for i, a in enumerate(argv) if a in ("--bind", "--ro-bind")]


def test_a_readonly_worktree_refuses_writes(tmp_path):
    """A `shell: readonly` step's `run` tool executes in a sandbox that binds its worktree and the
    worktree's git admin directory read-only (`Bwrap(worktree_readonly=True)`, mirroring
    `cache_readonly`): a command that writes into the worktree fails and the worktree is unchanged
    after it, while the cache and /tmp stay writable and reads still work."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "README.md").write_text("base\n")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "init")
    wt = tmp_path / "wt"
    git(repo, "worktree", "add", "-q", "-b", "work", str(wt))
    admin = Path(git(wt, "rev-parse", "--git-dir"))       # the linked worktree's private admin dir
    cache = tmp_path / "cache"
    box = Bwrap(wt, cache, worktree_readonly=True)

    mounts = _mounts(box.argv("true"))
    assert ("--ro-bind", str(wt.resolve()), str(wt.resolve())) in mounts       # the worktree, read-only
    assert ("--bind", str(wt.resolve()), str(wt.resolve())) not in mounts
    assert ("--ro-bind", str(admin), str(admin)) in mounts                     # its git admin dir too
    assert ("--bind", str(admin), str(admin)) not in mounts
    assert ("--bind", str(cache), str(cache)) in mounts                        # the cache stays writable

    assert box.run("git rev-parse HEAD").code == 0                             # reads still work
    r = box.run("touch leak.txt")                                               # a write into the worktree
    assert r.code != 0 and not (wt / "leak.txt").exists()
    r = box.run('touch "$(git rev-parse --git-dir)/probe"')                      # nor into its git admin
    assert r.code != 0 and not (admin / "probe").exists()
    assert box.run("touch /tmp/factory-probe").code == 0                        # /tmp stays writable
    assert box.run(f"touch '{cache}/probe'").code == 0                          # and so does the cache
    assert (cache / "probe").exists()
    assert git(wt, "status", "--porcelain") == ""                               # unchanged after the step
    assert Bwrap(wt, cache).run("touch out.txt").code == 0                      # the writable worktree isn't


def test_a_readonly_shell_never_has_network(tmp_path):
    """A read-only shell never shares the network, whatever the run's --network: a sandbox built
    with `worktree_readonly=True` drops --share-net even when the run asked for a network, so a
    command inside sees only the loopback interface."""
    wt = tmp_path / "wt"
    wt.mkdir()
    box = Bwrap(wt, tmp_path / "cache", network=True, worktree_readonly=True)
    assert "--share-net" in Bwrap(wt, tmp_path / "cache", network=True).argv("true")   # writable asks for it
    assert "--share-net" not in box.argv("true")                                      # readonly never shares it
    r = box.run("cat /proc/net/dev | tail -n +3 | cut -d: -f1 | tr -d ' '")
    assert r.code == 0 and r.output.split() == ["lo"]                                 # loopback only
