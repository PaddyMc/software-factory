"""Whether an open factory PR can land on the configured trunk, and the pass that lands it."""

from __future__ import annotations

import datetime as dt
import json
import re
import subprocess
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable

from . import ci, config as C, contracts, gates as G, handoff, lander, landstate, prbody, sandbox as S, stack
from .db import ACTIVE, DB, pid_alive
from .pipeline import Stopped, git, remove_worktree
from .stack import PR_NUMBER, comment


def fix_blocker(row, cfg: C.Config) -> str | None:
    """The blocker a fix-flow run can address, in the wording used by land's events."""
    if row["status"] == "conflict":
        return f"a conflict with {row['base_ref'] or cfg.trunk}"
    if row["status"] == "ci_failed":
        match = re.search(r"CI fails on its head: (.*?): `factory run ", row["note"] or "")
        checks = match.group(1) if match else ""
        return f"failing CI ({checks})" if checks else "failing CI"
    if row["status"] == "changes_requested" and row["land_hold"] is not None:
        return "the lander's hold"
    return None


def fix_cap_note(row) -> str:
    """The stable board note doubles as the marker that its PR comment was posted."""
    return (f"fixed {row['land_fixes']} times by factory land: fix it by hand or "
            f"factory run {row['id']}")


def readiness(row, task, pr: dict, cfg) -> tuple[str, str | None]:
    """Judge one board task from its contract and GitHub's view of its PR.

    The verdict is ``ready``, ``waits`` (the factory can make progress later), or ``human`` (a person must
    decide). Reasons are deliberately ordered so a dry run reports the first thing blocking the landing.
    """
    if cfg.land is not None and fix_blocker(row, cfg) is not None and \
            row["land_fixes"] >= cfg.land.max_fixes:
        return "human", f"fixed {row['land_fixes']} times by factory land"
    if row["status"] != "pr_open":
        return "waits", f"{row['status']}: {row['note'] or ''}"
    if pr.get("state") != "OPEN":
        return "waits", "PR is not open"
    if cfg.land is not None and row["land_holds"] > cfg.land.max_holds:
        return "human", f"held {row['land_holds']} times by the lander"

    trunk = cfg.trunk
    base = pr.get("baseRefName")
    if base != trunk and base and base.startswith("factory/"):
        return "waits", f"stacked on {base.removeprefix('factory/')}"
    if base != trunk:
        return "human", f"targets {base}, not the trunk {trunk}"

    candidate = row["candidate_sha"]
    if not candidate or pr.get("headRefOid") != candidate:
        return "human", "someone else pushed to it"

    mergeable = pr.get("mergeable")
    if mergeable == "UNKNOWN":
        return "waits", "GitHub hasn't computed mergeability yet"
    if mergeable == "CONFLICTING":
        return "waits", f"conflicts with {trunk}"
    if mergeable != "MERGEABLE":
        return "waits", "GitHub hasn't computed mergeability yet"

    rollup = pr.get("statusCheckRollup") or []
    if running := ci.pending(rollup):
        return "waits", f"CI running ({len(running)} of {len(rollup)} checks pending)"
    if failed := ci.failing(rollup):
        return "waits", f"CI failed ({ci.names(failed)})"
    if not rollup and (cfg.land is None or cfg.land.require_checks):
        return "waits", "no CI checks on its head yet"

    if task.risk == "high":
        return "human", "risk: high"
    guidance = set(cfg.guidance)
    for changed in pr.get("files") or []:
        path = changed.get("path") or ""
        if path.startswith((".factory/", ".github/")) or path in guidance:
            return "human", f"changes {path}"
    if pr.get("mergeStateStatus") == "BEHIND":
        return "waits", f"behind {trunk}"
    return "ready", None


@dataclass
class PassResult:
    """The externally useful result of one pass; a refusal is retried by a later pass."""

    refused: bool = False
    merged: list[str] = field(default_factory=list)


def event(message: str) -> None:
    """One timestamped, single-line watch event (also used by a one-shot pass)."""
    stamp = dt.datetime.now().isoformat(timespec="seconds")
    text = re.sub(r"\s+", " ", message).strip()
    print(f"{stamp} {text}", flush=True)


def _reason(state: dict[str, str], task_id: str, kind: str, why: str | None,
            log: Callable[[str], None]) -> None:
    """Waiting/human reasons are events only when they change, not once per poll."""
    reason = f"{kind}: {why or ''}"
    if state.get(task_id) == reason:
        return
    state[task_id] = reason
    log(f"{task_id}: {reason}")


def _human_review(task: contracts.Task, kind: str, why: str | None) -> bool:
    """High-risk and steering-path PRs still get the lander's report, but never a factory merge."""
    return kind == "human" and (why == "risk: high" or (why or "").startswith("changes "))


def _reviews_at(db: DB, task_id: str, head: str):
    return db.conn.execute(
        "SELECT * FROM runs WHERE task_id=? AND role='land' AND step='review' AND sha=? ORDER BY id",
        (task_id, head)).fetchall()


def _passing_gates_at_head(db: DB, task_id: str, head: str) -> bool:
    """The newest passing gates run, not merely any old pass at this sha, must name this head."""
    row = db.conn.execute(
        "SELECT sha FROM runs WHERE task_id=? AND role IN ('verify','land') "
        "AND step='gates' AND outcome='pass' ORDER BY id DESC LIMIT 1", (task_id,)).fetchone()
    return bool(row and row["sha"] == head)


