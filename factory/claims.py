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


def create(root: Path, home: Path, task, base_ref: str, base_sha: str, remote: str = "origin") -> Claim | None:
    """Claim a fresh build, returning its draft PR, or None when drafts are unsupported."""
    branch = f"factory/{task.id}"
    board = board_id(home)
    host = socket.gethostname()
    since = datetime.now(timezone.utc).isoformat()
    block = {"board": board, "host": host, "kind": "build", "since": since, "heartbeat": since}
    body = (f"<!-- factory-claim {json.dumps(block)} -->\n"
            f"The factory is building this task on {host} since {since[11:16]} UTC. "
            "This draft becomes ready for review when its gates pass.")
    message = (f"factory: claim {task.id} [skip ci]\n\n"
               f"Factory-Board: {board}\nFactory-Host: {host}")
    tree = subprocess.check_output(["git", "rev-parse", f"{base_sha}^{{tree}}"], cwd=root, text=True).strip()
    sha = subprocess.check_output(["git", "commit-tree", tree, "-p", base_sha, "-m", message], cwd=root,
                                  text=True).strip()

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
