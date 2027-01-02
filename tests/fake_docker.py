"""A fake docker CLI for tests.

`install()` (or the `fake_docker` fixture) puts it on PATH, so no test needs Docker, an
image or the network. It records every call's arguments, keeps fake images as directories
that hold an image's filesystem, and runs the commands of `docker exec` and of a one-shot
`docker run` with bash in the given directory (`-w`, else the first bind mount, else the
image's root), mapping the absolute paths inside them the way the container would see
them: bind targets resolve to their sources, other paths into the image's filesystem, and
paths neither has stay as they are. A command's environment is the image's PATH plus its
`-e` flags — none of the host's is passed through. An image's PATH — `docker image
inspect`'s Config.Env, and a command's default environment — is a `PATH` file inside the
image when it has one, else the default below; `docker image inspect` also reports the
image's `Size`, its directory's byte total.

The calls it answers (anything else exits 2, so an unmodelled call fails loudly):

    docker info | version                      the daemon answers
    docker image inspect IMAGE [-f FMT]        the image's id with -f, else a JSON document
                                               holding Id, Config.Env and Size; exit 1 when
                                               the image isn't in docker-images/
    docker pull IMAGE                          the image is copied from docker-registry/ into
                                               docker-images/, so it answers as present; exit
                                               1 when the registry has no such image
    docker images -q [IMAGE]                   the ids of the images that exist
    docker run [-d] [--rm] [flags] IMAGE [CMD…] -d registers a container and prints its id;
                                               with a command and no -d it runs now, and
                                               without --rm a stopped container remains
    docker exec [-w DIR] [-e K=V]… ID CMD…     CMD runs with bash in DIR
    docker rm [-f] ID…                         the container is forgotten

`daemon-down` beside the script makes every call fail with docker's unreachable-daemon
error. `docker-state.json` beside it holds `{"calls": […], "containers": {ID: …}}`, which
`FakeDocker.calls()` and `.containers()` read back.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

IMAGE_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"  # the image's PATH

FAKE_DOCKER = r'''#!__PYTHON__
# Test double for the docker CLI; tests/fake_docker.py documents what it answers.
import hashlib, json, os, re, shlex, shutil, subprocess, sys, uuid

HERE = os.path.dirname(os.path.abspath(__file__))
IMAGES = os.path.join(HERE, "docker-images")
REGISTRY = os.path.join(HERE, "docker-registry")
STATE = os.path.join(HERE, "docker-state.json")
IMAGE_PATH = "__IMAGE_PATH__"
BASH = shutil.which("bash") or "/bin/bash"

# the flags docker takes a separate value for; every other -argument is a switch
VALUE_FLAGS = ("--network", "--user", "-u", "--tmpfs", "--label", "-l", "--security-opt",
               "--cap-drop", "--cap-add", "--entrypoint", "-v", "--volume", "--mount",
               "-w", "--workdir", "-e", "--env", "--name", "--pull", "--platform",
               "--memory", "--cpus", "--pids-limit", "--hostname", "--stop-timeout",
               "--health-cmd", "--restart", "--add-host", "--attach", "--cidfile")

PATH_TOKEN = re.compile(r"(?<![$\w.@/])/[\w@.+!-]+(?:/[\w@.+!-]+)*/?")


def parse(argv):
    """(ordered [(flag, value)], [(index in argv, positional)]) with `--flag=value` folded."""
    opts, pos = [], []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--":
            pos += list(enumerate(argv[i + 1:], i + 1))
            break
        if a.startswith("-"):
            flag, eq, inline = a.partition("=")
            if eq:
                opts.append((flag, inline))
            elif flag in VALUE_FLAGS and i + 1 < len(argv):
                opts.append((flag, argv[i + 1]))
                i += 1
            else:
                opts.append((flag, None))
        else:
            pos.append((i, a))
        i += 1
    return opts, pos


def opt(opts, *names):
    return next((v for f, v in opts if v is not None and f in names), None)


def flags(opts, *names):
    return [v for f, v in opts if v is not None and f in names]


def env_of(opts):
    env = {}
    for v in flags(opts, "-e", "--env"):
        if "=" in v:
            k, _, x = v.partition("=")
            env[k] = x
    return env


def mounts_of(opts):
    """[(target, source, writable)] from the call's -v/--volume/--mount arguments."""
    out = []
    for spec in flags(opts, "-v", "--volume", "--mount"):
        if spec.startswith("type="):
            bits = spec.split(",")
            fields = dict(b.split("=", 1) for b in bits if "=" in b)
            if fields.get("type", "bind") != "bind":
                continue
            source, target = fields.get("source", ""), fields.get("target", "")
            writable = not any(b in ("ro", "readonly") for b in bits if "=" not in b)
        else:
            parts = spec.split(":")
            source, target = parts[0], parts[1]
            writable = "ro" not in ([] if len(parts) < 3 else parts[2].split(","))
        out.append([target, source, writable])
    return out