def _gate_table_at_head(db: DB, task_id: str, head: str) -> str:
    row = db.conn.execute(
        "SELECT report FROM runs WHERE task_id=? AND role IN ('verify','land') "
        "AND step='gates' AND outcome='pass' AND sha=? ORDER BY id DESC LIMIT 1",
        (task_id, head)).fetchone()
    return (row["report"] or "") if row else ""


def _last_build_review(db: DB, task_id: str) -> str:
    row = db.conn.execute(
        "SELECT report FROM runs WHERE task_id=? AND role='review' ORDER BY id DESC LIMIT 1",
        (task_id,)).fetchone()
    return (row["report"] or "") if row else ""


def _earlier_findings(db: DB, task_id: str) -> str:
    rows = db.conn.execute(
        "SELECT id, sha, report FROM runs WHERE task_id=? AND role='land' AND step='review' "
        "AND report IS NOT NULL AND report != '' ORDER BY id", (task_id,)).fetchall()
    return "\n\n".join(f"### Review {r['id']} at {r['sha'] or '(unknown head)'}\n\n{r['report']}" for r in rows)


def _trunk_ref(root: Path, trunk: str) -> str:
    """Judge against the fetched trunk, without moving the operator's local trunk branch."""
    remote = f"origin/{trunk}"
    return remote if git(root, "rev-parse", "--verify", f"{remote}^{{commit}}", check=False).strip() else trunk


def _worktree(root: Path, home: Path, task_id: str, head: str, purpose: str) -> Path:
    path = home / "review" / f"{task_id}-{head[:12]}-{purpose}"
    if path.exists():
        remove_worktree(path, root)
    git(root, "worktree", "add", "-q", "--detach", str(path), head)
    return path


def _gate_failures(report: str, results) -> str:
    """The table plus each failing gate's unabridged output, which becomes the HOLD findings."""
    failed = [r for r in results if r.ok is False]
    details = "\n\n".join(f"### {r.name}\n\n{r.detail or '(no output)'}" for r in failed)
    return report + (f"\n\n## Failing gate output\n\n{details}" if details else "") + "\n\nVERDICT: HOLD"


def _run_gates(root: Path, home: Path, db: DB, task: contracts.Task, head: str, cfg: C.Config,
               merge_base: str, no_sandbox: bool) -> bool:
    """Run the real factory gates at the head in a detached, throwaway worktree."""
    wt = _worktree(root, home, task.id, head, "gates")
    # Gates keep their normal verify history as well as the land pass's audit record.
    run_ids = [db.start_run(task.id, role, db.task(task.id)["attempts"], step="gates")
               for role in ("verify", "land")]

    def finish(outcome: str, report: str) -> None:
        for run_id in run_ids:
            db.finish_run(run_id, outcome, report, sha=head)

    try:
        sbx = S.make(wt, home / "cache", sandbox=not no_sandbox, cfg=cfg.sandbox)
        results = G.run_gates(task, wt, merge_base, head, sbx, cfg)
        table = G.table(results)
        passed = G.passed(results)
        finish("pass" if passed else "fail", table)
        if not passed:
            # The gate failure itself is the review decision: no lander model is called for it.
            review_id = db.start_run(task.id, "land", db.task(task.id)["attempts"], step="review")
            db.finish_run(review_id, "hold", _gate_failures(table, results), sha=head)
        return passed
    except (KeyboardInterrupt, Stopped):
        finish("stopped", "factory land stopped while the gates were running")
        raise
    except Exception as e:
        finish("error", f"{type(e).__name__}: {e}")
        raise
    finally:
        remove_worktree(wt, root)


def _api_values(root: Path, path: str) -> list | None:
    """Read a possibly paginated GitHub REST collection through gh, flattening its JSON pages."""
    p = subprocess.run(["gh", "api", "--paginate", f"{path}?per_page=100"], cwd=root,
                       capture_output=True, text=True)
    if p.returncode != 0:
        return None
    decoder = json.JSONDecoder()
    text = p.stdout.lstrip("\ufeff")
    values = []
    try:
        while text.lstrip():
            text = text.lstrip()
            value, end = decoder.raw_decode(text)
            values.extend(value if isinstance(value, list) else [value])
            text = text[end:]
    except json.JSONDecodeError:
        return None
    return values


def _review_requests(root: Path, db: DB, task_id: str, url: str) -> list[dict]:
    """The reviewer change requests made since this land last reviewed the task."""
    match = PR_NUMBER.search(url or "")
    if not match:
        return []
    values = _api_values(root, f"repos/{{owner}}/{{repo}}/pulls/{match.group(1)}/reviews")
    if values is None:
        return []
    last = db.conn.execute(
        "SELECT ended_at FROM runs WHERE task_id=? AND role='land' AND step='review' "
        "ORDER BY id DESC LIMIT 1", (task_id,)).fetchone()
    reviewed_at = last["ended_at"] if last is not None else None
    requests = []
    for review in values:
        if not isinstance(review, dict) or review.get("state") != "CHANGES_REQUESTED":
            continue
        submitted = review.get("submitted_at")
        if reviewed_at and submitted and submitted <= reviewed_at:
            continue
        requests.append(review)
    return requests


