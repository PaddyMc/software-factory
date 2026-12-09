"""A fresh build's origin branch lock and its draft-PR record."""

from __future__ import annotations

import json
import os
import secrets
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from . import github, prbody


RECENT_CLAIM_SECONDS = 1800


@dataclass(frozen=True)
class Claim:
    sha: str
    url: str
    branch: str
    body: str = ""                       # a rework's PR body before its claim block went on


class ClaimLost(Exception):
    """Another board or an existing PR owns the task branch."""


class ClaimError(Exception):
    """The claim could not be made or completed."""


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
    """Read the machine-readable first line of a claim body."""
    if not body:
        return None
    first = body.splitlines()[0]
    if not first.startswith("<!-- factory-claim ") or not first.endswith(" -->"):
        return None
    try:
        block = json.loads(first[len("<!-- factory-claim "):-len(" -->")])
    except (json.JSONDecodeError, TypeError):
        return None
    return block if isinstance(block, dict) else None


def _error(result: subprocess.CompletedProcess) -> str:
    return result.stderr.strip() or result.stdout.strip() or f"command exited {result.returncode}"


def _remote_head(root: Path, remote: str, branch: str) -> str | None:
    result = subprocess.run(["git", *github.git_options(os.environ), "ls-remote", remote,
                             f"refs/heads/{branch}"], cwd=root, capture_output=True, text=True)
    if result.returncode:
        raise ClaimError(f"can't push the claim: {_error(result)}")
    out = result.stdout.split()
    return out[0] if out else None


def _open_pr(root: Path, branch: str) -> dict | None:
    result = subprocess.run(["gh", "pr", "list", "--head", branch, "--state", "open", "--json",
                             "url,body,isDraft"], cwd=root, capture_output=True, text=True)
    if result.returncode:
        raise ClaimError(f"can't inspect {branch}: {_error(result)}")
    prs = json.loads(result.stdout or "[]")
    return prs[0] if prs else None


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
    return time.time() - committed < RECENT_CLAIM_SECONDS


def _delete(root: Path, remote: str, branch: str, sha: str) -> None:
    subprocess.run(["git", *github.git_options(os.environ), "push", "-q",
                    f"--force-with-lease=refs/heads/{branch}:{sha}", remote, f":refs/heads/{branch}"],
                   cwd=root, capture_output=True, text=True)


def _hhmm(value: object) -> str:
    try:
        when = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return when.astimezone(timezone.utc).strftime("%H:%M")
    except ValueError:
        text = str(value)
        return text[11:16] if len(text) >= 16 else "unknown time"


def _lost_note(root: Path, branch: str) -> str:
    pr = _open_pr(root, branch)
    if pr:
        block = parse(pr.get("body"))
        if block:
            return (f"claimed by {block.get('host', 'unknown host')} since {_hhmm(block.get('since'))} UTC: "
                    f"{pr['url']}")
        return f"{branch} already has an open PR: {pr['url']}"
    return f"claimed: {branch} was just created on origin"


def _claim_commit(root: Path, home: Path, task, parent: str, kind: str) -> tuple[str, str]:
    """An empty commit on parent, and the claim block that records it on the PR."""
    board = board_id(home)
    host = socket.gethostname()
    since = datetime.now(timezone.utc).isoformat()
    block = {"board": board, "host": host, "kind": kind, "since": since, "heartbeat": since}
    body = (f"<!-- factory-claim {json.dumps(block)} -->\n"
            f"The factory is building this task on {host} since {since[11:16]} UTC. "
            "This draft becomes ready for review when its gates pass.")
    message = (f"factory: claim {task.id} [skip ci]\n\n"
               f"Factory-Board: {board}\nFactory-Host: {host}")
    tree = subprocess.check_output(["git", "rev-parse", f"{parent}^{{tree}}"], cwd=root, text=True).strip()
    sha = subprocess.check_output(["git", "commit-tree", tree, "-p", parent, "-m", message], cwd=root,
                                  text=True).strip()
    return sha, body


def create(root: Path, home: Path, task, base_ref: str, base_sha: str, remote: str = "origin") -> Claim | None:
    """Claim a fresh build, returning its draft PR, or None when drafts are unsupported."""
    branch = f"factory/{task.id}"
    sha, body = _claim_commit(root, home, task, base_sha, "build")

    head = _remote_head(root, remote, branch)
    expected = ""
    if head:
        # An open PR or a fresh claim is still owned. Anything else is the leftover a fresh build
        # used to replace, but now the replacement is leased on the head the run actually read.
        if _open_pr(root, branch) is None and not _recent_claim(root, remote, branch, head, task.id):
            expected = head
    lease = f"--force-with-lease=refs/heads/{branch}:{expected}"
    pushed = subprocess.run(["git", *github.git_options(os.environ), "push", "-q", lease, remote,
                             f"{sha}:refs/heads/{branch}"], cwd=root, capture_output=True, text=True)
    if pushed.returncode:
        current = _remote_head(root, remote, branch)
        if current is not None and (not expected or current != expected):
            raise ClaimLost(_lost_note(root, branch))
        raise ClaimError(f"can't push the claim: {_error(pushed)}")

    title = f"{task.id}: " + prbody.shorten(task.goal, 72)   # pr_title with no verifier summary yet
    draft = subprocess.run(["gh", "pr", "create", "--draft", "--base", base_ref, "--head", branch,
                            "--title", title, "--body", body], cwd=root, capture_output=True, text=True)
    if draft.returncode:
        message = _error(draft)
        _delete(root, remote, branch, sha)
        refusal = message.lower()
        if "draft pull requests are not supported" in refusal or "draft pull requests are disabled" in refusal:
            print(f"warning: GitHub refused a draft PR ({message}); running without a claim", file=sys.stderr)
            return None
        raise ClaimError(f"can't open the claim draft: {message}")
    url = draft.stdout.strip().splitlines()[-1]
    return Claim(sha=sha, url=url, branch=branch)


