"""Stacked PRs: building on several open PRs, and keeping a PR's base right as they merge."""

import json
import subprocess
import threading

import pytest

from factory import stack
from factory.contracts import parse_text
from factory.db import open_db
from factory.pipeline import PipelineError, create_worktree, replay_worktree
from conftest import TASK, git, plan_text


def _commit(repo, branch, path, text):
    git(repo, "checkout", "-q", "-b", branch, "main")
    (repo / path).write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", branch)
    git(repo, "checkout", "-q", "main")
    return git(repo, "rev-parse", branch)


def test_stacking_on_two_open_prs_merges_them_into_the_base(repo, home):
    a = _commit(repo, "a", "a.txt", "a\n")
    b = _commit(repo, "b", "b.txt", "b\n")
    wt, base = create_worktree(repo, home, "demo-t03", a, (("demo-t02", b),))
    assert (wt / "a.txt").exists() and (wt / "b.txt").exists()
    assert git(wt, "rev-parse", "HEAD") == base and git(wt, "log", "-1", "--format=%s") == "factory: stack demo-t03 on demo-t02"


def test_conflicting_open_prs_cannot_be_stacked(repo, home):
    a = _commit(repo, "a", "same.txt", "a\n")
    b = _commit(repo, "b", "same.txt", "b\n")
    with pytest.raises(PipelineError, match="cannot stack demo-t03: its open dependencies conflict"):
        create_worktree(repo, home, "demo-t03", a, (("demo-t02", b),))
    assert not (home / "worktrees/demo-t03").exists()


def test_one_of_two_dependencies_merged_moves_the_pr_to_the_open_one(tmp_path, repo, fake_gh):
    db = open_db(tmp_path)
    three = TASK + TASK.replace("demo-t01", "demo-t03").replace("demo-t02", "demo-t04")
    for t in parse_text(plan_text(three.replace("depends_on: [demo-t03]", "depends_on: [demo-t01, demo-t03]")),
                        "docs/plans/demo/demo.md"):
        db.upsert_task(t)
    db.update("demo-t01", status="merged")
    db.update("demo-t03", status="pr_open", candidate_sha="c3", pr_url="https://github.test/pr/3")
    db.update("demo-t04", status="pr_open", candidate_sha="c4", pr_url="https://github.test/pr/4",
              base_ref="factory/demo-t01", stacked_on="demo-t01,demo-t03", trunk="main", base_sha="m")
    fake_gh.write_text(json.dumps({"calls": [], "prs": {"factory/demo-t04": {
        "url": "https://github.test/pr/4", "state": "OPEN", "base": "factory/demo-t01"}}}))
    assert stack.restack(db, repo, tmp_path, "demo-t04") == "demo-t04: PR now targets factory/demo-t03"
    assert db.task("demo-t04")["base_ref"] == "factory/demo-t03"
    assert json.loads(fake_gh.read_text())["prs"]["factory/demo-t04"]["base"] == "factory/demo-t03"
    assert stack.restack(db, repo, tmp_path, "demo-t04") is None


