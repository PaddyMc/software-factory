"""A run's cross-board claim on its task PR.

The lock is the task branch itself: the run pushes an empty claim commit with a force-with-lease, so two boards
racing for the same task cannot both win. The draft PR's body carries the holder's board, host, kind, start and
heartbeat. A candidate replaces the claim commit, leased on it, so the claim is never one of the PR's commits.

A fresh build has no PR yet: its claim push also gives `gh pr create --draft` a head ahead of the base. A rework's
claim commit replaces the open PR's head while its agents build from the head as it was; the candidate, or the old
head when the run ends without one, replaces the claim in turn. Claims never happen for --no-pr or bench runs.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import github, prbody
from .contracts import Task
from .db import ACTIVE, open_db, pid_alive

PREFIX = "<!-- factory-claim "
CLAIM_RE = re.compile(r"^<!-- factory-claim (\{.*\}) -->")
FAILED_RE = re.compile(r"^<!-- factory-claim-failed (\{.*\}) -->")
RECENT = 1800                 # a claim commit with no PR is a leftover after this many seconds
HEARTBEAT = 300               # the claiming run rewrites its heartbeat this often
TTL = 1800                    # a heartbeat older than this lets another run take the claim over


class ClaimError(Exception):
    pass


class ClaimLost(Exception):
    pass


@dataclass
class Claim:
    sha: str                    # the empty claim commit; the candidate push's lease
    url: str                    # the draft PR the claim block lives on
    branch: str                 # factory/TASK
    body: str | None = None     # a rework's PR body without the block; None for a fresh build
    board: str = ""
    host: str = ""
    kind: str = "build"
    since: str = ""
    old_head: str | None = None  # the head a failed rework puts back
    _timer: object = field(default=None, repr=False, compare=False)


def board_id(home: str | Path) -> str:
    """Return this board's stable id, creating it on the board's first claim."""
    home = Path(home)
    path = home / "board-id"
    try:
        return path.read_text().strip()
    except FileNotFoundError:
        pass
    home.mkdir(parents=True, exist_ok=True)
    value = secrets.token_hex(6)
    try:
        with path.open("x") as f:
            f.write(value + "\n")
        return value
    except FileExistsError:             # another process on this board made it first
        return path.read_text().strip()


def parse(body: str | None) -> dict | None:
    """The claim block at the top of a PR body, or None (a factory-claim-failed marker is not a claim)."""
    m = CLAIM_RE.match((body or "").splitlines()[0] if body else "")
    if not m:
        return None
    try:
        block = json.loads(m.group(1))
    except json.JSONDecodeError:
        return None
    return block if isinstance(block, dict) else None


def failed_at(body: str | None) -> str | None:
    """The timestamp in a failed-claim block at the very start of a closed PR's body."""
    m = FAILED_RE.match((body or "").splitlines()[0] if body else "")
    if not m:
        return None
    try:
        block = json.loads(m.group(1))
    except json.JSONDecodeError:
        return None
    at = block.get("at") if isinstance(block, dict) else None
    return str(at) if at else None


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _unclaimed_body(body: str | None) -> str:
    """A PR body without its claim block and the blank line that followed it."""
    if not parse(body):
        return body or ""
    lines = (body or "").splitlines()
    rest = lines[2:] if len(lines) > 1 else []
    while rest and not rest[0].strip():
        rest.pop(0)
    return "\n".join(rest)


def _remote_head(root: Path, remote: str, branch: str) -> str:
    p = subprocess.run(["git", *github.git_options(os.environ), "ls-remote", remote, f"refs/heads/{branch}"],
                       cwd=root, capture_output=True, text=True)
    if p.returncode != 0:
        raise ClaimError(f"can't read origin's {branch}: {p.stderr.strip()}")
    return p.stdout.split()[0] if p.stdout.split() else ""