def _conversation(root: Path, url: str) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """The PR's issue/review conversation and its inline review comments, all through `gh api`."""
    match = PR_NUMBER.search(url or "")
    if not match:
        return [], []
    number = match.group(1)
    issue = _api_values(root, f"repos/{{owner}}/{{repo}}/issues/{number}/comments") or []
    submitted = _api_values(root, f"repos/{{owner}}/{{repo}}/pulls/{number}/reviews") or []
    inline = _api_values(root, f"repos/{{owner}}/{{repo}}/pulls/{number}/comments") or []
    conversation = []
    for item in [*issue, *submitted]:
        if not isinstance(item, dict):
            continue
        author = (item.get("user") or {}).get("login") or "unknown"
        body = (item.get("body") or "").strip()
        if body:
            state = f" ({item['state']})" if item.get("state") else ""
            conversation.append((author, f"{state} {body}".strip()))
    comments = []
    for item in inline:
        if not isinstance(item, dict):
            continue
        author = (item.get("user") or {}).get("login") or "unknown"
        line = item.get("line") if item.get("line") is not None else item.get("original_line")
        where = f"{item.get('path') or '(unknown path)'}:{line if line is not None else '?'}"
        comments.append((author, f"{where} — {item.get('body') or ''}"))
    return conversation, comments


def _checks(rollup: list[dict]) -> list[tuple[str, str]]:
    out = []
    for check in rollup:
        if check.get("__typename") == "StatusContext" or "context" in check:
            out.append((check.get("context") or "?", check.get("state") or ""))
        else:
            name = " / ".join(x for x in (check.get("workflowName"), check.get("name")) if x) or "?"
            out.append((name, check.get("conclusion") or check.get("status") or ""))
    return out


def _review(root: Path, home: Path, db: DB, task: contracts.Task, row, pr: dict, head: str,
            cfg: C.Config, merge_base: str, model: str | None, log: Callable[[str], None]):
    """Review the pinned head in its own throwaway worktree, with all GitHub evidence in the brief."""
    wt = _worktree(root, home, task.id, head, "lander")
    try:
        conversation, inline = _conversation(root, row["pr_url"])
        return lander.review(
            root=root, db=db, task=task, worktree=wt, cfg=cfg, merge_base=merge_base,
            url=row["pr_url"], title=pr.get("title") or task.goal, body=pr.get("body") or "",
            trunk=cfg.trunk, head=head, gates=_gate_table_at_head(db, task.id, head),
            checks=_checks(pr.get("statusCheckRollup") or []),
            review_report=_last_build_review(db, task.id), conversation=conversation,
            inline_comments=inline, earlier_findings=_earlier_findings(db, task.id),
            log=lambda tag, text: log(f"{task.id}: {tag}: {text}"), model=model)
    finally:
        remove_worktree(wt, root)


def _capped(task_id: str, report: str) -> str:
    return prbody.cap(report, prbody.BLOCK_LIMIT, f"factory show {task_id} --role land --step review")


def _comment(root: Path, url: str, body: str, log: Callable[[str], None], task_id: str) -> bool:
    posted = comment(root, url, body)
    if not posted:
        log(f"{task_id}: couldn't post the PR comment")
    return posted


class Fixes:
    """The fix children started by one land process, supervised only while it watches."""

    def __init__(self, db: DB, root: Path, cfg: C.Config, launch: Callable,
                 log: Callable[[str], None] = event):
        self.db, self.root, self.cfg = db, root, cfg
        self.launch, self.log = launch, log
        self.children = {}

    def reap(self) -> None:
        """Report each finished child and release its slot before another fix is started."""
        for task_id, child in list(self.children.items()):
            if child.poll() is None:
                continue
            row = self.db.task(task_id)
            self.log(f"{task_id}: fix finished: {row['status'] if row is not None else 'unknown'}")
            if row is not None and row["pid"] == getattr(child, "pid", None):
                self.db.update(task_id, pid=None)
            del self.children[task_id]

    def _cap(self, task_id: str, row) -> None:
        note = fix_cap_note(row)
        if row["note"] != note and _comment(self.root, row["pr_url"], note, self.log, task_id):
            self.db.update(task_id, note=note)

    def _reserve(self, task: contracts.Task, row) -> bool:
        """Claim one shared fix slot; the cap check is repeated inside every leased retry."""
        seed = _seed_handoff(self.db, row, row["candidate_sha"])
        claimed = False

        def update(old: handoff.Handoff | None) -> handoff.Handoff:
            nonlocal claimed
            record = handoff.carry(seed, old) if old is not None else seed
            claimed = record.counts.fixes < self.cfg.land.max_fixes
            if not claimed:
                return record
            counts = replace(record.counts, fixes=record.counts.fixes + 1)
            return replace(record, counts=counts)

        try:
            written = landstate.write_task(self.root, task.id, update)
        except Exception as e:
            self.log(f"{task.id}: couldn't record its fix: {type(e).__name__}: {e}")
            return False
        current = self.db.task(task.id)
        if current is not None:
            self.db.update(task.id, land_fixes=max(current["land_fixes"] or 0, written.counts.fixes))
        return claimed

    def start(self, entries: list[tuple]) -> None:
        """Start eligible fixes in plan order, after the pass has landed everything ready."""
        for task, old_row, pr in entries:
            row = self.db.task(task.id)
            if row is None or not row["pr_url"]:
                continue
            blocker = fix_blocker(row, self.cfg)
            if blocker is None:
                continue
            if self.db.deps(task)[1]:   # `factory run` refuses until each dependency is merged or has an open PR
                continue
            if row["land_fixes"] >= self.cfg.land.max_fixes:
                self._cap(task.id, row)
                continue
            child = self.children.get(task.id)
            if child is not None and child.poll() is None:
                continue
            if row["pid"] and pid_alive(row["pid"]):
                continue
            running = sum(kid.poll() is None for kid in self.children.values())
            if running >= self.cfg.land.fix_parallel:
                continue
            if not self._reserve(task, row):
                row = self.db.task(task.id)
                if row is not None and row["land_fixes"] >= self.cfg.land.max_fixes:
                    self._cap(task.id, row)
                continue
            args = ["--flow", "fix", "--quiet", "--max-cost", str(self.cfg.land.fix_max_cost),
                    "--max-attempts", "2"]
            try:
                child = self.launch(task.id, args)
            except Exception as e:
                self.log(f"{task.id}: couldn't start a fix: {type(e).__name__}: {e}")
                continue
            self.children[task.id] = child
            self.log(f"{task.id}: fixing {blocker} (pid {getattr(child, 'pid', '?')})")


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _sentence(reason: str) -> str:
    """Readiness's wording, made into a sentence without changing its wording."""
    reason = reason.strip()
    return reason if not reason or reason.endswith((".", "!", "?")) else reason + "."


