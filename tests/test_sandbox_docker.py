"""The Docker sandbox: a config with an `image` runs every command in a container of it.

tests/fake_docker.py stands in for the docker CLI, so no test here needs Docker, an
image or the network: it records every call, keeps its images as directories that hold
the image's filesystem, and runs what a `docker exec` (and a one-shot `docker run`) is
given with bash, mapping container paths the way the container would see them. Each
test checks a line of docs/plans/external-evals.md#a-docker-sandbox's task t01.
"""

import os
import shutil
import subprocess
import sys
import textwrap

import pytest

from conftest import git
from fake_docker import IMAGE_PATH, fake_docker
from factory import config as C
from factory import sandbox as S

IMAGE = "demo-img"        # the fake image every test creates under the fake's images root
MOUNT = "/testbed"        # where the worktree is also mounted inside the container
IGNORED = "*.egg-info/\nbuild/\n__pycache__/\nartifacts.dat\n"    # the seeding test's .gitignore

# what `_positionals` skips to find a recorded call's own arguments (the fake's own list)
VALUE_FLAGS = ("-w", "--workdir", "-e", "--env", "-u", "--user", "-l", "--label",
               "--network", "--tmpfs", "--security-opt", "--cap-drop", "--entrypoint",
               "-v", "--volume", "--mount", "--name", "--pull", "--platform")


def _value(call, *flags):
    """A flag's value in a recorded call: `--flag value` or `--flag=value`; the first hit."""
    for i, a in enumerate(call):
        if a in flags and i + 1 < len(call):
            return call[i + 1]
        for f in flags:
            if a.startswith(f + "="):
                return a[len(f) + 1:]
    return None


def _values(call, *flags):
    """Every value a flag takes in a recorded call, `--flag value` and `--flag=value` both."""
    out = []
    for i, a in enumerate(call):
        if a in flags and i + 1 < len(call):
            out.append(call[i + 1])
        elif any(a.startswith(f + "=") for f in flags):
            out.append(a.partition("=")[2])
    return out


def _positionals(call):
    """The non-flag arguments of a recorded call: each flag's value is skipped too."""
    out, i = [], 1                                  # the call's first word is the subcommand
    while i < len(call):
        a = call[i]
        if a == "--":
            return out + call[i + 1:]
        if a.startswith("-"):
            i += 2 if "=" not in a and a in VALUE_FLAGS else 1
        else:
            out.append(a)
            i += 1
    return out


def _entrypoint(call):
    """The entrypoint a recorded run call overrides the image's with."""
    for i, a in enumerate(call):
        if a == "--entrypoint":
            return call[i + 1] if i + 1 < len(call) else None
        if a.startswith("--entrypoint="):
            return a.partition("=")[2]
    return None


def _mounts(call):
    """The binds of a recorded call: target -> (source, writable)."""
    out = {}
    for spec in _values(call, "-v", "--volume", "--mount"):
        if spec.startswith("type="):
            bits = spec.split(",")
            fields = dict(b.split("=", 1) for b in bits if "=" in b)
            source, target = fields.get("source", ""), fields.get("target", "")
            writable = not any(b in ("ro", "readonly") for b in bits if "=" not in b)
        else:
            parts = spec.split(":")
            source, target = parts[0], parts[1]
            writable = "ro" not in ([] if len(parts) < 3 else parts[2].split(","))
        out[target] = (source, writable)
    return out


def _checkout(root, tag):
    """A git repository with a src/ file and the .gitignore the seeding test relies on."""
    (root / "src").mkdir(parents=True, exist_ok=True)
    (root / ".gitignore").write_text(IGNORED)
    (root / "src" / "code.py").write_text(f"tracked {tag}\n")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "init")
    return root


def _ignored_files(root, tag, names):
    """Git-ignored working files: what `git ls-files --others --ignored --exclude-standard`
    lists and the seeding copies, tagged so a test can tell whose they are."""
    for name in names:
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"{name} {tag}\n")


def test_a_config_image_selects_the_docker_sandbox(fake_docker, tmp_path):
    """A config with an image means the Docker sandbox, with or without --no-sandbox; a
    config without one keeps make's behaviour exactly as it was."""
    fake_docker.image(IMAGE)
    wt = tmp_path / "wt"
    wt.mkdir()
    cfg = C.SandboxConfig(image=IMAGE)
    for sandbox in (True, False):
        assert isinstance(S.make(wt, tmp_path / "cache", sandbox=sandbox, cfg=cfg), S.Docker), \
            "an image selects the Docker sandbox whatever --no-sandbox says"

    no_image = C.SandboxConfig()
    assert isinstance(S.make(wt, tmp_path / "cache", sandbox=False, cfg=no_image), S.Unsandboxed)
    if shutil.which("bwrap"):
        assert isinstance(S.make(wt, tmp_path / "cache", cfg=no_image), S.Bwrap)
    else:
        with pytest.raises(RuntimeError, match="bubblewrap"):
            S.make(wt, tmp_path / "cache", cfg=no_image)