def _recent_claim(root: Path, remote: str, branch: str, head: str, task_id: str) -> bool:
    present = subprocess.run(["git", "cat-file", "-e", f"{head}^{{commit}}"], cwd=root,
                             capture_output=True).returncode == 0
    if not present:
        result = subprocess.run(["git", *github.git_options(os.environ), "fetch", "-q", remote,
                                 f"refs/heads/{branch}"], cwd=root, capture_output=True, text=True)
        if result.returncode:
            raise ClaimError(f"can't inspect {branch}: {_error(result)}")
    message = subprocess.check_output(["git", "show", "-s", "--format=%B", head], cwd=root,
                                      text=True).splitlines()
    if not message or message[0] != f"factory: claim {task_id} [skip ci]" or \
            not any(line.startswith("Factory-Board: ") for line in message) or \
            not any(line.startswith("Factory-Host: ") for line in message):
        return False
    committed = int(subprocess.check_output(["git", "show", "-s", "--format=%ct", head], cwd=root,
                                            text=True).strip())
    return time.time() - committed < RECENT


def _claim_board(root: Path, remote: str, branch: str, head: str) -> str | None:
    """The board named by a claim commit, or None if that head moved before it could be inspected."""
    if subprocess.run(["git", "cat-file", "-e", f"{head}^{{commit}}"], cwd=root,
                      capture_output=True).returncode:
        fetched = subprocess.run(["git", *github.git_options(os.environ), "fetch", "-q", remote,
                                  f"refs/heads/{branch}"], cwd=root, capture_output=True, text=True)
        if fetched.returncode:
            if _remote_head(root, remote, branch) != head:
                return None
            raise ClaimError(f"can't inspect the stale claim on {branch}: {_error(fetched)}")
    message = subprocess.run(["git", "show", "-s", "--format=%B", head], cwd=root,
                             capture_output=True, text=True)
    if message.returncode:
        # A force-push can make the old, unreferenced claim unavailable between ls-remote and fetch.
        return None
    match = re.search(r"^Factory-Board:\s*(\S+)\s*$", message.stdout, re.MULTILINE)
    return match.group(1) if match else None


def _open_pr(root: Path, branch: str) -> dict | None:
    """The branch's open PR, with the claim block and draft state a claim needs."""
    error = "GitHub returned no response"
    for attempt in range(5):
        p = subprocess.run(["gh", "pr", "list", "--head", branch, "--state", "open", "--json",
                            "url,body,isDraft,baseRefName", "--limit", "1"], cwd=root, capture_output=True, text=True)
        if p.returncode == 0:
            try:
                prs = json.loads(p.stdout or "[]")
                return prs[0] if prs else None
            except json.JSONDecodeError as e:
                error = str(e)
        else:
            error = p.stderr.strip()
        if attempt < 4:
            time.sleep(0.05)               # another board may be finishing its PR update
    raise ClaimError(f"can't read the open PR on {branch}: {error}")


def _commit(root: Path, task: Task, parent: str, board: str, host: str) -> str:
    """An empty commit on parent. No ref is made: the checkout's branches, index and files do not move."""
    message = f"factory: claim {task.id} [skip ci]\n\nFactory-Board: {board}\nFactory-Host: {host}"
    try:
        tree = subprocess.check_output(["git", "rev-parse", f"{parent}^{{tree}}"], cwd=root, text=True).strip()
        return subprocess.check_output(["git", "commit-tree", tree, "-p", parent, "-m", message],
                                       cwd=root, text=True).strip()
    except subprocess.CalledProcessError as e:
        raise ClaimError(f"can't make the claim commit on {parent}: {e}") from e


def _error(p: subprocess.CompletedProcess) -> str:
    return (p.stderr or p.stdout or f"exit {p.returncode}").strip()


def _retry(operation) -> bool:
    """Finish an idempotent GitHub update despite a transient concurrent-read failure."""
    for attempt in range(5):
        try:
            if operation():
                return True
        except (ClaimError, subprocess.CalledProcessError):
            pass
        if attempt < 4:
            time.sleep(0.05)
    return False


def _lost_note(root: Path, branch: str, url: str | None = None) -> str:
    """The holder and URL, when the open PR says who won; a leftover branch may have no PR."""
    pr = _open_pr(root, branch)
    if pr and parse(pr.get("body")):
        block = parse(pr.get("body")) or {}
        since = str(block.get("since") or "")[11:16]
        when = f" since {since} UTC" if since else ""
        return f"claimed by {block.get('host') or 'another board'}{when}: {pr['url']}"
    if pr:
        return f"{branch} already has an open PR: {pr['url']}"
    return f"claimed: {branch} was just created on origin"