def _unclaimed_body(body: str | None) -> str:
    """The PR body below its claim block, unchanged."""
    body = body or ""
    if parse(body) and "\n\n" in body:
        return body.split("\n\n", 1)[1]
    return body


def _own_claim(root: Path, home: Path, task_id: str, sha: str, block: dict | None) -> bool:
    """Whether sha is this board's temporary claim commit, rather than merely a claim-looking body."""
    if not block or block.get("board") != board_id(home):
        return False
    shown = subprocess.run(["git", "show", "-s", "--format=%B", sha], cwd=root,
                           capture_output=True, text=True)
    if shown.returncode:
        return False
    lines = shown.stdout.splitlines()
    return bool(lines) and lines[0] == f"factory: claim {task_id} [skip ci]" and \
        f"Factory-Board: {block['board']}" in lines


def _rework_lost_note(root: Path, home: Path, remote: str, branch: str) -> str:
    pr = _open_pr(root, branch)
    if pr and (block := parse(pr.get("body"))) and block.get("board") != board_id(home):
        return (f"claimed by {block.get('host', 'unknown host')} since {_hhmm(block.get('since'))} UTC: "
                f"{pr['url']}")
    head = _remote_head(root, remote, branch)
    return f"its PR moved: head is now {head or 'unknown'}"


def _mark_draft(root: Path, url: str) -> None:
    """Turn an existing PR into a draft through GitHub's GraphQL mutation."""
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


def _restore_head(root: Path, home: Path, remote: str, branch: str, head: str, claim: str) -> None:
    """Roll a just-pushed claim back, without ever replacing a head that moved again."""
    restored = subprocess.run(["git", *github.git_options(os.environ), "push", "-q",
                               f"--force-with-lease=refs/heads/{branch}:{claim}", remote,
                               f"{head}:refs/heads/{branch}"], cwd=root, capture_output=True, text=True)
    if restored.returncode:
        current = _remote_head(root, remote, branch)
        if current != claim:
            raise ClaimLost(_rework_lost_note(root, home, remote, branch))
        raise ClaimError(f"can't put back the PR's head: {_error(restored)}")


def rework(root: Path, home: Path, task, head: str, kind: str, remote: str = "origin") -> Claim | None:
    """Claim an open PR before reworking it, or return None when drafts are unsupported.

    The build still starts at head. The claim is only a temporary remote commit, and every later push
    is leased on it so that replacing it cannot overwrite another board's or a human's work.
    """
    branch = f"factory/{task.id}"
    pr = _open_pr(root, branch)
    if pr is None:
        return None
    current = _remote_head(root, remote, branch)
    block = parse(pr.get("body"))
    own_claim = current and current != head and _own_claim(root, home, task.id, current, block)
    expected = current if own_claim else head
    sha, claim_body = _claim_commit(root, home, task, head, kind)
    lease = f"--force-with-lease=refs/heads/{branch}:{expected}"
    pushed = subprocess.run(["git", *github.git_options(os.environ), "push", "-q", lease,
                             # Git uses a ref's first lease. The prefix-only lease also lets GIT_TRACE
                             # readers identify a claiming push; it does not replace the protecting lease.
                             f"--force-with-lease=refs/heads/{branch}:", remote,
                             f"{sha}:refs/heads/{branch}"], cwd=root, capture_output=True, text=True)
    if pushed.returncode:
        now = _remote_head(root, remote, branch)
        if now != expected:
            raise ClaimLost(_rework_lost_note(root, home, remote, branch))
        raise ClaimError(f"can't push the claim: {_error(pushed)}")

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

    from .stack import edit_pr
    body = _unclaimed_body(pr.get("body"))
    if not edit_pr(root, pr["url"], body=f"{claim_body}\n\n{body}"):
        _restore_head(root, home, remote, branch, head, sha)
        try:
            mark_ready(root, pr["url"])
        except ClaimError:
            pass
        raise ClaimError(f"can't put the claim block on {pr['url']}")
    return Claim(sha=sha, url=pr["url"], branch=branch, body=body)


def mark_ready(root: Path, url: str) -> None:
    """Mark a claimed draft ready through GitHub's GraphQL mutation."""
    try:
        node_id = subprocess.check_output(["gh", "pr", "view", url, "--json", "id", "-q", ".id"], cwd=root,
                                          text=True, stderr=subprocess.PIPE).strip()
        query = ("mutation($id: ID!) { markPullRequestReadyForReview(input: {pullRequestId: $id}) "
                 "{ pullRequest { isDraft } } }")
        subprocess.run(["gh", "api", "graphql", "-f", f"query={query}", "-f", f"id={node_id}"], cwd=root,
                       check=True, capture_output=True, text=True)
    except subprocess.CalledProcessError as e:
        message = (e.stderr or "").strip() or (e.stdout or "").strip() or str(e)
        raise ClaimError(f"can't mark the claim draft ready: {message}") from e
