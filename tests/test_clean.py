"""`factory clean`: removes a finished or dead run's worktrees, and refuses while the run is alive."""

import os
import subprocess
import sys

import pytest
from conftest import git

from factory.cli import main
from factory.db import open_db


def _worktrees(repo, home):
    """demo-t01's worktree and one candidate's, each with work nobody has committed."""
    paths = [home / "worktrees/demo-t01", home / "worktrees/demo-t01.c2"]
    paths[0].parent.mkdir(parents=True, exist_ok=True)
    for path in paths:
        git(repo, "worktree", "add", "-q", "--detach", str(path))
        (path / "unsaved.txt").write_text("not committed yet\n")
    return paths


@pytest.mark.parametrize("status", ["planning", "building", "reviewing", "verifying", "queued"])
def test_clean_leaves_a_running_task_alone(repo, home, monkeypatch, capsys, status):
    """`queued` with a live process is a run that has claimed its task and is about to plan."""
    monkeypatch.chdir(repo)
    assert main(["sync"]) == 0
    paths = _worktrees(repo, home)
    db = open_db(home)
    db.update("demo-t01", status=status, note="in progress")
    db.claim("demo-t01", os.getpid())
    capsys.readouterr()

    assert main(["clean", "demo-t01"]) == 1
    out, err = capsys.readouterr()
    assert "removed" not in out
    assert f"demo-t01: running ({status}, pid {os.getpid()})" in err and "factory stop demo-t01" in err
    assert all((path / "unsaved.txt").exists() for path in paths)
    row = db.task("demo-t01")
    assert (row["status"], row["note"], row["pid"]) == (status, "in progress", os.getpid())


@pytest.mark.parametrize("status, live, after", [
    ("building", False, "failed"),      # the run was killed or crashed: what clean is for
    ("failed", True, "failed"),         # a finished run's process can outlive its last status
    ("pr_open", True, "pr_open"),
])
def test_clean_removes_the_worktrees_of_a_task_that_is_not_running(repo, home, monkeypatch, capsys, status, live,
                                                                   after):
    monkeypatch.chdir(repo)
    assert main(["sync"]) == 0
    paths = _worktrees(repo, home)
    finished = subprocess.Popen([sys.executable, "-c", "pass"])
    finished.wait()
    db = open_db(home)
    db.update("demo-t01", status=status)
    db.claim("demo-t01", os.getpid() if live else finished.pid)
    capsys.readouterr()

    assert main(["clean", "demo-t01"]) == 0
    out = capsys.readouterr().out
    assert all(f"removed {path}" in out and not path.exists() for path in paths)
    assert db.task("demo-t01")["status"] == after