def _human_code(task: contracts.Task, reason: str) -> str | None:
    """The shared catalogue code for one of readiness's human verdicts."""
    if task.risk == "high" or reason == "risk: high":
        return "risk_high"
    if reason.startswith("changes "):
        return "protected_path"
    if reason == "someone else pushed to it":
        return "pushed"
    if reason.startswith("targets "):
        return "other_base"
    if reason.startswith("held "):
        return "hold_cap"
    if reason.startswith("fixed "):
        return "fix_cap"
    return None


def _fix_running(row, cfg: C.Config, fixes: Fixes | None) -> bool:
    """Whether the blocker readiness reports has a live fix child behind it."""
    if fix_blocker(row, cfg) is None:
        return False
    child = fixes.children.get(row["id"]) if fixes is not None else None
    return bool((child is not None and child.poll() is None) or
                (row["pid"] and pid_alive(row["pid"])))


def _board_counts(db: DB, row, head: str, *, exclude_hold: int | None = None) -> handoff.Counts:
    """Seed a missing shared record from the board and its current hold history."""
    count = row["land_holds"] or 0
    held = []
    if count:
        reviews = db.conn.execute(
            "SELECT id, sha FROM runs WHERE task_id=? AND role='land' AND step='review' "
            "AND outcome='hold' AND sha IS NOT NULL AND sha != '' ORDER BY id", (row["id"],))
        for review in reviews:
            if review["id"] != exclude_hold and review["sha"] not in held:
                held.append(review["sha"])
        held = held[-count:]
        if len(held) < count and head and head not in held:
            held.append(head)
        while len(held) < count and held:
            # A pre-sharing board has a count but may not name all of its old heads.
            held.append(held[-1])
    return handoff.Counts(holds=tuple(held), fixes=row["land_fixes"] or 0,
                          no_verdict={}, refused=None)


def _seed_handoff(db: DB, row, head: str, *, exclude_hold: int | None = None) -> handoff.Handoff:
    """Make the first record a hold or fix can update before this pass's full judgement."""
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    return handoff.Handoff(
        task_id=row["id"], head=head, state="waits", code="waits",
        reason=_sentence(row["note"] or "factory land is updating its shared counts"),
        next_step=None, link=row["pr_url"], blocks=(), blocked_by=None,
        since=now, board="", checked_at=now,
        counts=_board_counts(db, row, head, exclude_hold=exclude_hold))


def _share_count(root: Path, db: DB, row, head: str, shared: landstate.Snapshot,
                 update: Callable[[handoff.Handoff], handoff.Handoff],
                 log: Callable[[str], None]) -> None:
    """Update one task's shared counts and let this pass's publish see the written value."""
    seed = _seed_handoff(db, row, head)

    def write(old: handoff.Handoff | None) -> handoff.Handoff:
        return update(old if old is not None else seed)

    try:
        shared.tasks[row["id"]] = landstate.write_task(root, row["id"], write)
    except Exception as e:
        log(f"{row['id']}: couldn't record its shared land count: {type(e).__name__}: {e}")


def _record_no_verdict(root: Path, db: DB, row, head: str, shared: landstate.Snapshot,
                       cfg: C.Config, log: Callable[[str], None]) -> None:
    """Count one verdict-less lander review at this head in the shared record."""
    def update(record: handoff.Handoff) -> handoff.Handoff:
        no_verdict = dict(record.counts.no_verdict)
        no_verdict[head] = no_verdict.get(head, 0) + 1
        counts = replace(record.counts, no_verdict=no_verdict)
        if no_verdict[head] >= 2:
            state, code = "you", "no_verdict"
            reason, next_step = handoff.describe(
                code, task_id=row["id"], head=head, pr_url=row["pr_url"], trunk=cfg.trunk)
        else:
            state, code = "waits", "waits"
            reason, next_step = _sentence("the lander gave no verdict at this head"), None
        return replace(record, head=head, state=state, code=code, reason=reason,
                       next_step=next_step, link=row["pr_url"], counts=counts,
                       checked_at=_now())

    _share_count(root, db, row, head, shared, update, log)


def _refusal_message(response: subprocess.CompletedProcess) -> str:
    """GitHub's own refusal message, rather than the gh invocation's generic error."""
    try:
        message = json.loads(response.stdout).get("message")
    except (AttributeError, json.JSONDecodeError):
        message = None
    return str(message or (response.stderr or response.stdout).strip() or "GitHub refused the merge")


def _record_refusal(root: Path, db: DB, row, head: str, message: str,
                    shared: landstate.Snapshot, cfg: C.Config, log: Callable[[str], None]) -> None:
    """Count consecutive GitHub refusals of one head across every land instance."""
    def update(record: handoff.Handoff) -> handoff.Handoff:
        previous = record.counts.refused
        passes = int(previous.get("passes", 0)) + 1 if previous and previous.get("head") == head else 1
        refused = {"head": head, "passes": passes, "message": message}
        counts = replace(record.counts, refused=refused)
        if passes >= 2:
            state, code = "you", "refused"
            reason, next_step = handoff.describe(
                code, task_id=row["id"], head=head, pr_url=row["pr_url"], trunk=cfg.trunk,
                message=message, passes=passes)
        else:
            state, code = "waits", "waits"
            reason = _sentence(f"GitHub refused to merge {head[:12]}: {message}")
            next_step = None
        return replace(record, head=head, state=state, code=code, reason=reason,
                       next_step=next_step, link=row["pr_url"], counts=counts,
                       checked_at=_now())

    _share_count(root, db, row, head, shared, update, log)


