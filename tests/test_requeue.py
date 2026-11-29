"""`factory requeue`: failed or held tasks go back to queued; live, open (conflicting, CI failing) and merged
ones stay put."""

import os
import subprocess
import sys

from factory.cli import main
from factory.db import open_db


def test_requeue_moves_only_failed_and_abandoned_tasks(repo, home, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    assert main(["sync"]) == 0
    db = open_db(home)
    db.update("demo-t01", status="failed", note="gates failed", pid=os.getpid())
    db.update("demo-t02", status="abandoned", note="hold")
    assert main(["requeue", "demo-t01", "demo-t02"]) == 0
    assert [db.task(t)["status"] for t in ("demo-t01", "demo-t02")] == ["queued", "queued"]
    assert db.task("demo-t01")["note"] is None and db.task("demo-t01")["pid"] is None

    db.update("demo-t01", status="pr_open", pr_url="https://github.test/pr/1")
    db.update("demo-t02", status="building", pid=os.getpid())
    capsys.readouterr()
    assert main(["requeue", "demo-t01", "demo-t02", "nope-t01"]) == 1
    out = capsys.readouterr().out
    assert "demo-t01: pr_open; nothing to requeue" in out and "demo-t02: running (building" in out
    assert "nope-t01: not on the board" in out
    assert [db.task(t)["status"] for t in ("demo-t01", "demo-t02")] == ["pr_open", "building"]

    db.update("demo-t01", status="ci_failed", note="CI fails on its head: rust fmt")   # its open PR is kept
    assert main(["requeue", "demo-t01"]) == 1
    assert "demo-t01: ci_failed; nothing to requeue" in capsys.readouterr().out
    assert db.task("demo-t01")["status"] == "ci_failed"


def test_requeue_clears_a_stale_pid_on_an_already_queued_task(repo, home, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    assert main(["sync"]) == 0
    db = open_db(home)
    finished = subprocess.Popen([sys.executable, "-c", "pass"])
    finished.wait()
    db.claim("demo-t01", finished.pid)
    db.claim("demo-t02", os.getpid())
    assert main(["requeue", "demo-t01", "demo-t02"]) == 0
    assert db.task("demo-t01")["pid"] is None and db.task("demo-t02")["pid"] == os.getpid()
    assert main(["status"]) == 0
    assert "DEAD" not in capsys.readouterr().out


def test_requeue_leaves_a_pr_with_requested_changes_alone(repo, home, monkeypatch, capsys):
    monkeypatch.chdir(repo)
    assert main(["sync"]) == 0
    db = open_db(home)
    db.update("demo-t01", status="changes_requested", pr_url="https://github.test/pr/1",
              note="a review requests changes (@alice): `factory run demo-t01` addresses them")
    assert main(["requeue", "demo-t01"]) == 1
    assert "demo-t01: changes_requested; nothing to requeue" in capsys.readouterr().out
    assert db.task("demo-t01")["status"] == "changes_requested"