def _stacked_on_merged_dependency(tmp_path, repo, fake_gh, main_text):
    """demo-t01's PR edits shared.txt; demo-t02 is stacked on it and edits it again; then demo-t01 is
    squash-merged together with `main_text`, a further change to the same line."""
    git(repo, "checkout", "-q", "-b", "dep", "main")
    (repo / "shared.txt").write_text("dep\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "dep")
    dep = git(repo, "rev-parse", "HEAD")
    (repo / "shared.txt").write_text("dep + task\n")
    (repo / "task-only.txt").write_text("new\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "task")
    task = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "main")
    (repo / "shared.txt").write_text(main_text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "demo-t01 (#1) and more")
    git(repo, "push", "-q", "origin", "main")
    db = open_db(tmp_path)
    for t in parse_text(plan_text(TASK), "docs/plans/demo/demo.md"):
        db.upsert_task(t)
    db.update("demo-t01", status="merged", candidate_sha=dep)
    db.update("demo-t02", status="pr_open", candidate_sha=task, base_sha=dep, pr_url="https://github.test/pr/2",
              base_ref="factory/demo-t01", stacked_on="demo-t01", trunk="main")
    fake_gh.write_text(json.dumps({"calls": [], "prs": {"factory/demo-t02": {
        "url": "https://github.test/pr/2", "state": "OPEN", "base": "factory/demo-t01"}}}))
    return db, dep, task


def test_restack_conflict_marks_the_task_for_resolution(tmp_path, repo, fake_gh):
    db, dep, task = _stacked_on_merged_dependency(tmp_path, repo, fake_gh, "dep, then main\n")
    msg = stack.restack(db, repo, tmp_path, "demo-t02")
    assert msg == "demo-t02: retargeted to main; conflicts (`factory run demo-t02` resolves them)"
    row = db.task("demo-t02")
    assert row["status"] == "conflict" and row["base_ref"] == "main" and row["stacked_on"] is None
    assert row["candidate_sha"] == task and row["base_sha"] == dep          # what resolution replays
    state = json.loads(fake_gh.read_text())
    assert state["prs"]["factory/demo-t02"]["base"] == "main"
    assert any(c[0] == "api" and c[1].endswith("/issues/2/comments") for c in state["calls"])
    assert stack.restack(db, repo, tmp_path, "demo-t02") is None              # only pr_open rows restack


def test_restack_clears_a_leftover_directory_git_no_longer_knows(tmp_path, repo, fake_gh):
    db, dep, task = _stacked_on_merged_dependency(tmp_path, repo, fake_gh, "dep\n")    # plain squash merge
    git(repo, "push", "-q", "origin", f"{task}:refs/heads/factory/demo-t02")
    stale = tmp_path / "restack" / "demo-t02"                 # an interrupted cleanup's files, without its .git
    (stale / "factory").mkdir(parents=True)
    (stale / "NEXT.md").write_text("left over\n")
    assert stack.restack(db, repo, tmp_path, "demo-t02") == "demo-t02: rebased onto main, PR retargeted"
    assert not stale.exists() and str(stale) not in git(repo, "worktree", "list")


def test_two_refreshes_restacking_one_task_take_turns(tmp_path, repo, fake_gh, monkeypatch):
    # `factory start` and `factory land --watch` both refresh the board. A second restack of demo-t02 used to
    # clear the first one's worktree between its rebase and its push (`src refspec HEAD does not match any`);
    # now it waits for the first, then finds the PR already moved.
    db, dep, task = _stacked_on_merged_dependency(tmp_path, repo, fake_gh, "dep\n")
    git(repo, "push", "-q", "origin", f"{task}:refs/heads/factory/demo-t02")
    run_git = stack.git
    other, second = [], []

    def other_refresh():
        second.append(stack.restack(open_db(tmp_path), repo, tmp_path, "demo-t02"))

    def push_while_another_refresh_restacks(cwd, *args, **kwargs):
        if args[:1] == ("push",) and not other:
            other.append(threading.Thread(target=other_refresh))
            other[0].start()
            other[0].join(0.5)          # long enough to clear this worktree, were it free to
        return run_git(cwd, *args, **kwargs)

    monkeypatch.setattr(stack, "git", push_while_another_refresh_restacks)
    assert stack.restack(db, repo, tmp_path, "demo-t02") == "demo-t02: rebased onto main, PR retargeted"
    other[0].join()
    assert second == [None]
    pushed = git(repo, "ls-remote", "origin", "refs/heads/factory/demo-t02").split()[0]
    assert db.task("demo-t02")["candidate_sha"] == pushed != task
    calls = json.loads(fake_gh.read_text())["calls"]
    assert len([c for c in calls if c[0] == "api" and c[1].endswith("/issues/2/comments")]) == 1


def test_restack_records_its_push_when_marking_the_candidate_fails(tmp_path, repo, fake_gh, monkeypatch):
    db, dep, task = _stacked_on_merged_dependency(tmp_path, repo, fake_gh, "dep\n")
    git(repo, "push", "-q", "origin", f"{task}:refs/heads/factory/demo-t02")
    run = stack.subprocess.run

    def fail_body_view(command, *args, **kwargs):
        if command[:3] == ["gh", "pr", "view"]:
            return subprocess.CompletedProcess(command, 1, stdout="", stderr="gh is unavailable")
        return run(command, *args, **kwargs)

    monkeypatch.setattr(stack.subprocess, "run", fail_body_view)
    assert stack.restack(db, repo, tmp_path, "demo-t02") == "demo-t02: rebased onto main, PR retargeted"

    row = db.task("demo-t02")
    pushed = git(repo, "ls-remote", "origin", "refs/heads/factory/demo-t02").split()[0]
    assert pushed != task and row["candidate_sha"] == pushed
    assert row["base_ref"] == "main" and row["base_sha"] == git(repo, "rev-parse", "origin/main")
    assert row["stacked_on"] is None
    assert stack.restack(db, repo, tmp_path, "demo-t02") is None


def test_mark_candidate_ignores_malformed_gh_output(tmp_path, monkeypatch):
    monkeypatch.setattr(stack.subprocess, "run",
                        lambda command, **kwargs: subprocess.CompletedProcess(command, 0, stdout="not json"))
    assert stack.mark_candidate(tmp_path, "https://github.test/pr/2", "demo-t02", "0" * 40) is False


def test_replay_refuses_a_head_not_built_on_its_recorded_base(tmp_path, repo, fake_gh):
    # The board says the PR was built on `upstream`, but its head was built before it. Replaying
    # upstream..head would undo upstream's change and pass that off as part of the task.
    head = _commit(repo, "pr", "task.txt", "task\n")
    (repo / "upstream.txt").write_text("merged elsewhere\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "upstream (#9)")
    upstream = git(repo, "rev-parse", "HEAD")
    with pytest.raises(PipelineError, match=f"its PR head {head[:12]} was not built on its recorded base "
                                            f"{upstream[:12]}"):
        replay_worktree(repo, tmp_path, "demo-t02", upstream, head, upstream, "main")
    assert not (tmp_path / "worktrees/demo-t02").exists()


def test_restack_waits_while_its_dependency_is_running(tmp_path, repo, fake_gh):
    # A run on demo-t01 moves its board candidate before the PR has it; demo-t02 waits for the push.
    dep = _commit(repo, "dep", "dep.txt", "dep\n")
    git(repo, "checkout", "-q", "-b", "task", dep)
    (repo / "task.txt").write_text("task\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "task")
    task = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "-b", "dep2", dep)
    (repo / "dep.txt").write_text("dep, reworked\n")
    git(repo, "commit", "-q", "-am", "rework")
    moved = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "main")
    git(repo, "push", "-q", "origin", f"{task}:refs/heads/factory/demo-t02")
    db = open_db(tmp_path)
    for t in parse_text(plan_text(TASK), "docs/plans/demo/demo.md"):
        db.upsert_task(t)
    db.update("demo-t01", status="verifying", candidate_sha=moved, pr_url="https://github.test/pr/1")
    db.update("demo-t02", status="pr_open", candidate_sha=task, base_sha=dep, pr_url="https://github.test/pr/2",
              base_ref="factory/demo-t01", stacked_on="demo-t01", trunk="main")
    fake_gh.write_text(json.dumps({"calls": [], "prs": {"factory/demo-t02": {
        "url": "https://github.test/pr/2", "state": "OPEN", "base": "factory/demo-t01"}}}))

    assert stack.restack(db, repo, tmp_path, "demo-t02") is None
    assert db.task("demo-t02")["candidate_sha"] == task and db.task("demo-t02")["base_sha"] == dep
    assert git(repo, "ls-remote", "origin", "refs/heads/factory/demo-t02").split()[0] == task

    db.update("demo-t01", status="pr_open")                     # the run pushed its candidate
    assert stack.restack(db, repo, tmp_path, "demo-t02") == "demo-t02: rebased onto demo-t01"
    assert db.task("demo-t02")["base_sha"] == moved


def test_replay_leaves_diff3_markers_and_a_brief(tmp_path, repo, fake_gh):
    db, dep, task = _stacked_on_merged_dependency(tmp_path, repo, fake_gh, "dep, then main\n")
    main = git(repo, "rev-parse", "main")
    wt, r = replay_worktree(repo, tmp_path, "demo-t02", dep, task, main, "main")
    assert r.conflicts == ("shared.txt",) and r.onto == "main" and r.old_candidate == task
    text = (wt / "shared.txt").read_text()
    assert text.startswith("<<<<<<< HEAD\ndep, then main\n||||||| ") and "=======\ndep + task\n>>>>>>> " in text
    assert (wt / "task-only.txt").read_text() == "new\n"                      # what merged cleanly is in place
    assert git(wt, "rev-parse", "HEAD") == main and git(wt, "diff", "--cached", "--name-only") == ""
    assert "- shared.txt" in r.brief and "+dep + task" in r.brief and "+dep, then main" in r.brief


def test_replay_without_conflicts_and_with_nothing_left(tmp_path, repo, fake_gh):
    db, dep, task = _stacked_on_merged_dependency(tmp_path, repo, fake_gh, "dep\n")    # plain squash merge
    main = git(repo, "rev-parse", "main")
    wt, r = replay_worktree(repo, tmp_path, "demo-t02", dep, task, main, "main")
    assert r.conflicts == () and r.brief == "" and (wt / "shared.txt").read_text() == "dep + task\n"
    git(repo, "worktree", "remove", "--force", str(wt))
    with pytest.raises(PipelineError, match="demo-t02's change is already on main"):
        replay_worktree(repo, tmp_path, "demo-t02", dep, dep, main, "main")
    assert not (tmp_path / "worktrees/demo-t02").exists()


def _merged_pr(task, base, state="MERGED", at=None):
    return {"headRefName": f"factory/{task}", "url": f"https://github.test/pr/{task}", "baseRefName": base,
            "state": state, "mergedAt": at}


def test_landing_follows_a_merged_pr_through_the_branches_that_carried_it():
    t01 = _merged_pr("demo-t01", "main", at="2026-11-14T22:39:05Z")
    late = _merged_pr("demo-t02", "factory/demo-t01", at="2026-11-14T22:59:25Z")
    assert stack.landing([t01, late], late) == "lost"           # demo-t01 had merged: nothing carries it on
    early = _merged_pr("demo-t02", "factory/demo-t01", at="2026-11-14T22:00:00Z")
    assert stack.landing([t01, early], early) == "trunk"        # demo-t01's merge took it along
    t03 = _merged_pr("demo-t03", "factory/demo-t02", at="2026-11-14T21:00:00Z")
    assert stack.landing([t01, early, t03], t03) == "trunk"     # a stack merged top-down
    assert stack.landing([_merged_pr("demo-t01", "main", state="OPEN"), early], early) == "waiting"
    assert stack.landing([_merged_pr("demo-t01", "main", state="CLOSED"), early], early) == "lost"
    assert stack.landing([t01, _merged_pr("demo-t02", "factory/demo-t01")], late) == "lost"   # no time, no carrier
    assert stack.landing([], t01) == "trunk" and stack.landing([], _merged_pr("x", "develop")) == "trunk"


def test_on_trunk_finds_a_change_however_it_got_there(repo):
    (repo / "AGENTS.md").write_text("# Demo repo\nmore\n")
    (repo / "new.bin").write_bytes(b"\x00\x01binary\n")
    git(repo, "checkout", "-q", "-b", "task")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "task")
    git(repo, "checkout", "-q", "main")
    base, task = git(repo, "rev-parse", "main"), git(repo, "rev-parse", "task")
    assert not stack.on_trunk(repo, base, task, "main")
    (repo / "other.txt").write_text("other\n")                 # the trunk moves on
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "other")
    assert not stack.on_trunk(repo, base, task, "main")
    git(repo, "cherry-pick", task)                              # landed by hand, as another commit
    assert git(repo, "rev-parse", "main") != task and stack.on_trunk(repo, base, task, "main")
    assert stack.on_trunk(repo, task, task, "main")             # an empty change is trivially there
    assert not stack.on_trunk(repo, base, "no-such-commit", "main")
    assert git(repo, "status", "--porcelain") == ""             # the checkout and its index are untouched
