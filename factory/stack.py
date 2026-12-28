"""Stacked PRs.

A task whose dependency has an open (unmerged) PR is built on top of that PR: its worktree starts
from the dependency's candidate, and its PR targets `factory/<dependency>`, so the PR shows only the
task's own changes. `restack` keeps such a PR correct as you merge its dependencies:

- every dependency merged: rebase the task's own commits onto the trunk and point the PR at it;
- its one dependency was itself restacked: rebase onto the dependency's new candidate;
- one of several dependencies merged: point the PR at a dependency that is still open, so merging
  it can never land in an already-merged branch.

Gates ran on the original candidate; the PR gets a comment saying so whenever its commits move, and CI
runs on the new head (ci.py). When the commits do not rebase cleanly the task becomes `conflict`, and its
next run has the builder resolve the conflicts (pipeline.replay_worktree), with review and gates run again
before the PR is updated. A PR whose CI failed (`ci_failed`) is restacked the same way: its new head goes
back to `pr_open` for CI to judge, since the failure may have come from the dependency. A PR whose
reviewer requested changes (`changes_requested`) is moved the same way and keeps its status — the
request still applies to the moved commits.

A stacked PR merged on GitHub before refresh retargeted it lands in its dependency's branch, not the
trunk. `landing` says whether that branch's own PR carries it on: merged later, it took the changes with
it; still open, it will; merged (or closed) first, nothing will, and the task is not merged.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from . import prbody
from .db import ACTIVE, DB
from .pipeline import PipelineError, branch_name, git, remove_worktree

PR_NUMBER = re.compile(r"/(\d+)/?$")


def _gh_api(root: Path, *args: str) -> bool:
    return subprocess.run(["gh", "api", *args], cwd=root, capture_output=True, text=True).returncode == 0


def edit_pr(root: Path, pr_url: str, **fields: str) -> bool:
    """Change a PR's base or body (`gh pr edit` breaks on some GitHub setups; the REST API does not)."""
    m = PR_NUMBER.search(pr_url or "")
    pairs = [arg for k, v in fields.items() for arg in ("-f", f"{k}={v}")]
    return bool(m) and _gh_api(root, "-X", "PATCH", f"repos/{{owner}}/{{repo}}/pulls/{m.group(1)}", *pairs)


def retarget(root: Path, pr_url: str, base: str) -> bool:
    """Point a PR at another base branch."""
    return edit_pr(root, pr_url, base=base)


def mark_candidate(root: Path, pr_url: str, task_id: str, sha: str) -> bool:
    """Name a restacked head in the PR body so another board can recognise the factory's push."""
    view = subprocess.run(["gh", "pr", "view", pr_url, "--json", "body"], cwd=root,
                          capture_output=True, text=True)
    if view.returncode != 0:
        return False
    try:
        body = json.loads(view.stdout).get("body")
    except (json.JSONDecodeError, AttributeError):
        return False
    return edit_pr(root, pr_url, body=prbody.with_candidate(body, sha, f"factory show {task_id}"))


def landing(prs: list[dict], pr: dict, _hops: int = 0) -> str:
    """Where a merged PR's changes are, from GitHub's PRs (headRefName, baseRefName, state, mergedAt):
    "trunk" when it merged into a branch that isn't a factory branch, or into one whose own PR merged after it
    and reached the trunk; "waiting" while such a branch's PR is still open; "lost" when that PR merged or
    closed first, so nothing carries the changes to the trunk."""
    base = pr["baseRefName"]
    if not base.startswith("factory/"):
        return "trunk"
    merged_at = pr.get("mergedAt") or ""
    found = set()
    for carrier in prs if _hops < 20 else ():
        if carrier["headRefName"] != base:
            continue
        if carrier["state"] == "OPEN":
            found.add("waiting")
        elif carrier["state"] == "MERGED" and merged_at and (carrier.get("mergedAt") or "") > merged_at:
            found.add(landing(prs, carrier, _hops + 1))
    return "trunk" if "trunk" in found else "waiting" if "waiting" in found else "lost"


def on_trunk(root: Path, old_base: str, candidate: str, ref: str) -> bool:
    """Whether a task's change (old_base..candidate) is already in `ref`, however it got there: it applies
    to `ref` in reverse. Checked in a scratch index; nothing in the checkout changes."""
    diff = subprocess.run(["git", "diff", "--binary", "--full-index", old_base, candidate], cwd=root,
                          capture_output=True)
    if diff.returncode != 0:
        return False
    with tempfile.TemporaryDirectory() as scratch:
        env = os.environ | {"GIT_INDEX_FILE": str(Path(scratch) / "index")}
        if subprocess.run(["git", "read-tree", ref], cwd=root, env=env, capture_output=True).returncode != 0:
            return False
        return not diff.stdout.strip() or subprocess.run(
            ["git", "apply", "--cached", "--check", "-R"], cwd=root, env=env, input=diff.stdout,
            capture_output=True).returncode == 0


def comment(root: Path, pr_url: str, body: str) -> bool:
    m = PR_NUMBER.search(pr_url or "")
    return bool(m) and _gh_api(root, f"repos/{{owner}}/{{repo}}/issues/{m.group(1)}/comments", "-f", f"body={body}")


class PushRejected(RuntimeError):
    """The leased restack push lost to a head somebody else pushed."""


@contextlib.contextmanager
def task_lock(home: Path, task_id: str):
    """Hold this board's lock on one task's restack worktree and branch. `factory start`, `factory land` and
    `factory status --refresh` each refresh the board, and two of them restacking one task at once cleared each
    other's worktree mid-rebase; the second now waits for the first, then works from what it left. Read the
    task's row after taking it. Not reentrant: taking it twice in one process waits forever."""
    path = home / "locks" / f"restack-{task_id}"      # not in restack/, which holds only worktrees
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)     # released when the file closes, also when the process dies
        yield


