"""Scratch check of the git scenarios the t04 worker tests build (devbox-t04). Run it by hand:

    uv run python tests/scratch_t04_check.py

It rebuilds each fixture from nothing — a checkout with a bare origin, a trunk that moves on
without it, and each way a checkout can fail to fast-forward — and asserts the git facts those
tests rely on, through the same helpers (conftest.git, test_worker._origin_advances). It runs no
factory code, so it passes with or without the checkout updater. Throwaway, like
tests/scratch_driver.py: NOT a deliverable.
"""
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from conftest import DEMO_CONFIG, git, plan_text                  # noqa: E402
from test_worker import _origin_advances, _plans, _sha, _task     # noqa: E402


def build(tmp: Path) -> Path:
    """The repo fixture's setup, by hand: a checkout on main pushed to a bare origin."""
    origin = tmp / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    r = tmp / "repo"
    (r / "docs/plans/demo").mkdir(parents=True)
    (r / "docs/plans/demo/demo.md").write_text(plan_text())
    (r / "AGENTS.md").write_text("# Demo repo\n")
    (r / ".factory").mkdir()
    (r / ".factory/config.yaml").write_text(DEMO_CONFIG)
    (r / ".gitignore").write_text("__pycache__/\n")
    git(r, "init", "-q", "-b", "main")
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", "init")
    git(r, "remote", "add", "origin", str(origin))
    git(r, "push", "-q", "-u", "origin", "main")
    return r


def maybe(*args, cwd) -> int:
    """A git command that is allowed to fail: its exit code."""
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True).returncode


def check() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="t04-fixtures-"))
    repo = build(tmp)
    origin = Path(git(repo, "remote", "get-url", "origin"))

    # an editable install's stand-in: the factory package lives inside the checkout
    package = repo / "factory"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "worker.py").write_text("# the code this worker runs from\n")
    _plans(repo, alpha=_task("a-t01"))
    old = _sha(repo)

    # the trunk moves on without the checkout: two commits, the first a whole new plan
    new = _origin_advances(repo, {"docs/plans/late/late.md": plan_text(_task("late-t01"))},
                           {"landed.txt": "merged onto the trunk\n"})
    assert _sha(repo) == old, "the push must not move the checkout"
    assert git(origin, "rev-list", "--count", f"{old}..{new}") == "2", "origin gained two commits"
    assert maybe("merge-base", "--is-ancestor", old, new, cwd=origin) == 0, "HEAD is an ancestor"
    assert git(repo, "status", "--porcelain") == "", "the checkout is clean"

    # untracked files don't block a fast-forward, and nothing of theirs is swept away
    (repo / "notes.txt").write_text("a note no command asked for\n")
    git(repo, "fetch", "-q", "origin", "main")
    git(repo, "merge", "--ff-only", "FETCH_HEAD")
    assert _sha(repo) == new, "the fast-forward went through"
    assert (repo / "notes.txt").read_text() == "a note no command asked for\n"

    # a change under the package directory: the merge changes exactly the file the tests mean
    merged = _origin_advances(repo, {"factory/worker.py": "# the code this worker runs from, merged\n"})
    git(repo, "fetch", "-q", "origin", "main")
    assert git(repo, "diff", "--name-only", "HEAD", "FETCH_HEAD") == "factory/worker.py"
    git(repo, "merge", "--ff-only", "FETCH_HEAD")        # clean: it goes through
    assert _sha(repo) == merged

    # tracked changes show in the working tree, and a merge that would overwrite one is refused
    tracked = repo / "AGENTS.md"
    clean = tracked.read_text()
    restyled = _origin_advances(repo, {"AGENTS.md": clean + "restyled on the trunk\n"})
    tracked.write_text(clean + "a local edit in progress\n")
    assert "M AGENTS.md" in git(repo, "status", "--porcelain"), "the edit is visible"
    git(repo, "fetch", "-q", "origin", "main")
    assert maybe("merge", "--ff-only", "FETCH_HEAD", cwd=repo) != 0, "the dirty merge is refused"
    tracked.write_text(clean)
    git(repo, "merge", "--ff-only", "FETCH_HEAD")        # once it's restored, it goes through
    assert _sha(repo) == restyled

    # local commits origin doesn't have: exactly two, and no fast-forward either way
    for i in (1, 2):
        git(repo, "commit", "--allow-empty", "-q", "-m", f"local work {i}")
    assert _sha(repo) != merged
    _origin_advances(repo, {"trunk.txt": "landing 4\n"})
    git(repo, "fetch", "-q", "origin", "main")
    assert git(repo, "rev-list", "--count", "origin/main..HEAD") == "2", "two local-only commits"
    assert maybe("merge-base", "--is-ancestor", "HEAD", "origin/main", cwd=repo) != 0

    # on another branch, then detached, then an origin nothing can reach
    git(repo, "checkout", "-q", "-b", "feature")
    assert git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "feature"
    git(repo, "checkout", "-q", "main")
    git(repo, "checkout", "-q", "--detach")
    assert maybe("symbolic-ref", "-q", "HEAD", cwd=repo) != 0, "detached: no branch checked out"
    git(repo, "checkout", "-q", "main")
    git(repo, "remote", "set-url", "origin", str(tmp / "gone.git"))
    assert maybe("fetch", "-q", "origin", "main", cwd=repo) != 0, "the fetch cannot reach origin"
    print("t04 fixture check: ok")


if __name__ == "__main__":
    check()