def image_dir(name):
    return os.path.join(IMAGES, name)


def image_id(name):
    return hashlib.sha256(name.encode()).hexdigest()[:12]


def image_path(name):
    """The image's PATH: a PATH file the image carries, else the default below."""
    try:
        with open(os.path.join(image_dir(name), "PATH")) as held:
            return held.read().strip()
    except OSError:
        return IMAGE_PATH


def image_size(name):
    """The image's byte total, as `docker image inspect` reports a real image's."""
    total = 0
    for base, _dirs, files in os.walk(image_dir(name)):
        for held in files:
            try:
                total += os.path.getsize(os.path.join(base, held))
            except OSError:
                pass
    return total


def image_prefix(path, imgdir):
    """The longest prefix of `path` that exists in the image's filesystem."""
    parts = [p for p in path.split("/") if p]
    for i in range(len(parts), 0, -1):
        cand = os.path.join(imgdir, *parts[:i])
        if os.path.exists(cand):
            return os.path.join(cand, *parts[i:]) if i < len(parts) else cand
    return None


def mapped(path, mounts, imgdir):
    """A container path as the fake runs it: bind targets to their sources, other paths
    into the image's filesystem, and a directory the host has as itself; else None."""
    for target, source, _w in sorted(mounts, key=lambda m: len(m[0]), reverse=True):
        if path == target or path.startswith(target.rstrip("/") + "/"):
            return source + path[len(target):]
    hit = image_prefix(path, imgdir)
    if hit is not None:
        return hit
    return path if os.path.isdir(path) else None


def rewrite(text, mounts, imgdir):
    """Rewrite the absolute paths of a command as the container would see them."""
    def one(m):
        p = m.group(0)
        slash = p.endswith("/")
        body = p.rstrip("/")
        for target, source, _w in sorted(mounts, key=lambda m: len(m[0]), reverse=True):
            if body == target or body.startswith(target.rstrip("/") + "/"):
                return source + body[len(target):] + ("/" if slash else "")
        hit = image_prefix(body, imgdir)
        return hit + ("/" if slash else "") if hit else p
    return PATH_TOKEN.sub(one, text)


def workdir_of(opts, mounts):
    return opt(opts, "-w", "--workdir") or next(
        (t for t, s, _w in mounts if t == s and os.path.isdir(s)),
        mounts[0][0] if mounts else "/")


def execute(image, mounts, tail, extra, workdir):
    """Run `tail` with bash in the mapped workdir, print its output, return its code."""
    imgdir = image_dir(image)
    cwd = mapped(workdir, mounts, imgdir)
    if cwd is None:
        print("fake docker: no directory for " + workdir, file=sys.stderr)
        return 127
    text = rewrite(" ".join(shlex.quote(t) for t in tail), mounts, imgdir)
    env = {"PATH": image_path(image), "HOME": "/root"}
    env.update(extra)
    try:
        p = subprocess.run([BASH, "-c", text], cwd=cwd, env=env,
                            capture_output=True, text=True)
    except OSError as e:
        print("fake docker: " + str(e), file=sys.stderr)
        return 127
    sys.stdout.write(p.stdout)
    sys.stderr.write(p.stderr)
    return p.returncode % 256


def load():
    return json.load(open(STATE)) if os.path.exists(STATE) else {"calls": [], "containers": {}}


def save(state):
    json.dump(state, open(STATE, "w"))