def rebase(root: Path, home: Path, task_id: str, candidate: str, old_base: str, onto: str,
           remote: str = "origin") -> str | None:
    """Replay the task's own commits (old_base..candidate) onto `onto` and force-push them to its branch.
    Returns the new candidate sha, or None when the commits do not apply cleanly (nothing is pushed).
    The caller holds the task's `task_lock`, from reading its row to recording the new candidate."""
    wt = home / "restack" / task_id
    if wt.exists():
        remove_worktree(wt, root)      # also a directory git no longer knows, left by an interrupted cleanup
    wt.parent.mkdir(parents=True, exist_ok=True)
    git(root, "worktree", "add", "-q", "--detach", str(wt), candidate)
    try:
        p = subprocess.run(["git", "rebase", "-q", "--onto", onto, old_base], cwd=wt, capture_output=True, text=True)
        if p.returncode != 0:
            git(wt, "rebase", "--abort", check=False)
            return None
        new = git(wt, "rev-parse", "HEAD")
        branch = branch_name(task_id)
        try:
            git(wt, "push", "-q", f"--force-with-lease=refs/heads/{branch}:{candidate}", remote,
                f"HEAD:refs/heads/{branch}")
        except PipelineError as e:
            message = str(e)
            if "[rejected]" in message and any(text in message for text in ("stale info", "non-fast-forward", "fetch first")):
                raise PushRejected from e
            raise
        return new
    finally:
        remove_worktree(wt, root)


def restack(db: DB, root: Path, home: Path, task_id: str, remote: str = "origin") -> str | None:
    """Bring one open stacked PR up to date with its dependencies. Returns what changed, or None.
    The task's row is read under its lock, so a restack that waited sees the one before it."""
    with task_lock(home, task_id):
        return _restack(db, root, home, task_id, remote)


def _restack(db: DB, root: Path, home: Path, task_id: str, remote: str) -> str | None:
    row = db.task(task_id)
    deps = [d for d in (row["stacked_on"] or "").split(",") if d] if row else []
    if not deps or row["status"] not in ("pr_open", "ci_failed", "changes_requested"):
        return None
    status = {d: (db.task(d)["status"] if db.task(d) else None) for d in deps}
    still_open = [d for d in deps if status[d] != "merged"]
    old = row["candidate_sha"]
    rerun = {"status": "pr_open", "note": None} if row["status"] == "ci_failed" else {}   # a new head: CI runs again

    if not still_open:
        trunk = row["trunk"] or "main"
        git(root, "fetch", "-q", remote, trunk)
        onto = git(root, "rev-parse", f"{remote}/{trunk}")
        try:
            new = rebase(root, home, task_id, old, row["base_sha"], onto, remote)
        except PushRejected:
            return f"{task_id}: its PR moved; the next refresh takes up its head"
        retarget(root, row["pr_url"], trunk)
        if new is None:
            db.update(task_id, status="conflict", base_ref=trunk, stacked_on=None,
                      note=f"its dependencies merged but its commits conflict with {trunk}: the PR now targets "
                           f"{trunk} and also shows their changes until `factory run {task_id}` resolves it")
            comment(root, row["pr_url"], f"{', '.join(deps)} merged. This PR now targets `{trunk}`, but its "
                                         f"commits conflict with it, so the diff also shows their changes until "
                                         f"the factory resolves the conflicts.")
            return f"{task_id}: retargeted to {trunk}; conflicts (`factory run {task_id}` resolves them)"
        db.update(task_id, base_ref=trunk, base_sha=onto, candidate_sha=new, stacked_on=None, **rerun)
        mark_candidate(root, row["pr_url"], task_id, new)
        comment(root, row["pr_url"], f"{', '.join(deps)} merged: rebased onto `{trunk}` ({onto[:12]}) and "
                                     f"retargeted. Candidate {old[:12]} → {new[:12]}; the gates ran on {old[:12]}.")
        return f"{task_id}: rebased onto {trunk}, PR retargeted"

    if len(deps) == 1:
        dep = db.task(deps[0])
        if dep["candidate_sha"] == row["base_sha"]:
            return None
        if dep["status"] in (*ACTIVE, "queued"):   # a run is moving its candidate, which isn't on its PR yet
            return None
        try:
            new = rebase(root, home, task_id, old, row["base_sha"], dep["candidate_sha"], remote)
        except PushRejected:
            return f"{task_id}: its PR moved; the next refresh takes up its head"
        if new is None:
            db.update(task_id, status="conflict",
                      note=f"{deps[0]} moved and this PR's commits conflict with it: `factory run {task_id}` resolves it")
            return f"{task_id}: conflicts with {deps[0]} (`factory run {task_id}` resolves them)"
        db.update(task_id, base_sha=dep["candidate_sha"], candidate_sha=new, **rerun)
        mark_candidate(root, row["pr_url"], task_id, new)
        comment(root, row["pr_url"], f"{deps[0]} moved: rebased onto it. Candidate {old[:12]} → {new[:12]}; "
                                     f"the gates ran on {old[:12]}.")
        return f"{task_id}: rebased onto {deps[0]}"

    if row["base_ref"] != branch_name(still_open[0]) and status.get(row["base_ref"].removeprefix("factory/")) == "merged":
        if retarget(root, row["pr_url"], branch_name(still_open[0])):
            db.update(task_id, base_ref=branch_name(still_open[0]))
            return f"{task_id}: PR now targets {branch_name(still_open[0])}"
    return None
