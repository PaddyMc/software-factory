"""Factory land's shared records on GitHub and their cache on the local board.

Task and instance records live in commits with no parent, each holding only ``record.json``. Task
writes use a lease and reapply their update after a race; instance writes replace only their own
ref. None of the git plumbing here touches a branch, the index or the working tree.
"""

from __future__ import annotations

import dataclasses
import json
import os
import re
import sqlite3
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable
from urllib.parse import quote

from . import github, handoff
from .db import ACTIVE, DB

LAND_REFS = "refs/factory/land"
TASK_PREFIX = f"{LAND_REFS}/tasks/"
BOARD_PREFIX = f"{LAND_REFS}/boards/"
COMMENT_PREFIX = "<!-- factory-land "
LABEL = "factory: needs human in loop"
OLD_LABEL = "factory: needs you"         # its name until 2027-01-01
PR_NUMBER = re.compile(r"/(\d+)(?:[/?#]|$)")
CURRENT_STATUSES = frozenset({"pr_open", "conflict", "ci_failed", "changes_requested", "failed", *ACTIVE})


class LandStateError(Exception):
    """A land record or its GitHub presentation could not be read or written."""


@dataclass(frozen=True)
class Snapshot:
    """Every valid land record fetched from one repository."""

    tasks: dict[str, handoff.Handoff] = field(default_factory=dict)
    instances: dict[str, handoff.Instance] = field(default_factory=dict)


def _error(result: subprocess.CompletedProcess) -> str:
    return (result.stderr or result.stdout or f"exit {result.returncode}").strip()