def test_docker_config_keys_are_validated():
    """`image` and `mount` are new sandbox keys, both defaulting to none: `mount` must be
    absolute and needs an image, and with an image the bubblewrap defaults don't apply."""
    s = C.parse({}).sandbox
    assert s.image is None and s.mount is None
    # without an image the bubblewrap defaults are exactly as before
    assert s.path == ("~/.cargo/bin", "~/.local/bin") and "CARGO_HOME" in s.env
    assert s.offline_env == {"CARGO_NET_OFFLINE": "true", "UV_OFFLINE": "1"}
    assert s.ro_binds == ("~/.rustup", "~/.local/bin", "~/.local/share/uv")

    s = C.parse({"sandbox": {"image": "swerebench/demo"}}).sandbox
    assert s.image == "swerebench/demo" and s.mount is None
    assert s.path == () and s.env == {} and s.offline_env == {}    # no bubblewrap defaults

    s = C.parse({"sandbox": {"image": "i", "mount": "/testbed", "path": ["/opt/env/bin"],
                             "env": {"X": "1"}, "offline_env": {"Y": "2"}}}).sandbox
    assert s.mount == "/testbed" and s.path == ("/opt/env/bin",)
    assert s.env == {"X": "1"} and s.offline_env == {"Y": "2"}     # what the config says is kept

    for data, error in [
        ({"sandbox": {"image": "i", "mount": "testbed"}}, "mount"),    # relative
        ({"sandbox": {"mount": "/testbed"}}, "image"),                  # mount without image
        ({"sandbox": {"image": "i", "colour": "red"}}, "unknown key"),
    ]:
        with pytest.raises(C.ConfigError, match=error):
            C.parse(data)


def test_one_container_per_sandbox_with_no_network_and_the_host_user(fake_docker, tmp_path):
    """The first run starts one detached container per sandbox — offline, read-only with a
    writable /tmp, as the host's uid and gid, every capability dropped, no new privileges,
    the worktree labelled on it, and `sleep infinity` as its command — and every run after
    reuses it."""
    fake_docker.image(IMAGE)
    wt = tmp_path / "wt"
    wt.mkdir()
    cfg = C.SandboxConfig(image=IMAGE)
    box = S.make(wt, tmp_path / "cache", cfg=cfg)
    assert fake_docker.calls() == []                # nothing starts before the first run
    assert box.run("true").code == 0
    assert box.run("true").code == 0

    runs = [c for c in fake_docker.calls() if c[0] == "run"]
    assert len(runs) == 1                           # one container per sandbox, however many runs
    run = runs[0]
    assert "-d" in run or "--detach" in run
    assert _value(run, "--network") == "none"
    assert "--read-only" in run
    assert _value(run, "--tmpfs") == "/tmp"
    assert _value(run, "--user", "-u") == f"{os.getuid()}:{os.getgid()}"
    assert _value(run, "--cap-drop") == "ALL"
    assert _value(run, "--security-opt") == "no-new-privileges"
    assert f"factory.sandbox={wt}" in _values(run, "--label", "-l")
    assert _entrypoint(run) == ""                    # the image's entrypoint is replaced
    assert run[-3:] == [IMAGE, "sleep", "infinity"]

    ids = list(fake_docker.containers())
    assert len(ids) == 1
    for call in fake_docker.calls():                 # every run was an exec in that container
        if call[0] == "exec":
            assert _positionals(call)[0] == ids[0]

    # a sandbox with network keeps --network none off its container run
    other_wt = tmp_path / "wt2"
    other_wt.mkdir()
    other = S.make(other_wt, tmp_path / "cache", network=True, cfg=cfg)
    assert other.run("true").code == 0
    runs = [c for c in fake_docker.calls() if c[0] == "run"]
    assert len(runs) == 2 and _value(runs[1], "--network") != "none"
    execs = [c for c in fake_docker.calls() if c[0] == "exec"]
    assert len(fake_docker.containers()) == 2
    assert _positionals(execs[-1])[0] == list(fake_docker.containers())[1]


