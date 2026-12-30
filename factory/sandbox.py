"""Command sandbox for agent `run` tools and verification gates.

`Bwrap` runs a command under bubblewrap: the host filesystem is read-only, $HOME,
/tmp and /run are empty tmpfs (no ssh keys, gh tokens, cloud configs, docker
socket), the environment is cleared, there is no network unless asked for, and
only the task worktree plus build caches are writable. The factory database is
not visible inside, so agents cannot change task state.
"""

from __future__ import annotations

import atexit
import json
import os
import re
import shlex
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .config import SandboxConfig

SECRET_ENV = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL|AUTH", re.I)


@dataclass
class Result:
    code: int
    output: str


def _home() -> Path:
    return Path.home()


def _admin_dir(worktree: Path) -> Path | None:
    """The worktree's private git admin dir (.git/worktrees/<name>), if it is a linked worktree."""
    gitfile = worktree / ".git"
    if gitfile.is_file():
        m = re.match(r"gitdir: (.+)", gitfile.read_text().strip())
        if m:
            return (worktree / m.group(1)).resolve()
    return None


@dataclass
class Bwrap:
    worktree: Path
    cache_dir: Path                       # $FACTORY_HOME/cache: shared build caches
    network: bool = False
    extra_rw: list[Path] = field(default_factory=list)
    cfg: SandboxConfig = field(default_factory=SandboxConfig)
    cache_readonly: bool = False
    worktree_readonly: bool = False

    def _expand(self, value: str) -> str:
        return value.replace("{cache}", str(self.cache_dir)).replace("~", str(_home()), 1 if value.startswith("~") else 0)

    def env(self) -> dict[str, str]:
        path = [self._expand(p) for p in self.cfg.path] + ["/usr/local/bin", "/usr/bin", "/bin"]
        env = {"HOME": str(_home()), "PATH": ":".join(path), "LANG": "C.UTF-8", "TERM": "dumb"}
        env |= {k: self._expand(v) for k, v in self.cfg.env.items()}
        if not self.network or self.worktree_readonly:
            env |= {k: self._expand(v) for k, v in self.cfg.offline_env.items()}
        return env

    def argv(self, cmd: str) -> list[str]:
        home = _home()
        wt = self.worktree.resolve()
        a = ["bwrap", "--die-with-parent", "--unshare-all"]
        if self.network and not self.worktree_readonly:
            a.append("--share-net")
        a += ["--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
              "--tmpfs", "/tmp", "--tmpfs", "/run", "--tmpfs", str(home)]
        for paths, flag in ((self.cfg.rw_binds, "--bind"), (self.cfg.ro_binds, "--ro-bind")):
            for p in map(Path, map(self._expand, paths)):
                if p.exists():
                    a += [flag, str(p), str(p)]
        for f in map(Path, map(self._expand, self.cfg.hide)):
            if f.exists():
                a += ["--ro-bind", "/dev/null", str(f)]
        for d in self.cfg.cache_dirs:
            (self.cache_dir / d).mkdir(parents=True, exist_ok=True)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        a += ["--ro-bind" if self.cache_readonly else "--bind", str(self.cache_dir), str(self.cache_dir)]
        admin = _admin_dir(wt)
        if admin is not None:
            common = admin.parent.parent  # <repo>/.git
            a += ["--ro-bind", str(common), str(common),
                  "--ro-bind" if self.worktree_readonly else "--bind", str(admin), str(admin)]
        for p in self.extra_rw:
            a += ["--bind", str(p), str(p)]
        a += ["--ro-bind" if self.worktree_readonly else "--bind", str(wt), str(wt),
              "--chdir", str(wt), "--clearenv"]
        for k, v in self.env().items():
            a += ["--setenv", k, v]
        return a + ["bash", "-c", cmd]

    def run(self, cmd: str, timeout: int = 1800) -> Result:
        return _exec(self.argv(cmd), cwd=self.worktree, env=None, timeout=timeout)