def _git(root: Path, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
    """One git call with the same GitHub identity options as claims."""
    return subprocess.run(["git", *github.git_options(os.environ), *args], cwd=root, input=stdin,
                          capture_output=True, text=True)


def _checked_git(root: Path, *args: str, stdin: str | None = None) -> str:
    result = _git(root, *args, stdin=stdin)
    if result.returncode:
        raise LandStateError(f"git {args[0]} failed: {_error(result)}")
    return result.stdout.strip()


def _ref_sha(root: Path, ref: str) -> str | None:
    value = _checked_git(root, "for-each-ref", "--format=%(objectname)", ref)
    return value or None


def _decode(ref: str, text: str, expected: type) -> handoff.Handoff | handoff.Instance | None:
    try:
        record = handoff.from_json(text)
        if not isinstance(record, expected):
            raise TypeError(f"expected {expected.__name__}, got {type(record).__name__}")
        return record
    except (ValueError, TypeError, KeyError, AttributeError) as e:
        print(f"warning: skipping land record {ref}: {e}", file=sys.stderr)
        return None


def fetch(root: Path, remote: str = "origin") -> Snapshot:
    """Fetch the whole land namespace once and decode every ref's record.json."""
    _checked_git(root, "fetch", "-q", "--prune", remote,
                 f"+{LAND_REFS}/*:{LAND_REFS}/*")
    listing = _checked_git(root, "for-each-ref", "--format=%(refname) %(objectname)", LAND_REFS)
    tasks: dict[str, handoff.Handoff] = {}
    instances: dict[str, handoff.Instance] = {}
    for line in listing.splitlines():
        ref, sha = line.split(" ", 1)
        if ref.startswith(TASK_PREFIX):
            name, expected, records = ref[len(TASK_PREFIX):], handoff.Handoff, tasks
        elif ref.startswith(BOARD_PREFIX):
            name, expected, records = ref[len(BOARD_PREFIX):], handoff.Instance, instances
        else:
            continue
        shown = _git(root, "show", f"{sha}:record.json")
        if shown.returncode:
            print(f"warning: skipping land record {ref}: {_error(shown)}", file=sys.stderr)
            continue
        record = _decode(ref, shown.stdout, expected)
        if record is not None:
            records[name] = record
    return Snapshot(tasks=tasks, instances=instances)


def _record_commit(root: Path, record: handoff.Handoff | handoff.Instance, subject: str) -> str:
    """Make a no-parent commit containing record.json, without making a ref or using an index."""
    text = handoff.to_json(record)
    blob = _checked_git(root, "hash-object", "-w", "--stdin", stdin=text)
    tree = _checked_git(root, "mktree", stdin=f"100644 blob {blob}\trecord.json\n")
    return _checked_git(root, "commit-tree", tree, "-m", subject)


def _same_record(old: handoff.Handoff, new: handoff.Handoff) -> bool:
    return dataclasses.replace(new, checked_at=old.checked_at) == old


def write_task(root: Path, task_id: str, update: Callable[[handoff.Handoff | None], handoff.Handoff],
               remote: str = "origin") -> handoff.Handoff:
    """Reapply one task update until its leased push wins, at most three times."""
    ref = f"{TASK_PREFIX}{task_id}"
    last_error = ""
    for attempt in range(3):
        snapshot = fetch(root, remote)
        old = snapshot.tasks.get(task_id)
        old_sha = _ref_sha(root, ref)
        updated = update(old)
        if not isinstance(updated, handoff.Handoff):
            raise LandStateError(f"the update for {task_id} returned {type(updated).__name__}, not a Handoff")
        new = handoff.carry(old, updated)
        if old is not None and _same_record(old, new):
            return old

        commit = _record_commit(root, new, f"factory: land {task_id}")
        pushed = _git(root, "push", "-q", f"--force-with-lease={ref}:{old_sha or ''}", remote,
                      f"{commit}:{ref}")
        if pushed.returncode == 0:
            return new
        last_error = _error(pushed)
        if attempt == 2:
            break
    raise LandStateError(f"can't write {task_id}'s land record after 3 leased pushes: {last_error}")


def delete_task(root: Path, task_id: str, remote: str = "origin") -> None:
    """Delete a task ref if it still has the value this call read; absence is a no-op."""
    ref = f"{TASK_PREFIX}{task_id}"
    fetch(root, remote)
    sha = _ref_sha(root, ref)
    if sha is None:
        return
    deleted = _git(root, "push", "-q", f"--force-with-lease={ref}:{sha}", remote, f":{ref}")
    if deleted.returncode:
        raise LandStateError(f"can't delete {task_id}'s land record: {_error(deleted)}")


def write_board(root: Path, instance: handoff.Instance, remote: str = "origin") -> handoff.Instance:
    """Replace only this land instance's own board record."""
    ref = f"{BOARD_PREFIX}{instance.board}"
    commit = _record_commit(root, instance, f"factory: land board {instance.board}")
    pushed = _git(root, "push", "-q", "--force", remote, f"{commit}:{ref}")
    if pushed.returncode:
        raise LandStateError(f"can't write board {instance.board}'s land record: {_error(pushed)}")
    return instance


def _json_pages(text: str) -> list:
    """Flatten gh --paginate's consecutive JSON arrays."""
    decoder = json.JSONDecoder()
    rest = text.lstrip("\ufeff")
    values = []
    while rest.lstrip():
        rest = rest.lstrip()
        value, end = decoder.raw_decode(rest)
        values.extend(value if isinstance(value, list) else [value])
        rest = rest[end:]
    return values


def _comments(root: Path, number: str) -> list[dict]:
    path = f"repos/{{owner}}/{{repo}}/issues/{number}/comments?per_page=100"
    result = subprocess.run(["gh", "api", "--paginate", path], cwd=root, capture_output=True, text=True)
    if result.returncode:
        raise LandStateError(f"can't read PR #{number}'s comments: {_error(result)}")
    try:
        comments = _json_pages(result.stdout)
    except (json.JSONDecodeError, TypeError) as e:
        raise LandStateError(f"can't parse PR #{number}'s comments: {e}") from e
    if not all(isinstance(comment, dict) for comment in comments):
        raise LandStateError(f"can't parse PR #{number}'s comments: expected objects")
    return comments


def _said(body: str | None) -> str:
    """What a land comment tells a reader: all but the hidden record, whose check time always moves."""
    return (body or "").replace("\r\n", "\n").partition("\n")[2].strip()


def _write_comment(root: Path, number: str, comment: dict | None, body: str) -> None:
    if comment is None:
        args = [f"repos/{{owner}}/{{repo}}/issues/{number}/comments"]
    else:
        comment_id = comment.get("id")
        if comment_id is None:
            raise LandStateError(f"PR #{number}'s land comment has no id")
        args = ["-X", "PATCH", f"repos/{{owner}}/{{repo}}/issues/comments/{comment_id}"]
    result = subprocess.run(["gh", "api", *args, "-f", f"body={body}"], cwd=root,
                            capture_output=True, text=True)
    if result.returncode:
        raise LandStateError(f"can't write PR #{number}'s land comment: {_error(result)}")


def _label_api(root: Path, *args: str, payload: dict | None = None) -> subprocess.CompletedProcess:
    """One label call through `gh api`, which every gh has: `gh label` came in 2.7, and `gh pr edit`
    fails in older ones. The JSON goes on stdin because gh 2.4 doesn't build lists from -f."""
    body = ["--input", "-"] if payload is not None else []
    return subprocess.run(["gh", "api", *args, *body], cwd=root, capture_output=True, text=True,
                          input=json.dumps(payload) if payload is not None else None)


def _sync_label(root: Path, number: str, needed: bool) -> None:
    labels = f"repos/{{owner}}/{{repo}}/issues/{number}/labels"
    # A renamed label stays on its PRs. 404: no old label, the usual answer. 422: the repository has both.
    renamed = _label_api(root, "-X", "PATCH", f"repos/{{owner}}/{{repo}}/labels/{quote(OLD_LABEL, safe='')}",
                         payload={"new_name": LABEL})
    if renamed.returncode and not re.search(r"HTTP (404|422)", renamed.stderr):
        raise LandStateError(f"can't rename the {OLD_LABEL!r} label: {_error(renamed)}")
    if needed:
        created = _label_api(root, "-X", "POST", "repos/{owner}/{repo}/labels",
                             payload={"name": LABEL, "color": "ededed"})
        if created.returncode and "already_exists" not in f"{created.stdout}\n{created.stderr}":
            raise LandStateError(f"can't create the {LABEL!r} label: {_error(created)}")
        edited = _label_api(root, "-X", "POST", labels, payload={"labels": [LABEL]})
    else:
        edited = _label_api(root, "-X", "DELETE", f"{labels}/{quote(LABEL, safe='')}")
        if "Label does not exist" in f"{edited.stdout}\n{edited.stderr}":
            return                                  # the PR doesn't carry it
    if edited.returncode:
        raise LandStateError(f"can't update the {LABEL!r} label on PR #{number}: {_error(edited)}")


def sync_comment(root: Path, pr_url: str, record: handoff.Handoff) -> None:
    """Keep the PR's one land comment and its needs-you label in step with record."""
    match = PR_NUMBER.search(pr_url or "")
    if not match:
        raise LandStateError(f"can't find the PR number in {pr_url!r}")
    number = match.group(1)
    existing = next((comment for comment in _comments(root, number)
                     if str(comment.get("body") or "").startswith(COMMENT_PREFIX)), None)
    body = handoff.comment_body(record, pr_url)
    if existing is not None and _said(existing.get("body")) != _said(body):
        _write_comment(root, number, existing, body)
    elif existing is None and record.state == "you":
        _write_comment(root, number, None, body)
    _sync_label(root, number, record.state == "you")


def cache(db: DB, snapshot: Snapshot, fetched_at: str) -> None:
    """Atomically replace both record caches and remember when they were fetched."""
    try:
        db.conn.execute("DELETE FROM land_tasks")
        db.conn.execute("DELETE FROM land_instances")
        db.conn.executemany(
            "INSERT INTO land_tasks (task_id, record, state, code, checked_at) VALUES (?, ?, ?, ?, ?)",
            [(task_id, handoff.to_json(record), record.state, record.code, record.checked_at)
             for task_id, record in snapshot.tasks.items()])
        db.conn.executemany(
            "INSERT INTO land_instances (board, record, checked_at) VALUES (?, ?, ?)",
            [(board, handoff.to_json(record), record.checked_at)
             for board, record in snapshot.instances.items()])
        db.conn.execute("INSERT INTO land_cache (id, fetched_at) VALUES (1, ?) "
                        "ON CONFLICT(id) DO UPDATE SET fetched_at=excluded.fetched_at", (fetched_at,))
        db.conn.commit()
    except Exception:
        db.conn.rollback()
        raise


def cached(db: DB) -> tuple[Snapshot, str | None]:
    """Read the cache without writing, including through a read-only board connection."""
    try:
        task_rows = db.conn.execute("SELECT task_id, record FROM land_tasks ORDER BY task_id").fetchall()
        instance_rows = db.conn.execute("SELECT board, record FROM land_instances ORDER BY board").fetchall()
        fetched = db.conn.execute("SELECT fetched_at FROM land_cache WHERE id=1").fetchone()
    except sqlite3.OperationalError as e:
        if "no such table" in str(e):
            return Snapshot(), None
        raise
    tasks = {row["task_id"]: handoff.from_json(row["record"]) for row in task_rows}
    instances = {row["board"]: handoff.from_json(row["record"]) for row in instance_rows}
    return Snapshot(tasks=tasks, instances=instances), fetched["fetched_at"] if fetched else None


def current(db: DB, snapshot: Snapshot) -> dict[str, handoff.Handoff]:
    """Filter out records for tasks, heads or board statuses that no longer apply."""
    records = {}
    for task_id, record in snapshot.tasks.items():
        row = db.task(task_id)
        if (row is not None and row["candidate_sha"] == record.head and
                row["status"] in CURRENT_STATUSES):
            records[task_id] = record
    return records