def test_only_the_worktree_and_its_git_dirs_are_mounted(fake_docker, tmp_path):
    """A container mounts the worktree at its own path and at `mount`, the git common dir
    read-only and the git admin dir writable — nothing else of the host, and never the
    Docker socket; a plain checkout mounts its worktree alone, as Bwrap binds."""
    _checkout(fake_docker.image(IMAGE) / MOUNT.strip("/"), "image")
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "main.py").write_text("x\n")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "init")
    wt = tmp_path / "wt"                            # a linked worktree: common and admin differ
    git(repo, "worktree", "add", "-q", str(wt), "-b", "topic")
    common, admin = repo / ".git", repo / ".git" / "worktrees" / "wt"

    box = S.make(wt, tmp_path / "cache", cfg=C.SandboxConfig(image=IMAGE, mount=MOUNT))
    assert box.run("true").code == 0
    run = next(c for c in fake_docker.calls() if c[0] == "run" and ("-d" in c or "--detach" in c))
    assert _mounts(run) == {
        str(wt): (str(wt), True),                   # the worktree at its own path
        MOUNT: (str(wt), True),                     # and at `mount`
        str(common): (str(common), False),          # the git common dir read-only
        str(admin): (str(admin), True),             # the worktree's admin dir writable
    }
    assert not any("docker.sock" in a for a in run)

    # a plain checkout has no linked git dirs: only the worktree, as Bwrap binds
    plain = _checkout(tmp_path / "plain", "plain")
    box = S.make(plain, tmp_path / "cache", cfg=C.SandboxConfig(image=IMAGE))
    assert box.run("true").code == 0
    runs = [c for c in fake_docker.calls() if c[0] == "run" and ("-d" in c or "--detach" in c)]
    assert _mounts(runs[-1]) == {str(plain): (str(plain), True)}
    assert not any("docker.sock" in a for a in runs[-1])


def test_commands_run_in_the_worktree_with_the_config_path_and_env(fake_docker, tmp_path,
                                                                   monkeypatch):
    """Every run is a docker exec in the worktree directory: HOME is /tmp, PATH is the
    config's path ahead of the image's, the config's env applies, and its offline_env
    only without network; nothing of the host's environment is passed through."""
    fake_docker.image(IMAGE)
    wt = _checkout(tmp_path / "wt", "worktree")
    cfg = C.SandboxConfig(image=IMAGE, path=("/opt/env/bin", "/opt/env/sbin"),
                          env={"DOCK_HOME": "/seed"}, offline_env={"DOCK_OFFLINE": "1"})
    box = S.make(wt, tmp_path / "cache", cfg=cfg)

    r = box.run("pwd")
    assert r.code == 0 and r.output.strip() == str(wt)
    assert box.run("echo $HOME").output.strip() == "/tmp"
    assert box.run("echo $PATH").output.strip() == "/opt/env/bin:/opt/env/sbin:" + IMAGE_PATH
    assert box.run("echo $DOCK_HOME").output.strip() == "/seed"
    assert box.run("echo ${DOCK_OFFLINE:-unset}").output.strip() == "1"
    assert box.run("exit 3").code == 3

    monkeypatch.setenv("FACTORY_DOCKER_TEST_SECRET", "host-secret")
    assert "host-secret" not in box.run("env").output

    online = S.make(wt, tmp_path / "cache", network=True, cfg=cfg)
    assert online.run("echo ${DOCK_OFFLINE:-unset}").output.strip() == "unset"


def test_a_timed_out_command_is_stopped_in_the_container(fake_docker, tmp_path):
    """A command that outlives its timeout returns Bwrap's timeout Result, and the command
    itself is stopped inside the container — it does not outlive the docker exec."""
    fake_docker.image(IMAGE)
    wt = tmp_path / "wt"
    wt.mkdir()
    box = S.make(wt, tmp_path / "cache", cfg=C.SandboxConfig(image=IMAGE))

    r = box.run("echo $$ > sleeper.pid; sleep 60", timeout=2)
    assert r.code == -1 and r.output == "timeout after 2s"          # Bwrap's timeout Result

    # a later run must find the sleeper dead: the container stopped it, not the client
    poll = ("for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20; "
            'do kill -0 "$(cat sleeper.pid)" 2>/dev/null || { echo stopped; exit 0; }; '
            "sleep 0.2; done; echo still-running; exit 1")
    r = box.run(poll)
    assert "stopped" in r.output and "still-running" not in r.output