def main():
    state = load()
    argv = sys.argv[1:]
    state["calls"].append(argv)
    save(state)                                     # recorded before anything runs
    if os.path.exists(os.path.join(HERE, "daemon-down")):
        print("Cannot connect to the Docker daemon at unix:///var/run/docker.sock",
              file=sys.stderr)
        print("Is the docker daemon running?", file=sys.stderr)
        return 1
    cmd, rest = (argv[0] if argv else ""), argv[1:]
    if cmd in ("info", "version"):
        print("fake docker: the daemon answers")
        return 0
    if cmd == "image" and rest[:1] == ["inspect"]:
        opts, pos = parse(rest[1:])
        name = pos[0][1] if pos else ""
        if not os.path.isdir(image_dir(name)):
            print("Error: No such image: " + name, file=sys.stderr)
            return 1
        if opt(opts, "-f", "--format") is not None:
            print(image_id(name))
        else:
            print(json.dumps([{"Id": "sha256:" + image_id(name),
                               "Config": {"Env": ["PATH=" + image_path(name)]},
                               "Size": image_size(name)}]))
        return 0
    if cmd == "pull":
        _, pos = parse(rest)
        missing = [p for _, p in pos
                   if not os.path.isdir(os.path.join(REGISTRY, p))]
        for _, name in pos:
            if name in missing or os.path.isdir(image_dir(name)):
                continue
            shutil.copytree(os.path.join(REGISTRY, name), image_dir(name))
        if missing:
            for name in missing:
                print("pull access denied for " + name + ", repository does not exist"
                      " or may require 'docker login'", file=sys.stderr)
            return 1
        for _, name in pos:
            print("Status: Downloaded image for " + name)
        return 0
    if cmd == "images":
        _, pos = parse(rest)
        names = [p for _, p in pos]
        if not names:
            names = sorted(os.listdir(IMAGES)) if os.path.isdir(IMAGES) else []
        for name in names:
            if os.path.isdir(image_dir(name)):
                print(image_id(name))
        return 0
    if cmd == "run":
        opts, pos = parse(rest)
        at = next((i for i, (_, p) in enumerate(pos) if os.path.isdir(image_dir(p))), None)
        if at is None:
            missing = pos[0][1] if pos else ""
            print("Unable to find image '" + missing + "' locally", file=sys.stderr)
            print("tests never pull: create docker-images/" + missing, file=sys.stderr)
            return 1
        image, raw = pos[at][1], pos[at][0]
        mounts = mounts_of(opts)
        if any(f in ("-d", "--detach") for f, _ in opts):
            cid = uuid.uuid4().hex[:12]
            state["containers"][cid] = {"image": image, "mounts": mounts}
            save(state)
            print(cid)
            return 0
        code = execute(image, mounts, rest[raw + 1:], env_of(opts), workdir_of(opts, mounts))
        if not any(f == "--rm" for f, _ in opts):
            state["containers"][uuid.uuid4().hex[:12]] = {"image": image, "mounts": mounts,
                                                          "running": False}
            save(state)
        return code
    if cmd == "exec":
        opts, pos = parse(rest)
        at = next((i for i, (_, p) in enumerate(pos) if p in state["containers"]), None)
        if at is None:
            print("Error: No such container: " + (pos[0][1] if pos else ""), file=sys.stderr)
            return 1
        cid, raw = pos[at][1], pos[at][0]
        box = state["containers"][cid]
        if box.get("running") is False:
            print("Error response from daemon: container " + cid + " is not running",
                  file=sys.stderr)
            return 1
        return execute(box["image"], box["mounts"], rest[raw + 1:], env_of(opts),
                       workdir_of(opts, box["mounts"]))
    if cmd == "rm":
        opts, pos = parse(rest)
        ids = [p for _, p in pos]
        gone = [c for c in ids if c in state["containers"]]
        for c in gone:
            del state["containers"][c]
        if len(gone) < len(ids) and not any(f in ("-f", "--force") for f, _ in opts):
            print("Error: No such container: " + next(c for c in ids if c not in gone),
                  file=sys.stderr)
            return 1
        save(state)
        for c in gone:
            print(c)
        return 0
    print("fake docker: unsupported call: " + " ".join(argv), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
'''


class FakeDocker:
    """The installed fake: its bin, its images root and the state it records into."""

    def __init__(self, bin: Path):
        self.bin = Path(bin)
        self.images = self.bin / "docker-images"
        self.registry = self.bin / "docker-registry"
        self.state = self.bin / "docker-state.json"

    def docker(self) -> str:
        """The fake CLI's path, for tests that run it without PATH."""
        return str(self.bin / "docker")

    def image(self, name: str, files: dict[str, str] | None = None,
              *, pullable: bool = False) -> Path:
        """Create a fake image: a directory holding the image's filesystem, in the
        registry (so only `docker pull` makes it present) when `pullable`, else among
        the images the daemon already has. Returns the directory."""
        img = (self.registry if pullable else self.images) / name
        img.mkdir(parents=True, exist_ok=True)
        for rel, text in (files or {}).items():
            p = img / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        return img

    def calls(self) -> list[list[str]]:
        """Every recorded docker call's arguments, in order."""
        return json.loads(self.state.read_text())["calls"] if self.state.exists() else []

    def containers(self) -> dict:
        """The containers `docker run` started and nothing has removed, in start order."""
        return json.loads(self.state.read_text())["containers"] if self.state.exists() else {}

    def daemon_down(self) -> None:
        """Make every docker call fail with docker's unreachable-daemon error."""
        (self.bin / "daemon-down").touch()


def install(bin: Path) -> FakeDocker:
    """Write the fake docker CLI into `bin` (created), beside its images root and state."""
    bin = Path(bin)
    bin.mkdir(parents=True, exist_ok=True)
    exe = bin / "docker"
    exe.write_text(FAKE_DOCKER.replace("__PYTHON__", sys.executable)
                                .replace("__IMAGE_PATH__", IMAGE_PATH))
    exe.chmod(0o755)
    return FakeDocker(bin)


@pytest.fixture
def fake_docker(tmp_path: Path, monkeypatch) -> FakeDocker:
    """The fake docker CLI on PATH, ahead of any real one, recording into a throwaway bin."""
    fake = install(tmp_path / "docker-bin")
    monkeypatch.setenv("PATH", f"{fake.bin}{os.pathsep}{os.environ['PATH']}")
    return fake