def handoff_records(db: DB, cfg: C.Config, entries: list[tuple],
                    fetched: dict[str, handoff.Handoff], *, board: str,
                    fixes: Fixes | None = None, read_reviews: bool = True) -> dict[str, handoff.Handoff]:
    """Judge open PRs into shared records, in the same bottom-up order as a land pass.

    This is the reporting counterpart of ``run_pass``: it never changes the board or GitHub.  The
    caller writes the returned records, so a dry run can use exactly the same judgement and wording.
    """
    parents = {}
    for task, _row, pr in entries:
        base = pr.get("baseRefName") or ""
        parents[task.id] = base.removeprefix("factory/") if base.startswith("factory/") else None
    records = dict(fetched)
    judged: dict[str, handoff.Handoff] = {}
    for entry in entries:
        task, row, pr = entry
        pr_head = pr.get("headRefOid") or row["candidate_sha"] or ""
        head = row["candidate_sha"] or pr_head
        link = pr.get("html_url") or row["pr_url"]
        blocked_by = None
        parent = parents.get(task.id)
        seen = set()
        while parent is not None and parent not in seen:
            if records.get(parent) is not None and records[parent].state == "you":
                blocked_by = parent
                break
            seen.add(parent)
            parent = parents.get(parent)
        verdict, why = readiness(row, task, pr, cfg)
        previous = fetched.get(task.id)
        requests = []
        if read_reviews and row["status"] == "changes_requested" and row["land_hold"] is None:
            requests = _review_requests(Path.cwd(), db, task.id, row["pr_url"])
        missing = sum(review["outcome"] == "no_verdict" for review in _reviews_at(db, task.id, head))
        if previous is not None:
            missing = max(missing, previous.counts.no_verdict.get(head, 0))
        refused = previous.counts.refused if previous is not None else None
        if refused is not None and refused.get("head") != head:
            refused = None
        now = _now()
        since = now
        missing_checks = verdict == "waits" and why == "no CI checks on its head yet"
        minutes = 0
        if missing_checks and previous is not None and previous.head == head and (
                previous.code == "no_checks" or
                (previous.code == "waits" and previous.reason == _sentence(why))):
            since = previous.since
            try:
                then = dt.datetime.fromisoformat(since.replace("Z", "+00:00"))
                if then.tzinfo is None:
                    then = then.replace(tzinfo=dt.timezone.utc)
                minutes = max(0, int((dt.datetime.now(dt.timezone.utc) - then).total_seconds() // 60))
            except ValueError:
                since = now

        code = "waits"
        reason = _sentence(why or verdict)
        next_step = None
        if blocked_by is not None:
            code = "blocked"
            reason, next_step = handoff.describe(
                code, task_id=task.id, head=head, pr_url=link, trunk=cfg.trunk,
                blocker=blocked_by)
        elif _fix_running(row, cfg, fixes):
            code = "fixing"
            reason = _sentence(why or row["note"] or "factory land is fixing it")
        elif row["status"] == "failed":
            code = "failed"
            note = (row["note"] or "run failed").splitlines()[0]
            reason, next_step = handoff.describe(
                code, task_id=task.id, head=head, pr_url=link, trunk=cfg.trunk, note=note)
        elif row["status"] in ACTIVE and row["pid"] and not pid_alive(row["pid"]):
            code = "gone"
            reason, next_step = handoff.describe(
                code, task_id=task.id, head=head, pr_url=link, trunk=cfg.trunk, pid=row["pid"])
        elif requests:
            logins = list(dict.fromkeys(
                (review.get("user") or {}).get("login") or "unknown" for review in requests))
            code = "review"
            reason, next_step = handoff.describe(
                code, task_id=task.id, head=head, pr_url=link, trunk=cfg.trunk,
                logins=", ".join(f"@{login}" for login in logins))
        elif missing >= 2:
            code = "no_verdict"
            reason, next_step = handoff.describe(
                code, task_id=task.id, head=head, pr_url=link, trunk=cfg.trunk)
        elif refused is not None:
            if int(refused.get("passes", 0)) >= 2:
                code = "refused"
                reason, next_step = handoff.describe(
                    code, task_id=task.id, head=head, pr_url=link, trunk=cfg.trunk,
                    message=refused.get("message") or "GitHub refused the merge",
                    passes=refused.get("passes", 2))
            else:
                reason = _sentence(
                    f"GitHub refused to merge {head[:12]}: {refused.get('message') or 'GitHub refused the merge'}")
        elif missing_checks and minutes >= 10:
            code = "no_checks"
            if previous is None or previous.code != "no_checks":
                # The catalogue reports whole minutes; retain that same minute-precision clock.
                since = (dt.datetime.fromisoformat(now) -
                         dt.timedelta(minutes=minutes)).isoformat(timespec="seconds")
            reason, next_step = handoff.describe(
                code, task_id=task.id, head=head, pr_url=link, trunk=cfg.trunk, minutes=minutes)
        elif verdict == "human":
            human_code = _human_code(task, why or "")
            reviewed = any(review["outcome"].upper() == "MERGE"
                           for review in _reviews_at(db, task.id, head))
            if human_code in ("risk_high", "protected_path") and not reviewed:
                reason = "the lander reviews it first and a person merges it."
            elif human_code is not None:
                code = human_code
                reason, next_step = handoff.describe(
                    code, task_id=task.id, head=pr_head if code == "pushed" else head,
                    pr_url=link, trunk=cfg.trunk, base=pr.get("baseRefName"),
                    path=(why or "").removeprefix("changes "),
                    blocker=fix_blocker(row, cfg) or "",
                    count=row["land_holds"] if code == "hold_cap" else row["land_fixes"],
                    limit=cfg.land.max_holds if code == "hold_cap" else cfg.land.max_fixes)
        elif verdict == "ready":
            code = "ready"
            reason, next_step = handoff.describe(
                code, task_id=task.id, head=head, pr_url=link, trunk=cfg.trunk)
        record = handoff.Handoff(
            task_id=task.id, head=head, state=handoff.CASES[code], code=code,
            reason=reason, next_step=next_step, link=link,
            blocks=tuple(handoff.stack_above(parents, task.id)), blocked_by=blocked_by,
            since=since, board=board, checked_at=now,
            counts=_board_counts(db, row, head))
        record = handoff.carry(previous, record)
        records[task.id] = record
        judged[task.id] = record
    return judged


def _hold(root: Path, db: DB, task_id: str, url: str, head: str, report: str, cfg: C.Config,
          log: Callable[[str], None]) -> None:
    row = db.task(task_id)
    held = _reviews_at(db, task_id, head)[-1]
    seed = _seed_handoff(db, row, head, exclude_hold=held["id"])

    def update(old: handoff.Handoff | None) -> handoff.Handoff:
        record = handoff.carry(seed, old) if old is not None else seed
        if head in record.counts.holds:
            return record
        counts = replace(record.counts, holds=(*record.counts.holds, head))
        return replace(record, counts=counts)

    try:
        written = landstate.write_task(root, task_id, update)
    except Exception as e:
        log(f"{task_id}: couldn't record its HOLD: {type(e).__name__}: {e}")
        return
    holds = max(row["land_holds"] or 0, len(written.counts.holds))
    if holds <= cfg.land.max_holds:
        note = f"The lander holds it at {head}: `factory run {task_id}` addresses it"
        db.update(task_id, status="changes_requested", land_hold=held["id"], land_holds=holds, note=note)
        _comment(root, url, f"The lander holds this PR at {head}\n\n{_capped(task_id, report)}", log, task_id)
    else:
        note = (f"held {holds} times by the lander: merge it, close it, or "
                f"`factory run {task_id} --force` to rebuild")
        # The capped hold is a human decision, not another rework request for the builder.
        db.update(task_id, status="pr_open", land_hold=None, land_holds=holds, note=note)
        _comment(root, url, note, log, task_id)
    log(f"{task_id}: HOLD at {head[:12]}")


def _merge(root: Path, url: str, method: str, sha: str) -> subprocess.CompletedProcess:
    """GitHub's merge endpoint, pinned to the exact head the lander reviewed."""
    match = PR_NUMBER.search(url or "")
    if not match:
        raise ValueError(f"PR URL has no number: {url}")
    number = match.group(1)
    return subprocess.run(
        ["gh", "api", f"repos/{{owner}}/{{repo}}/pulls/{number}/merge", "-X", "PUT",
         "-f", f"merge_method={method}", "-f", f"sha={sha}"],
        cwd=root, capture_output=True, text=True)


def _record_merge(db: DB, task_id: str, head: str, report: str) -> None:
    run_id = db.start_run(task_id, "land", db.task(task_id)["attempts"], step="merge")
    db.finish_run(run_id, "merged", report, sha=head)


def _patch_id(root: Path, base: str, head: str) -> bytes | None:
    """The stable patch id of one change, or None when git cannot compute it."""
    diff = subprocess.run(["git", "diff", "--binary", "--full-index", base, head],
                          cwd=root, capture_output=True)
    if diff.returncode != 0:
        return None
    patch = subprocess.run(["git", "patch-id", "--stable"], cwd=root, input=diff.stdout, capture_output=True)
    return patch.stdout.strip() if patch.returncode == 0 else None


def _replay_behind(root: Path, home: Path, db: DB, task: contracts.Task, row, cfg: C.Config,
                   trunk_head: str, log: Callable[[str], None]) -> None:
    """Replay one otherwise-ready PR onto the fetched trunk, carrying an unchanged change's MERGE."""
    old = row["candidate_sha"]
    base = row["base_sha"]
    merge = db.conn.execute(
        "SELECT * FROM runs WHERE task_id=? AND role='land' AND step='review' AND outcome='merge' AND sha=? "
        "ORDER BY id DESC LIMIT 1", (task.id, old)).fetchone()
    old_patch = _patch_id(root, base, old) if merge is not None else None
    new = stack.rebase(root, home, task.id, old, base, f"origin/{cfg.trunk}")
    if new is None:
        note = (f"behind {cfg.trunk} and its commits conflict with it: "
                f"factory land fixes it, or factory run {task.id}")
        db.update(task.id, status="conflict", note=note)
        log(f"{task.id}: {note}")
        return

    db.update(task.id, candidate_sha=new, base_sha=trunk_head)
    if merge is not None and old_patch is not None and old_patch == _patch_id(root, trunk_head, new):
        # This is an audit record of the carried decision, not another lander invocation.
        carried = db.start_run(task.id, "land", row["attempts"], step="review")
        db.finish_run(carried, "merge", merge["report"] or "", sha=new)
    _comment(root, row["pr_url"], f"Replayed onto {cfg.trunk} at {trunk_head} by factory land: no conflicts",
             log, task.id)
    log(f"{task.id}: replayed onto {cfg.trunk} at {trunk_head[:12]}; candidate is {new[:12]}")


@dataclass(frozen=True)
class TrunkState:
    """The checks on the trunk's head: green, red, running, or none."""
    state: str
    sha: str
    failed: tuple[str, ...] = ()
    pending: int = 0
    total: int = 0
    failed_links: tuple[tuple[str, str], ...] = ()


def _api_json(root: Path, args: list[str]) -> dict:
    """One gh api response, with failures kept distinct from an empty check list."""
    p = subprocess.run(["gh", *args], cwd=root, capture_output=True, text=True)
    if p.returncode:
        raise PipelineError(f"gh {' '.join(args)} failed: {p.stderr.strip()}")
    try:
        decoder = json.JSONDecoder()
        text = p.stdout.lstrip()
        pages = []
        while text:
            page, end = decoder.raw_decode(text)
            pages.append(page)
            text = text[end:].lstrip()
    except json.JSONDecodeError as e:
        raise PipelineError(f"gh {' '.join(args)} returned invalid JSON: {e}") from e
    if not pages or not all(isinstance(page, dict) for page in pages):
        raise PipelineError(f"gh {' '.join(args)} returned a non-object response")
    value = {}
    for page in pages:                       # --paginate writes one JSON object per page
        for key, item in page.items():
            if isinstance(item, list):
                value.setdefault(key, []).extend(item)
            elif key not in value:
                value[key] = item
    return value


def trunk_state(root: Path, cfg: C.Config) -> TrunkState:
    """Read the newest check run and commit status of each check on origin/TRUNK's head."""
    trunk = cfg.trunk or "main"
    git(root, "fetch", "-q", "origin", trunk)
    sha = git(root, "rev-parse", f"origin/{trunk}")
    base = f"repos/{{owner}}/{{repo}}/commits/{sha}"
    runs = _api_json(root, ["api", "--paginate", f"{base}/check-runs"]).get("check_runs") or []
    statuses = _api_json(root, ["api", "--paginate", f"{base}/status"]).get("statuses") or []

    # Keep the latest attempt within each suite. Independent suites can reuse a job name.
    latest_runs = {}
    for run in runs:
        app_id = (run.get("app") or {}).get("id")
        suite_id = (run.get("check_suite") or {}).get("id")
        latest_runs.setdefault((app_id, suite_id, run.get("name")), run)
    latest_statuses = {}
    for status in statuses:
        latest_statuses.setdefault(status.get("context"), status)

    failed: list[str] = []
    failed_links: list[tuple[str, str]] = []
    pending = 0
    for run in latest_runs.values():
        status = str(run.get("status") or "").lower()
        conclusion = str(run.get("conclusion") or "").lower()
        if status != "completed":
            pending += 1
        elif conclusion not in ("success", "neutral", "skipped"):
            name = str(run.get("name"))
            failed.append(name)
            failed_links.append((name, str(run.get("html_url") or "")))
    for name, status in latest_statuses.items():
        state = str(status.get("state") or "").lower()
        if state in ("failure", "error"):
            failed.append(str(name))
            failed_links.append((str(name), str(status.get("target_url") or "")))
        elif state != "success":
            pending += 1

    total = len(latest_runs) + len(latest_statuses)
    if failed:
        state = "red"
    elif pending:
        state = "running"
    elif total:
        state = "green"
    else:
        state = "none" if cfg.land is None or cfg.land.require_checks else "green"
    return TrunkState(state=state, sha=sha, failed=tuple(failed), pending=pending, total=total,
                      failed_links=tuple(failed_links))


# A watch runs many passes in one process. Log each distinct wait once, but log it again after
# the trunk has changed (including after it has been green in between).
_last_trunk_states: dict[tuple[str, str], TrunkState] = {}


def _green_trunk_head(root: Path, cfg: C.Config, log: Callable[[str], None]) -> str | None:
    state = trunk_state(root, cfg)
    trunk = cfg.trunk or "main"
    key = (str(root.resolve()), trunk)
    if state.state != "green" and _last_trunk_states.get(key) != state:
        if state.state == "red":
            log(f"{trunk} is red at {state.sha} ({', '.join(state.failed)} failed): "
                "factory land merges nothing until it is green")
        elif state.state == "running":
            log(f"{trunk}'s checks are running at {state.sha} ({state.pending} of {state.total} pending): "
                "factory land waits for them")
        else:
            log(f"{trunk} has no checks at {state.sha} yet: factory land waits "
                f"(CI must run on pushes to {trunk})")
    _last_trunk_states[key] = state
    return state.sha if state.state == "green" else None


def run_pass(db: DB, root: Path, home: Path, cfg: C.Config, entries: list[tuple], *,
             refresh: Callable[[], None], model: str | None = None, no_sandbox: bool = False,
             log: Callable[[str], None] = event, reasons: dict[str, str] | None = None,
             shared: landstate.Snapshot | None = None) -> PassResult:
    """Judge a snapshot of open PRs in plan order and land those whose decisions permit it.

    The snapshot matters for stacks: after a bottom PR merges, refresh restacks the top PR, which is
    considered afresh on the next pass rather than unexpectedly reviewed twice in this one.
    """
    result = PassResult()
    reasons = reasons if reasons is not None else {}
    trunk_head = _green_trunk_head(root, cfg, log)
    if trunk_head is None:
        return result
    replayed = False
    for task, row, pr in entries:
        head = row["candidate_sha"]
        if row["status"] == "changes_requested" and row["land_hold"] is not None:
            held = db.conn.execute("SELECT sha FROM runs WHERE id=? AND task_id=? AND role='land' AND outcome='hold'",
                                   (row["land_hold"], task.id)).fetchone()
            if held is not None and held["sha"] != head:
                # A new candidate addresses the old head's hold; judge this head afresh below.
                db.update(task.id, status="pr_open", land_hold=None)
                row = db.task(task.id)
        if row["status"] == "changes_requested" and row["land_hold"] is None:
            _reason(reasons, task.id, "review",
                    row["note"] or "a reviewer requested changes", log)
            continue
        kind, why = readiness(row, task, pr, cfg)
        human_only = _human_review(task, kind, why)
        prior = _reviews_at(db, task.id, head) if head else []
        latest = prior[-1] if prior else None
        on_trunk = pr.get("baseRefName") == cfg.trunk and pr.get("baseRefName") != cfg.land.release

        # A MERGE decision survives a GitHub refusal. Other readiness conditions still apply, but a
        # later green pass goes straight to the merge endpoint without paying for another review.
        if latest and latest["outcome"] == "merge" and kind == "ready" and on_trunk:
            if not _passing_gates_at_head(db, task.id, head):
                merge_base = git(root, "merge-base", _trunk_ref(root, cfg.trunk), head)
                log(f"{task.id}: running gates at {head[:12]} against {merge_base[:12]}")
                if not _run_gates(root, home, db, task, head, cfg, merge_base, no_sandbox):
                    held = _reviews_at(db, task.id, head)[-1]
                    _hold(root, db, task.id, row["pr_url"], head, held["report"] or "", cfg, log)
                    continue
            review = lander.Review("MERGE", latest["report"] or "", None)
        elif latest and latest["outcome"] == "hold":
            _reason(reasons, task.id, "holds", f"the lander holds {head[:12]}", log)
            continue
        elif kind not in ("ready", "human") or (kind == "human" and not human_only):
            if kind == "waits" and why == f"behind {cfg.trunk}" and not replayed:
                replayed = True
                _replay_behind(root, home, db, task, row, cfg, trunk_head, log)
            else:
                _reason(reasons, task.id, kind, why, log)
            continue
        elif latest and latest["outcome"] == "merge":
            # A human-only PR with an old MERGE verdict gets no merge and no duplicate comment.
            _reason(reasons, task.id, kind, why, log)
            continue
        else:
            missing = sum(r["outcome"] == "no_verdict" for r in prior)
            previous = shared.tasks.get(task.id) if shared is not None else None
            if previous is not None:
                missing = max(missing, previous.counts.no_verdict.get(head, 0))
            if missing >= 2:
                _reason(reasons, task.id, "waits", "the lander gave no verdict twice at this head", log)
                continue
            log(f"{task.id}: reviewing {head[:12]}" + (" (retry without a verdict)" if missing else ""))
            merge_base = git(root, "merge-base", _trunk_ref(root, cfg.trunk), head)
            if not _passing_gates_at_head(db, task.id, head):
                log(f"{task.id}: running gates at {head[:12]} against {merge_base[:12]}")
                if not _run_gates(root, home, db, task, head, cfg, merge_base, no_sandbox):
                    held = _reviews_at(db, task.id, head)[-1]
                    _hold(root, db, task.id, row["pr_url"], head, held["report"] or "", cfg, log)
                    continue
            review = _review(root, home, db, task, row, pr, head, cfg, merge_base, model, log)

        if review.decision == "HOLD":
            # Reused HOLDs returned above: this is a newly made decision, so comment exactly once.
            _hold(root, db, task.id, row["pr_url"], head, review.report, cfg, log)
            continue
        if review.decision != "MERGE":
            if shared is not None:
                _record_no_verdict(root, db, row, head, shared, cfg, log)
            _reason(reasons, task.id, "waits", "the lander gave no verdict at this head", log)
            continue
        if human_only:
            _comment(root, row["pr_url"],
                     f"factory land won't merge this PR ({why}): a human merges it\n\n"
                     f"{_capped(task.id, review.report)}", log, task.id)
            log(f"{task.id}: human-only at {head[:12]} ({why})")
            continue
        # This guard is independent of readiness: no caller or stale snapshot can merge off the trunk,
        # and land.release is never a factory-land destination even if it is configured as the trunk.
        if not on_trunk or cfg.trunk == cfg.land.release:
            _reason(reasons, task.id, "human", f"targets {pr.get('baseRefName')}, not {cfg.trunk}", log)
            continue

        current = _green_trunk_head(root, cfg, log)
        if current is None:
            return result
        if current != trunk_head:
            log(f"{cfg.trunk} moved from {trunk_head[:12]} to {current[:12]}, deferring to the next pass")
            return result
        log(f"{task.id}: merging {head[:12]} with {cfg.land.method}")
        response = _merge(root, row["pr_url"], cfg.land.method, head)
        if response.returncode != 0:
            message = _refusal_message(response)
            if shared is not None:
                _record_refusal(root, db, row, head, message, shared, cfg, log)
            log(f"{task.id}: GitHub refused the merge: {message}")
            result.refused = True
            continue
        _comment(root, row["pr_url"],
                 f"Landed on {cfg.trunk} by factory land at {head}\n\n{_capped(task.id, review.report)}",
                 log, task.id)
        _record_merge(db, task.id, head, review.report)
        db.update(task.id, note=None)
        result.merged.append(task.id)
        log(f"{task.id}: landed on {cfg.trunk}; refreshing and restacking")
        refresh()
        trunk_head = _green_trunk_head(root, cfg, log)
        if trunk_head is None:
            return result
    return result