def _claim_block(home: Path, kind: str) -> tuple[dict, str]:
    now = _now()
    block = {"board": board_id(home), "host": socket.gethostname(), "kind": kind,
             "since": now, "heartbeat": now}
    return block, now


def _block_line(block: dict) -> str:
    return f"{PREFIX}{json.dumps(block, separators=(',', ':'))} -->"


def _claim_body(block: dict) -> str:
    return (_block_line(block) +
            f"\nThe factory is building this task on {block['host']} since {block['since'][11:16]} UTC. "
            "This draft becomes ready for review when its gates pass.")


def _with_claim(block: dict, body: str) -> str:
    claimed = _claim_body(block)
    return claimed + (f"\n\n{body}" if body else "")


def _replace_block(body: str, first_line: str) -> str:
    """Replace only the claim block's first line; its prose and the PR body stay byte for byte."""
    lines = body.splitlines()
    lines[0] = first_line
    return "\n".join(lines) + ("\n" if body.endswith("\n") else "")


def _timestamp(value: str | None) -> dt.datetime | None:
    try:
        when = dt.datetime.fromisoformat((value or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return when.replace(tzinfo=dt.timezone.utc) if when.tzinfo is None else when.astimezone(dt.timezone.utc)


def _stale(home: Path, task_id: str, block: dict) -> bool:
    """A silent claim is stale after TTL; this board's claim is stale as soon as its run is gone."""
    heard = _timestamp(block.get("heartbeat") or block.get("since"))
    if heard is not None and (dt.datetime.now(dt.timezone.utc) - heard).total_seconds() > TTL:
        return True
    if block.get("board") != board_id(home):
        return False
    db = open_db(home)
    try:
        row = db.task(task_id)
        return row is None or row["status"] not in ACTIVE or not pid_alive(row["pid"])
    finally:
        db.close()


def _take_over(root: Path, home: Path, task: Task, pr: dict, remote_head: str, parent: str,
               base: str, kind: str, rework: bool, remote: str = "origin") -> Claim:
    """Replace a stale claim, leased on its commit. The lease lets exactly one racing run win."""
    from .stack import comment, edit_pr

    old = parse(pr.get("body")) or {}
    branch = f"factory/{task.id}"
    def lost_note() -> str:
        try:
            note = _lost_note(root, branch)
        except ClaimError:
            note = ""
        if note.startswith("claimed by "):
            return note
        # The winner may already have finished and removed its block. Report the claim this run found.
        since = str(old.get("since") or "")[11:16]
        when = f" since {since} UTC" if since else ""
        return f"claimed by {old.get('host') or 'another board'}{when}: {pr['url']}"

    # The branch and body are read separately. If another run won between those reads, this head is
    # its claim, not the stale one named by the body: never lease a second take-over against it.
    claimed_by = _claim_board(root, remote, branch, remote_head)
    if not claimed_by or claimed_by != old.get("board"):
        raise ClaimLost(lost_note())
    block, since = _claim_block(home, kind)
    sha = _commit(root, task, parent, block["board"], block["host"])
    p = subprocess.run(["git", *github.git_options(os.environ), "push", "-q",
                        f"--force-with-lease=refs/heads/{branch}:{remote_head}",
                        f"--force-with-lease=refs/heads/{branch}:", remote,
                        f"{sha}:refs/heads/{branch}"], cwd=root, capture_output=True, text=True)
    if p.returncode:
        raise ClaimLost(lost_note())
    body = _unclaimed_body(pr.get("body"))
    fields = {"body": _with_claim(block, body), "base": base}
    if not _retry(lambda: edit_pr(root, pr["url"], **fields)):
        raise ClaimError(f"can't rewrite the stale claim on {pr['url']}")
    silent = _timestamp(old.get("heartbeat") or old.get("since"))
    at = f"{silent:%H:%M}" if silent is not None else str(old.get("heartbeat") or "")[11:16]
    text = f"Took over the claim from {old.get('host') or 'another board'}, silent since {at} UTC."
    if not _retry(lambda: comment(root, pr["url"], text)):
        raise ClaimError(f"can't comment on the claim take-over on {pr['url']}")
    return Claim(sha=sha, url=pr["url"], branch=branch, body=body if rework else None,
                 board=block["board"], host=block["host"], kind=kind, since=since,
                 old_head=parent if rework else None)


def create(root: Path, home: Path, task: Task, pr_base: str, start: str, remote: str = "origin") -> Claim | None:
    """Claim a fresh build: push an empty commit on its base, then open its draft PR with the claim block.

    A branch left by an already-closed PR is replaced, leased on its old head. A recent claim commit with no PR
    belongs to a run still opening its draft; its age is the committer timestamp (an untrusted local clock is not
    a claim's heartbeat). A live claim on a draft is reported as lost; a stale one is taken over on the same PR.
    """
    branch = f"factory/{task.id}"
    remote_head = _remote_head(root, remote, branch)
    pr = _open_pr(root, branch) if remote_head else None
    if pr and parse(pr.get("body")):
        block = parse(pr.get("body")) or {}
        if not _stale(home, task.id, block):
            since = str(block.get("since") or "")[11:16]
            when = f" since {since} UTC" if since else ""
            raise ClaimLost(f"claimed by {block.get('host') or 'another board'}{when}: {pr['url']}")
        return _take_over(root, home, task, pr, remote_head, start, pr_base, "build", False, remote)
    if pr:
        if f"Factory task `{task.id}`" in str(pr.get("body") or ""):
            # The winner may already have removed its block; its final factory footer still identifies it.
            raise ClaimLost(f"claimed by another board: {pr['url']}")
        raise ClaimLost(_lost_note(root, branch))
    expected = remote_head
    if remote_head and _recent_claim(root, remote, branch, remote_head, task.id):
        # Another run pushed its claim but its draft create is still running, or crashed before it.
        raise ClaimLost(_lost_note(root, branch))

    block, since = _claim_block(home, "build")
    sha = _commit(root, task, start, block["board"], block["host"])
    p = subprocess.run(["git", *github.git_options(os.environ), "push", "-q",
                        f"--force-with-lease=refs/heads/{branch}:{expected}", remote,
                        f"{sha}:refs/heads/{branch}"], cwd=root, capture_output=True, text=True)
    if p.returncode:
        now = _remote_head(root, remote, branch)
        if now != expected:
            try:
                note = _lost_note(root, branch)
            except ClaimError:
                note = f"claimed: {branch} was just created on {remote}"
            raise ClaimLost(note)
        raise ClaimError(f"can't push the claim: {_error(p)}")

    title = f"{task.id}: " + prbody.shorten(task.goal, 72)   # pr_title with no verifier summary yet
    created = subprocess.run(["gh", "pr", "create", "--draft", "--base", pr_base, "--head", branch,
                              "--title", title, "--body", _claim_body(block)], cwd=root, capture_output=True, text=True)
    if created.returncode != 0:
        deleted = subprocess.run(["git", *github.git_options(os.environ), "push", "-q",
                                  f"--force-with-lease=refs/heads/{branch}:{sha}", remote,
                                  f":refs/heads/{branch}"], cwd=root, capture_output=True, text=True)
        if deleted.returncode:
            raise ClaimLost(_lost_note(root, branch))
        message = _error(created)
        # Repositories that disallow drafts cannot hold a visible claim. Put the branch back and run as before.
        if "draft pull requests are not supported" in message.lower() or "draft pull requests are disabled" in message.lower():
            print(f"warning: GitHub refused a draft PR ({message}); running without a claim", file=sys.stderr)
            return None
        raise ClaimError(f"can't open the claim draft: {message}")
    return Claim(sha=sha, url=created.stdout.strip().splitlines()[-1], branch=branch, board=block["board"],
                 host=block["host"], kind="build", since=since)


def _rework_lost_note(root: Path, home: Path, remote: str, branch: str) -> str:
    pr = _open_pr(root, branch)
    if pr and (block := parse(pr.get("body"))) and block.get("board") != board_id(home):
        since = str(block.get("since") or "")[11:16]
        return f"claimed by {block.get('host', 'unknown host')} since {since} UTC: {pr['url']}"
    head = _remote_head(root, remote, branch)
    return f"its PR moved: head is now {head or 'unknown'}"


def _restore_head(root: Path, home: Path, remote: str, branch: str, head: str, claim: str) -> None:
    """Undo a rework's claim when GitHub cannot hold it. The restore is leased on the claim commit."""
    restored = subprocess.run(["git", *github.git_options(os.environ), "push", "-q",
                               f"--force-with-lease=refs/heads/{branch}:{claim}", remote,
                               f"{head}:refs/heads/{branch}"], cwd=root, capture_output=True, text=True)
    if restored.returncode:
        current = _remote_head(root, remote, branch)
        if current != claim:
            raise ClaimLost(_rework_lost_note(root, home, remote, branch))
        raise ClaimError(f"can't put back the PR's head: {_error(restored)}")


def rework(root: Path, home: Path, task: Task, head: str, kind: str,
           base: str | None = None, remote: str = "origin") -> Claim | None:
    """Claim an open PR for a resolve, CI/review rework or --force rebuild.

    The claim commit sits on the PR's old head, which stays the base the agents build from. The PR becomes a draft
    and its old body is kept without the block for the final PR update. A stale claim is replaced by a commit on
    the stale claim's parent, never on the stale claim itself.
    """
    from .stack import edit_pr
    branch = f"factory/{task.id}"
    pr = _open_pr(root, branch)
    if not pr:
        return None
    remote_head = _remote_head(root, remote, branch)
    block = parse(pr.get("body"))
    if block and _stale(home, task.id, block):
        if subprocess.run(["git", "cat-file", "-e", f"{remote_head}^{{commit}}"], cwd=root,
                          capture_output=True).returncode:
            fetched = subprocess.run(["git", *github.git_options(os.environ), "fetch", "-q", remote,
                                      f"refs/heads/{branch}"], cwd=root, capture_output=True, text=True)
            if fetched.returncode:
                raise ClaimError(f"can't inspect the stale claim on {branch}: {_error(fetched)}")
        parent_p = subprocess.run(["git", "rev-parse", f"{remote_head}^"], cwd=root,
                                  capture_output=True, text=True)
        if parent_p.returncode != 0:
            raise ClaimError(f"can't read the stale claim's parent on {branch}: {parent_p.stderr.strip()}")
        parent = parent_p.stdout.strip()
        return _take_over(root, home, task, pr, remote_head, parent,
                          base or pr.get("baseRefName") or "", kind, True, remote)

    block, since = _claim_block(home, kind)
    sha = _commit(root, task, head, block["board"], block["host"])
    p = subprocess.run(["git", *github.git_options(os.environ), "push", "-q",
                        f"--force-with-lease=refs/heads/{branch}:{head}",
                        # Git uses a ref's first lease. The prefix-only lease lets GIT_TRACE readers
                        # identify a claiming push; it does not replace the protecting lease.
                        f"--force-with-lease=refs/heads/{branch}:", remote,
                        f"{sha}:refs/heads/{branch}"], cwd=root, capture_output=True, text=True)
    if p.returncode:
        now = _remote_head(root, remote, branch)
        if now != head:
            try:
                note = _rework_lost_note(root, home, remote, branch)
            except ClaimError:
                note = "its PR moved: head is now unknown"
            raise ClaimLost(note)
        raise ClaimError(f"can't push the claim: {_error(p)}")

    try:
        _mark_draft(root, pr["url"])
    except ClaimError as e:
        _restore_head(root, home, remote, branch, head, sha)
        message = str(e)
        refusal = message.lower()
        if "draft pull requests are not supported" in refusal or "draft pull requests are disabled" in refusal:
            print(f"warning: GitHub refused a draft PR ({message}); running without a claim", file=sys.stderr)
            return None
        raise ClaimError(f"can't turn the claim PR into a draft: {message}") from e

    body = _unclaimed_body(pr.get("body"))
    if not edit_pr(root, pr["url"], body=_with_claim(block, body)):
        _restore_head(root, home, remote, branch, head, sha)
        try:
            mark_ready(root, pr["url"])
        except ClaimError:
            pass
        raise ClaimError(f"can't put the claim block on {pr['url']}")
    return Claim(sha=sha, url=pr["url"], branch=branch, body=body, board=block["board"],
                 host=block["host"], kind=kind, since=since, old_head=head)


def _mark_draft(root: Path, url: str) -> None:
    try:
        node_id = subprocess.check_output(["gh", "pr", "view", url, "--json", "id", "-q", ".id"], cwd=root,
                                          text=True, stderr=subprocess.PIPE).strip()
        query = ("mutation($id: ID!) { convertPullRequestToDraft(input: {pullRequestId: $id}) "
                 "{ pullRequest { isDraft } } }")
        subprocess.check_output(["gh", "api", "graphql", "-f", f"query={query}", "-f", f"id={node_id}"],
                                cwd=root, text=True, stderr=subprocess.PIPE)
    except subprocess.CalledProcessError as e:
        message = (e.stderr or "").strip() or (e.stdout or "").strip() or str(e)
        raise ClaimError(message) from e


def mark_ready(root: Path, url: str) -> None:
    """Mark a claimed draft ready through GitHub's GraphQL mutation."""
    try:
        node_id = subprocess.check_output(["gh", "pr", "view", url, "--json", "id", "-q", ".id"], cwd=root,
                                          text=True, stderr=subprocess.PIPE).strip()
        query = ("mutation($id: ID!) { markPullRequestReadyForReview(input: {pullRequestId: $id}) "
                 "{ pullRequest { isDraft } } }")
        subprocess.check_output(["gh", "api", "graphql", "-f", f"query={query}", "-f", f"id={node_id}"],
                                cwd=root, text=True, stderr=subprocess.PIPE)
    except subprocess.CalledProcessError as e:
        message = (e.stderr or "").strip() or (e.stdout or "").strip() or str(e)
        raise ClaimError(f"can't mark {url} ready for review: {message}") from e


def _current_block(root: Path, claim: Claim) -> tuple[dict, dict]:
    pr = _open_pr(root, claim.branch)
    if not pr:
        raise ClaimError(f"can't read the claim PR on {claim.branch}")
    block = parse(pr.get("body"))
    if not block:
        raise ClaimError(f"the claim block is missing from {pr['url']}")
    return pr, block


def ensure(root: Path, claim: Claim) -> None:
    """Just before a candidate push, refuse to touch a PR another board has claimed."""
    pr, block = _current_block(root, claim)
    if block.get("board") != claim.board:
        raise ClaimLost(f"the claim was taken over by {block.get('host') or 'another board'}; nothing pushed")


def _commit_host(root: Path, sha: str) -> str:
    p = subprocess.run(["git", "show", "-s", "--format=%B", sha], cwd=root, capture_output=True, text=True)
    if p.returncode:
        return ""
    m = re.search(r"^Factory-Host:\s*(.+)$", p.stdout, re.MULTILINE)
    return m.group(1).strip() if m else ""


def moved_note(root: Path, claim: Claim, remote: str = "origin") -> str | None:
    """The take-over error when a leased push found the claim commit moved; None for another push error."""
    try:
        now = _remote_head(root, remote, claim.branch)
    except ClaimError:
        return None
    if now == claim.sha:
        return None
    if now and subprocess.run(["git", "cat-file", "-e", f"{now}^{{commit}}"], cwd=root,
                              capture_output=True).returncode:
        subprocess.run(["git", *github.git_options(os.environ), "fetch", "-q", remote,
                        f"refs/heads/{claim.branch}"], cwd=root, capture_output=True, text=True)
    host = _commit_host(root, now) if now else ""
    if not host:
        try:
            _, block = _current_block(root, claim)
            host = str(block.get("host") or "")
        except ClaimError:
            pass
    return f"the claim was taken over by {host or 'another board'}; nothing pushed"


def stop_heartbeat(claim: Claim) -> None:
    timer, claim._timer = claim._timer, None
    if timer is not None:
        timer.stop()


class ClaimHeartbeat:
    """A background timer that rewrites only the claim's heartbeat until the run ends."""

    def __init__(self, root: Path, claim: Claim, log=None):
        self.root, self.claim, self.log = root, claim, log
        self._stopped = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"claim-heartbeat-{claim.branch}", daemon=True)

    def start(self) -> None:
        self.claim._timer = self
        self._thread.start()

    def stop(self) -> None:
        self._stopped.set()
        if self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join()
        if self.claim._timer is self:
            self.claim._timer = None

    def _warning(self, text: str) -> None:
        if self.log is not None:
            self.log("claim", text)
        else:
            print(text, file=sys.stderr)

    def _beat(self) -> None:
        from .stack import edit_pr

        pr, block = _current_block(self.root, self.claim)
        if block.get("board") != self.claim.board or block.get("since") != self.claim.since:
            self._stopped.set()               # another run owns the block now; never overwrite its heartbeat
            return
        block["heartbeat"] = _now()
        body = _replace_block(pr.get("body") or "", _block_line(block))
        if not edit_pr(self.root, pr["url"], body=body):
            raise ClaimError("GitHub refused the claim heartbeat")

    def _run(self) -> None:
        while not self._stopped.wait(HEARTBEAT):
            try:
                self._beat()
            except Exception as e:             # a network failure must never stop the task's run
                self._warning(f"claim heartbeat failed; trying again at the next tick: {e}")


def _delete_claim(root: Path, claim: Claim, remote: str) -> None:
    p = subprocess.run(["git", *github.git_options(os.environ), "push", "-q",
                        f"--force-with-lease=refs/heads/{claim.branch}:{claim.sha}", remote,
                        f":refs/heads/{claim.branch}"], cwd=root, capture_output=True, text=True)
    if p.returncode:
        moved = moved_note(root, claim, remote)
        if moved:
            raise ClaimLost(moved)
        raise ClaimError(f"can't delete the claimed branch {claim.branch}: {_error(p)}")


def _restore_claim(root: Path, claim: Claim, remote: str) -> None:
    old = claim.old_head
    if not old:
        p = subprocess.run(["git", "rev-parse", f"{claim.sha}^"], cwd=root, capture_output=True, text=True)
        if p.returncode:
            raise ClaimError(f"can't find the PR head before its claim: {p.stderr.strip()}")
        old = p.stdout.strip()
    p = subprocess.run(["git", *github.git_options(os.environ), "push", "-q",
                        f"--force-with-lease=refs/heads/{claim.branch}:{claim.sha}", remote,
                        f"{old}:refs/heads/{claim.branch}"], cwd=root, capture_output=True, text=True)
    if p.returncode:
        moved = moved_note(root, claim, remote)
        if moved:
            raise ClaimLost(moved)
        raise ClaimError(f"can't put the PR's old head back on {claim.branch}: {_error(p)}")


def end(root: Path, home: Path, claim: Claim, note: str, remote: str = "origin") -> None:
    """End a failed or stopped run's claim, restoring a rework or closing and deleting a fresh draft."""
    from .stack import comment, edit_pr

    stop_heartbeat(claim)
    pr, block = _current_block(root, claim)
    if block.get("board") != claim.board:
        raise ClaimLost(f"the claim was taken over by {block.get('host') or 'another board'}; nothing pushed")
    if _remote_head(root, remote, claim.branch) != claim.sha:
        moved = moved_note(root, claim, remote)
        raise ClaimLost(moved or "the claim was taken over by another board; nothing pushed")
    first_note = (note or "run failed").splitlines()[0]
    text = f"The factory's run on {claim.host} failed: {first_note}"
    if claim.body is None:
        failed = {"board": claim.board, "host": claim.host, "at": _now()}
        marker = f"<!-- factory-claim-failed {json.dumps(failed, separators=(',', ':'))} -->"
        body = _replace_block(pr.get("body") or "", marker)
        if not edit_pr(root, claim.url, state="closed", body=body):
            raise ClaimError(f"can't close the failed claim draft {claim.url}")
        if not comment(root, claim.url, text):
            raise ClaimError(f"can't comment on the failed claim draft {claim.url}")
        _delete_claim(root, claim, remote)
        return

    _restore_claim(root, claim, remote)
    if not edit_pr(root, claim.url, body=claim.body):
        raise ClaimError(f"can't put the PR body back on {claim.url}")
    mark_ready(root, claim.url)
    if not comment(root, claim.url, text):
        raise ClaimError(f"can't comment on the failed claim on {claim.url}")