@dataclass
class Docker:
    """A persistent, offline container; only the worktree and its git dirs cross the host boundary."""
    worktree: Path
    cache_dir: Path                        # unused: Docker does not expose the host's build caches
    network: bool = False
    cfg: SandboxConfig = field(default_factory=SandboxConfig)
    _container: str | None = field(default=None, init=False)
    _docker: str | None = field(default=None, init=False)
    _image_path: str = field(default="", init=False)
    image_id: str = field(default="", init=False)
    _closed: bool = field(default=False, init=False)

    def _preflight(self) -> None:
        docker = shutil.which("docker")
        if docker is None:
            raise RuntimeError("Docker is required by sandbox.image, but the docker command is not on PATH")
        try:
            info = subprocess.run([docker, "info"], capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise RuntimeError(f"Docker daemon is unreachable: {e}") from None
        if info.returncode:
            detail = (info.stdout + info.stderr).strip()
            raise RuntimeError(f"Docker daemon is unreachable{': ' + detail if detail else ''}")
        image = self.cfg.image
        try:
            inspected = subprocess.run([docker, "image", "inspect", image],
                                       capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise RuntimeError(f"Could not inspect Docker image {image}: {e}") from None
        if inspected.returncode:
            detail = (inspected.stdout + inspected.stderr).strip()
            raise RuntimeError(f"Docker image {image!r} is not present locally; "
                               f"run `docker pull {image}` first{': ' + detail if detail else ''}")
        try:
            document = json.loads(inspected.stdout)
            metadata = document[0] if isinstance(document, list) else document
            image_env = metadata.get("Config", {}).get("Env") or []
            self.image_id = metadata.get("Id", "")
        except (AttributeError, IndexError, TypeError, json.JSONDecodeError):
            image_env = []
        self._image_path = next((v[5:] for v in image_env if isinstance(v, str) and v.startswith("PATH=")),
                                "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin")
        self._docker = docker

    def _invoke(self, args: list[str], timeout: int = 30) -> subprocess.CompletedProcess:
        assert self._docker is not None
        return subprocess.run([self._docker, *args], capture_output=True, text=True, timeout=timeout)

    def _seed(self) -> None:
        """Copy the image checkout's ignored build products without hiding them under the worktree bind."""
        wt = self.worktree.resolve()
        mount = self.cfg.mount
        assert mount is not None
        script = f"""set -euo pipefail
mount={shlex.quote(mount)}
dest={shlex.quote(str(wt))}
git -c safe.directory="$mount" -C "$mount" ls-files --others --ignored --exclude-standard -z |
while IFS= read -r -d '' file; do
    case "/$file/" in
        */build/*|*/__pycache__/*) continue ;;
    esac
    target="$dest/$file"
    if [ ! -e "$target" ] && [ ! -L "$target" ]; then
        mkdir -p "$(dirname "$target")"
        cp -a -- "$mount/$file" "$target"
    fi
done
"""
        args = ["run", "--rm", "--pull", "never", "--network", "none",
                "--user", f"{os.getuid()}:{os.getgid()}", "--volume", f"{wt}:{wt}",
                "--workdir", mount, "--entrypoint", "", self.cfg.image, "bash", "-c", script]
        seeded = self._invoke(args, timeout=300)
        if seeded.returncode:
            detail = (seeded.stdout + seeded.stderr).strip()
            raise RuntimeError(f"Could not seed ignored files from Docker image {self.cfg.image}"
                               f"{': ' + detail if detail else ''}")

    def _start(self) -> None:
        if self._closed:
            raise RuntimeError("Docker sandbox is closed")
        self._preflight()
        if self.cfg.mount is not None:
            self._seed()
        wt = self.worktree.resolve()
        args = ["run", "-d", "--pull", "never"]
        if not self.network:
            args += ["--network", "none"]
        args += ["--read-only", "--tmpfs", "/tmp", "--user", f"{os.getuid()}:{os.getgid()}",
                 "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                 "--label", f"factory.sandbox={wt}", "--volume", f"{wt}:{wt}"]
        if self.cfg.mount is not None and Path(self.cfg.mount) != wt:
            args += ["--volume", f"{wt}:{self.cfg.mount}"]
        admin = _admin_dir(wt)
        if admin is not None:
            common = admin.parent.parent
            args += ["--volume", f"{common}:{common}:ro", "--volume", f"{admin}:{admin}"]
        args += ["--entrypoint", "", self.cfg.image, "sleep", "infinity"]
        started = self._invoke(args)
        if started.returncode:
            detail = (started.stdout + started.stderr).strip()
            raise RuntimeError(f"Could not start Docker sandbox for {wt}{': ' + detail if detail else ''}")
        self._container = started.stdout.strip()
        if not self._container:
            raise RuntimeError(f"Docker did not return a container id for {wt}")
        atexit.register(self.close)

    def run(self, cmd: str, timeout: int = 1800) -> Result:
        if self._container is None:
            self._start()
        wt = self.worktree.resolve()
        path = ":".join([*(self.cfg.path or ()), self._image_path])
        env = dict(self.cfg.env or {})
        if not self.network:
            env |= self.cfg.offline_env or {}
        env |= {"HOME": "/tmp", "PATH": path}
        args = ["exec", "--workdir", str(wt)]
        for key, value in env.items():
            args += ["--env", f"{key}={value}"]
        args += [self._container, "timeout", "--kill-after=1s", f"{max(timeout, 0.001)}s",
                 "bash", "-c", cmd]
        # Give coreutils timeout time to terminate the whole command before killing only the client.
        result = _exec([self._docker, *args], cwd=self.worktree, env=None, timeout=timeout + 5)
        if result.code in (-1, 124):
            return Result(-1, f"timeout after {timeout}s")
        return result

    def close(self) -> None:
        container, self._container = self._container, None
        self._closed = True
        if container is None:
            return
        try:
            self._invoke(["rm", "-f", container])
        except (OSError, subprocess.TimeoutExpired):
            pass                         # interpreter-exit cleanup must not abort the process


@dataclass
class Unsandboxed:
    """No isolation beyond a scrubbed environment. Tests and --no-sandbox only."""
    worktree: Path
    network: bool = True

    def run(self, cmd: str, timeout: int = 1800) -> Result:
        env = {k: v for k, v in os.environ.items() if not SECRET_ENV.search(k)}
        return _exec(["bash", "-c", cmd], cwd=self.worktree, env=env, timeout=timeout)


def _exec(argv: list[str], cwd: Path, env: dict | None, timeout: int) -> Result:
    try:
        p = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return Result(-1, f"timeout after {timeout}s")
    return Result(p.returncode, p.stdout + p.stderr)


def available() -> bool:
    return shutil.which("bwrap") is not None


def make(worktree: Path, cache_dir: Path, *, sandbox: bool = True, network: bool = False,
         cfg: SandboxConfig | None = None, cache_readonly: bool = False):
    cfg = cfg or SandboxConfig()
    if cfg.image is not None:
        return Docker(worktree, cache_dir, network=network, cfg=cfg)
    if not sandbox:
        return Unsandboxed(worktree, network=True)
    if not available():
        raise RuntimeError("bubblewrap (bwrap) is required; install it or pass --no-sandbox")
    return Bwrap(worktree, cache_dir, network=network, cfg=cfg,
                 cache_readonly=cache_readonly)