def test_mount_seeds_the_images_ignored_files_without_overwriting(fake_docker, tmp_path):
    """With a mount, a short-lived offline container of the image, running as the host
    user, copies the image's git-ignored files under the mount into the worktree before
    the sandbox's container starts — leaving out build/ and __pycache__, and without
    overwriting files the worktree already has — and is then removed."""
    image = _checkout(fake_docker.image(IMAGE) / MOUNT.strip("/"), "image")
    _ignored_files(image, "image", ["artifacts.dat", "build/result.txt",
                                    "__pycache__/code.pyc", "demo.egg-info/PKG-INFO"])
    wt = _checkout(tmp_path / "wt", "worktree")
    _ignored_files(wt, "worktree", ["demo.egg-info/PKG-INFO"])   # already there: must survive

    box = S.make(wt, tmp_path / "cache", cfg=C.SandboxConfig(image=IMAGE, mount=MOUNT))
    assert box.run("true").code == 0
    assert box.run("true").code == 0

    assert (wt / "artifacts.dat").read_text() == "artifacts.dat image\n"   # seeded from the image
    assert (wt / "demo.egg-info" / "PKG-INFO").read_text() == \
        "demo.egg-info/PKG-INFO worktree\n"                               # not overwritten
    assert (wt / "src" / "code.py").read_text() == "tracked worktree\n"   # tracked files stay
    assert not (wt / "build").exists() and not (wt / "__pycache__").exists()

    calls = fake_docker.calls()
    seeds = [c for c in calls if c[0] == "run" and "-d" not in c and "--detach" not in c]
    mains = [c for c in calls if c[0] == "run" and ("-d" in c or "--detach" in c)]
    assert len(seeds) == 1 and len(mains) == 1      # seeded once, before the container starts
    assert calls.index(seeds[0]) < calls.index(mains[0])
    assert _value(seeds[0], "--network") == "none"  # the short-lived container is offline
    assert _value(seeds[0], "--user", "-u").split(":")[0] == str(os.getuid())
    assert len(fake_docker.containers()) == 1        # and it is removed: only the sandbox's stays


def test_close_removes_the_container_once(fake_docker, tmp_path):
    """close() removes the sandbox's container exactly once however often it is called,
    and any container still open when the interpreter exits is removed with it."""
    fake_docker.image(IMAGE)
    idle = tmp_path / "idle"
    idle.mkdir()
    idle_box = S.make(idle, tmp_path / "cache", cfg=C.SandboxConfig(image=IMAGE))
    idle_box.close()                                # nothing started: nothing to remove
    assert fake_docker.calls() == []

    wt = tmp_path / "wt"
    wt.mkdir()
    box = S.make(wt, tmp_path / "cache", cfg=C.SandboxConfig(image=IMAGE))
    assert box.run("true").code == 0
    cid = next(iter(fake_docker.containers()))
    box.close()
    box.close()                                     # a second close changes nothing
    rms = [c for c in fake_docker.calls() if c[0] == "rm"]
    assert len(rms) == 1 and _positionals(rms[0])[0] == cid
    assert not fake_docker.containers()

    # a sandbox that is never closed: its container must not outlive the interpreter
    exit_wt = tmp_path / "exit-wt"
    exit_wt.mkdir()
    code = textwrap.dedent(f"""
        from pathlib import Path
        from factory import sandbox
        from factory.config import SandboxConfig
        box = sandbox.make(Path({str(exit_wt)!r}), Path({str(tmp_path / "cache")!r}),
                           cfg=SandboxConfig(image={IMAGE!r}))
        print(box.run("echo hi").output.strip())
        # no close(): the interpreter exit removes the container
    """)
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert "hi" in out.stdout
    assert fake_docker.calls()[-1][0] == "rm"       # the exit hook removed the open container
    rms = [c for c in fake_docker.calls() if c[0] == "rm"]
    assert len(rms) == 2 and _positionals(rms[0])[0] != _positionals(rms[1])[0]
    assert not fake_docker.containers()


def test_a_missing_docker_or_image_is_refused(tmp_path, monkeypatch, fake_docker):
    """The first run refuses, naming the problem: no docker command on PATH, an
    unreachable daemon, or an image that isn't present locally — never pulled."""
    wt = tmp_path / "wt"
    wt.mkdir()
    cache = tmp_path / "cache"
    ghost = "ghost-img"

    # no docker on PATH at all
    empty = tmp_path / "no-docker"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    box = S.make(wt, cache, cfg=C.SandboxConfig(image=ghost))
    with pytest.raises(RuntimeError, match="(?i)docker"):
        box.run("true")

    # the daemon is down: docker answers nothing
    monkeypatch.setenv("PATH", f"{fake_docker.bin}{os.pathsep}{empty}")
    fake_docker.daemon_down()
    box = S.make(wt, cache, cfg=C.SandboxConfig(image=ghost))
    with pytest.raises(RuntimeError, match="(?i)daemon"):
        box.run("true")

    # the image isn't present locally: the refusal names docker pull and the image
    (fake_docker.bin / "daemon-down").unlink()
    box = S.make(wt, cache, cfg=C.SandboxConfig(image=ghost))
    with pytest.raises(RuntimeError) as e:
        box.run("true")
    assert "docker pull" in str(e.value) and ghost in str(e.value)

    assert not [c for c in fake_docker.calls() if c[0] == "run"]    # nothing was started
    assert not fake_docker.containers()
