"""Keep the release branch one pull request away from the land trunk."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
import json
from pathlib import Path
import subprocess

from . import prbody
from .config import Config
from .db import DB
from .pipeline import git

MERGE_INSTRUCTION = ("Merge this PR with a merge commit, not a squash or rebase, "
                     "so {trunk} and {release} keep one history.")


@dataclass(frozen=True)
class Promotion:
    """What a promote invocation wrote, or would write with dry_run."""
    title: str = ""
    body: str = ""
    url: str | None = None
    warning: str | None = None
    nothing: bool = False


@dataclass(frozen=True)
class Selection:
    """The promotion selection shared by the PR writer and the release reviewer."""

    trunk: str
    release: str
    head: str
    base: str
    commits: list[tuple[str, str]]
    tasks: list[tuple[dict, dict]]
    merge_shas: set[str]
    prs: list[dict]
    warning: str | None
    nothing: bool = False
    brief_tasks: list[dict] = field(default_factory=list)

    @property
    def other_commits(self) -> list[str]:
        return [subject for sha, subject in self.commits if sha not in self.merge_shas]

    @property
    def other(self) -> list[str]:
        return self.other_commits


class PromoteError(RuntimeError):
    pass


def _gh(root: Path, *args: str) -> str:
    p = subprocess.run(["gh", *args], cwd=root, capture_output=True, text=True)
    if p.returncode != 0:
        detail = (p.stderr or p.stdout).strip()
        raise PromoteError(f"gh {' '.join(args)}: {detail}")
    return p.stdout.strip()


def _merge_sha(pr: dict) -> str | None:
    """gh returns a mergeCommit object; older callers and test doubles may provide its oid directly."""
    commit = pr.get("mergeCommit")
    if isinstance(commit, dict):
        return commit.get("oid")
    return commit


def _commits(root: Path, trunk: str, release: str) -> list[tuple[str, str]]:
    """(sha, subject), oldest first, for the commits a promotion would carry."""
    out = git(root, "log", "--reverse", "--format=%H%x00%s",
              f"origin/{release}..origin/{trunk}")
    commits = []
    for line in out.splitlines():
        sha, sep, subject = line.partition("\0")
        if sep:
            commits.append((sha, subject))
    return commits


def _body(db: DB, tasks: list[tuple[dict, dict]], commits: list[tuple[str, str]],
          merge_shas: set[str], trunk: str, release: str, warning: str | None) -> str:
    sections: list[str] = []
    if warning:
        sections.append(warning)

    # Insertion order is the oldest merge in each plan; each plan's tasks stay oldest first too.
    plans: OrderedDict[str, list[str]] = OrderedDict()
    for row, pr in tasks:
        task = db.contract(row["id"])
        url = row["pr_url"]
        number = url.rstrip("/").rsplit("/", 1)[-1]
        landed = db.conn.execute(
            "SELECT 1 FROM runs WHERE task_id=? AND role='land' AND outcome='merged' LIMIT 1",
            (row["id"],)).fetchone() is not None
        merge = db.conn.execute(
            "SELECT outcome FROM runs WHERE task_id=? AND role='merge' ORDER BY id DESC LIMIT 1",
            (row["id"],)).fetchone()
        details = [f"[PR #{number}]({url})", f"risk {task.risk}",
                   "landed by factory land" if landed else "merged by a human"]
        if merge is not None and merge["outcome"] == "edited":
            details.append("edited before merge")
        line = f"- `{task.id}` — {prbody.first_sentence(task.goal)} — " + " — ".join(details)
        plans.setdefault(Path(row["plan"]).stem, []).append(line)

    for plan, lines in plans.items():
        sections.append(f"## {plan}\n\n" + "\n".join(lines))

    other = [subject for sha, subject in commits if sha not in merge_shas]
    if other:
        sections.append("## Other commits\n\n" + "\n".join(f"- {subject}" for subject in other))
    sections.append("## Merge with history\n\n" + MERGE_INSTRUCTION.format(trunk=trunk, release=release))
    return "\n\n".join(sections)


def _brief_task(db: DB, row: dict, pr: dict) -> dict:
    """The contract and arrival details the release brief needs for one selected task."""
    task = db.contract(row["id"])
    landed = db.conn.execute(
        "SELECT 1 FROM runs WHERE task_id=? AND role='land' AND outcome='merged' LIMIT 1",
        (row["id"],)).fetchone() is not None
    merge = db.conn.execute(
        "SELECT outcome FROM runs WHERE task_id=? AND role='merge' ORDER BY id DESC LIMIT 1",
        (row["id"],)).fetchone()
    return dict(id=row["id"], plan=Path(row["plan"]).stem, goal=task.goal, risk=task.risk,
                non_goals=list(task.non_goals), pr_url=row["pr_url"], landed=landed,
                edited=merge is not None and merge["outcome"] == "edited")


def select(root: Path, cfg: Config, db: DB, prs: list[dict] | None = None) -> Selection:
    """Select a promotion without opening or updating its PR.

    This is the selection ``run`` has always made: fetch both refs, take the trunk commits outside
    the release branch, and match merged board tasks to the merge commits in that set. The release
    reviewer uses the same result so its brief cannot describe a different promotion.
    """
    if cfg.land is None or cfg.trunk is None:
        raise PromoteError("land: is not configured in .factory/config.yaml")
    trunk, release = cfg.trunk, cfg.land.release
    git(root, "fetch", "origin", trunk, release)
    commits = _commits(root, trunk, release)
    head = git(root, "rev-parse", f"origin/{trunk}")
    base = git(root, "merge-base", f"origin/{trunk}", f"origin/{release}")
    count = int(git(root, "rev-list", "--count", "--no-merges",
                    f"origin/{trunk}..origin/{release}") or "0")
    warning = (f"{release} has {count} commits {trunk} lacks: merge {release} into {trunk} "
               "so the promotion stays a clean merge") if count else None
    if not commits:
        return Selection(trunk, release, head, base, [], [], set(), [], warning, nothing=True)

    # One list supplies both the board's merge commits and any existing promotion PR.
    if prs is None:
        try:
            prs = json.loads(_gh(
                root, "pr", "list", "--state", "all", "--limit", "1000", "--json",
                "headRefName,url,state,baseRefName,mergedAt,mergeCommit"))
        except json.JSONDecodeError as e:
            raise PromoteError(f"gh pr list returned invalid JSON: {e}") from e
        if not isinstance(prs, list):
            raise PromoteError("gh pr list did not return a list")
    by_url = {pr["url"]: pr for pr in prs}
    pending_shas = {sha for sha, _ in commits}
    tasks: list[tuple[dict, dict]] = []
    merge_shas: set[str] = set()
    for row in db.tasks():
        if row["status"] != "merged" or not row["pr_url"]:
            continue
        pr = by_url.get(row["pr_url"])
        if pr is None or pr.get("state") != "MERGED":
            continue
        sha = _merge_sha(pr)
        if not sha:
            continue
        merge_shas.add(sha)
        if sha in pending_shas:
            tasks.append((row, pr))
    tasks.sort(key=lambda item: (item[1].get("mergedAt") or "", item[0]["id"]))
    brief_tasks = [_brief_task(db, row, pr) for row, pr in tasks]
    return Selection(trunk, release, head, base, commits, tasks, merge_shas, prs, warning,
                     brief_tasks=brief_tasks)


def run(root: Path, cfg: Config, db: DB, dry_run: bool = False) -> Promotion:
    """Open or update the single trunk-to-release PR, without merging either branch."""
    selection = select(root, cfg, db)
    if selection.nothing:
        return Promotion(warning=selection.warning, nothing=True)

    title = f"Promote {selection.trunk} to {selection.release}: {len(selection.tasks)} tasks"
    body = _body(db, selection.tasks, selection.commits, selection.merge_shas,
                 selection.trunk, selection.release, selection.warning)
    if dry_run:
        return Promotion(title=title, body=body, warning=selection.warning)

    existing = next((pr for pr in selection.prs if pr.get("state") == "OPEN"
                     and pr.get("headRefName") == selection.trunk
                     and pr.get("baseRefName") == selection.release), None)
    if existing is None:
        url = _gh(root, "pr", "create", "--base", selection.release, "--head", selection.trunk,
                  "--title", title, "--body", body)
    else:
        url = existing["url"]
        number = url.rstrip("/").rsplit("/", 1)[-1]
        _gh(root, "api", "-X", "PATCH", f"repos/{{owner}}/{{repo}}/pulls/{number}",
            "-f", "title=", "-f", "body=", "-f", f"title={title}", "-f", f"body={body}")
    return Promotion(title=title, body=body, url=url, warning=selection.warning)
