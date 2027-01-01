"""A read-only model of the stored board, shared by its terminal and web presentations."""

from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass
from pathlib import Path

from . import claims, handoff, landstate, observe
from .db import ACTIVE, DB, pid_alive

DONE = ("merged", "abandoned")
STEP = re.compile(r"(\S+)#(\d+) step (\d+)/(\d+)")
TOOL = re.compile(r"([a-zA-Z_]\w*)\((.*)\)\s*$")


@dataclass(frozen=True)
class Light:
    state: str
    words: str
    detail: str
    since: str | None


@dataclass(frozen=True)
class Need:
    key: str
    state: str
    title: str
    reason: str
    full: str
    next_step: str
    command: str
    since: str | None
    url: str | None
    blocks: tuple[str, ...]


@dataclass(frozen=True)
class Running:
    id: str
    goal: str
    words: str
    used: int | None
    limit: int | None
    started: str | None
    quiet: int | None
    cost: float | None
    activity: str
    where: str | None


@dataclass(frozen=True)
class Landing:
    id: str
    url: str | None
    number: str | None
    after: str | None
    reason: str


@dataclass(frozen=True)
class Plan:
    name: str
    path: str
    cells: tuple[tuple[str, str], ...]
    merged: int
    cost: float


@dataclass(frozen=True)
class Board:
    worker: Light
    landing_light: Light | None
    spent: float
    budget: float | None
    needs: list[Need]
    running: list[Running]
    landing: list[Landing]
    next: list[str]
    plans: list[Plan]
    finished: list[str]


def _time(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    try:
        moment = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return moment.replace(tzinfo=dt.timezone.utc) if moment.tzinfo is None else moment.astimezone(dt.timezone.utc)


def _elapsed(now: dt.datetime, value: str | None) -> float | None:
    moment = _time(value)
    if moment is None:
        return None
    current = now.replace(tzinfo=dt.timezone.utc) if now.tzinfo is None else now.astimezone(dt.timezone.utc)
    return (current - moment).total_seconds()


def _timestamp_key(value: str | None) -> float:
    moment = _time(value)
    return moment.timestamp() if moment is not None else float("-inf")


def _worker(home: Path) -> tuple[Light, float | None]:
    try:
        data = json.loads((home / "worker.json").read_text(encoding="utf-8"))
        pid = int(data["pid"])
        started = str(data["started_at"])
        budget = float(data["budget"])
        state = str(data["state"])
        detail = str(data["detail"])
    except (OSError, ValueError, TypeError, KeyError, OverflowError, json.JSONDecodeError):
        return Light("off", "Worker off", "", None), None
    description = " · ".join(part for part in (state, detail) if part)
    if not pid_alive(pid):
        return Light("bad", "Worker stopped working", description, started), budget
    return Light("on", "Worker running", description, started), budget


def _instance_detail(instance: handoff.Instance, now: dt.datetime, live: bool) -> str:
    trunk = " ".join(part for part in (instance.trunk, instance.trunk_state) if part)
    if live:
        age = _elapsed(now, instance.checked_at)
        last_pass = observe.human_secs(max(0, age)) if age is not None else "-"
        state = f"{'watching' if instance.watching else 'running'}, last pass {last_pass} ago"
    elif instance.stopped_at or instance.stop_reason:
        stopped = f" at {instance.stopped_at}" if instance.stopped_at else ""
        reason = f": {instance.stop_reason}" if instance.stop_reason else ""
        state = f"stopped{stopped}{reason}"
    else:
        age = _elapsed(now, instance.checked_at)
        last_pass = observe.human_secs(max(0, age)) if age is not None else "-"
        state = f"not running, last pass {last_pass} ago"
    return f"{instance.host}: {state}" + (f" · {trunk}" if trunk else "")


def _landing_light(instances: list[handoff.Instance], now: dt.datetime) -> Light:
    live = [instance for instance in instances if handoff.running(instance, now)]
    current = max(live or instances, key=lambda instance: _timestamp_key(instance.checked_at), default=None)
    detail = " · ".join(_instance_detail(instance, now, instance in live) for instance in instances)
    if live:
        return Light("on", "Landing on", detail, current.started_at)
    stopped = [instance for instance in instances
               if instance.stop_reason and instance.stop_reason != "stopped"]
    if stopped:
        newest = max(stopped, key=lambda instance: _timestamp_key(instance.stopped_at or instance.checked_at))
        return Light("bad", "Landing stopped", detail, newest.stopped_at or newest.checked_at)
    return Light("off", "Landing off", detail, current.checked_at if current else None)


def sentence(text: object) -> tuple[str, str]:
    """Return a short, human reason and the recorded text when shortening omitted information."""
    recorded = str(text or "")
    lines = recorded.splitlines()
    first = next((index for index, line in enumerate(lines) if line.strip()), None)
    if first is None:
        return "No reason was recorded.", ""
    line = lines[first].strip()
    line = re.sub(r"^error:\s*", "", line, flags=re.IGNORECASE)
    line = re.sub(r"^[A-Za-z_][\w.]*(?:Error|Exception):\s*", "", line)

    push = re.match(r"^git\s+push\b", line)
    markers = list(re.finditer(r"(?:fatal|error):\s*", line, flags=re.IGNORECASE))
    special = bool(push and markers and line[markers[-1].end():].strip())
    if special:
        reason = f"git push failed: {line[markers[-1].end():].strip()}"
    else:
        reason = line.rstrip()
        if reason.endswith(":"):
            reason = reason[:-1].rstrip()
        word = reason.split(None, 1)[0] if reason else ""
        if re.fullmatch(r"[a-z]+", word) and word not in {"git", "gh", "factory", "uv"}:
            reason = word[0].upper() + word[1:] + reason[len(word):]

    shortened = len(reason) > 200
    if shortened:
        cut = reason[:200]
        if not reason[200:201].isspace():
            cut = cut.rsplit(None, 1)[0] if re.search(r"\s", cut) else cut
        reason = cut.rstrip() + "…"
    omitted_rest = any(line.strip() for line in lines[first + 1:])
    full = recorded if special or shortened or omitted_rest else ""
    return reason, full


def _argument(arguments: str, name: str) -> str:
    match = re.search(rf"(?:^|,\s*){re.escape(name)}=(.*?)(?=,\s*[A-Za-z_]\w*=|$)", arguments)
    if not match:
        return ""
    value = match.group(1).strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        value = value[1:-1]
    return value


def activity(text: object) -> str:
    """Turn the last recorded tool call into the action the agent is performing."""
    recorded = str(text or "").strip()
    if not recorded or re.match(r"^\[stage\]", recorded, flags=re.IGNORECASE):
        return ""
    if "←" in recorded:
        return "Thinking"
    if "→" not in recorded:
        return ""
    match = TOOL.search(recorded.split("→", 1)[1].strip())
    if not match:
        return ""
    name, arguments = match.groups()
    value = _argument(arguments, "path" if name not in ("grep", "run") else
                      "pattern" if name == "grep" else "command")
    words = {
        "read_file": f"Reading {value}",
        "list_dir": f"Listing {value}",
        "grep": f"Searching for {value}",
        "git_diff": "Reading the diff",
        "write_file": f"Editing {value}",
        "edit_file": f"Editing {value}",
        "run": f"Running {value}",
    }
    return words.get(name, name.replace("_", " "))


def _capitalise(text: str) -> str:
    return text[:1].upper() + text[1:]


def _pr_number(url: str | None) -> str | None:
    match = re.search(r"/pull/(\d+)(?:[/?#]|$)", url or "") or re.search(r"/(\d+)/?$", url or "")
    return match.group(1) if match else None


def _failed_gate(report: str) -> str | None:
    for line in report.splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) >= 2 and cells[1].upper() in ("FAIL", "FAILED"):
            return cells[0]
    return None


def outcome(run) -> str:
    """Describe one recorded run outcome without exposing pipeline vocabulary."""
    role = run["role"]
    step = run["step"]
    result = str(run["outcome"] or "")
    report = str(run["report"] or "")
    match = re.match(r"^(.*?)\s*\(([^)]*)\)\s*$", result)
    base, bracket = (match.group(1), match.group(2)) if match else (result, "")

    if base == "committed":
        words = "Wrote the tests" if role == "test" else "Committed"
    elif base == "opened" and role == "pr":
        words = f"Opened #{_pr_number(report) or 'N'}"
    elif base == "merge" and role == "land":
        words = "Cleared to land"
    elif base == "hold" and role == "land":
        words = "Held"
    elif base == "fail" and step == "gates":
        gate = _failed_gate(report)
        words = f"{_capitalise(gate.replace('_', ' '))} failed" if gate else "Gates failed"
    elif base == "error":
        words = sentence(report)[0]
    else:
        words = {
            "no-changes": "Changed nothing",
            "not-red": "The tests already passed",
            "fixture-check-failed": "A fixture check failed",
            "out-of-scope": "Wrote outside the tests",
            "unfinished": "Ran out of steps",
            "corrected": "Corrected the tests",
            "kept": "Kept the tests",
            "stopped": "Stopped",
            "APPROVE": "Approved",
            "CHANGES": "Asked for changes",
            "pass": "Passed",
            "report": "Wrote the summary",
        }.get(base, _capitalise(base.replace("-", " ").replace("_", " ")))
    if bracket:
        words += ", " + ("at its step limit" if bracket == "step limit" else bracket)
    return words


def _step_words(role: str, step: str | None) -> str:
    if role == "land":
        return "Reviewing to land"
    name = step or role
    words = {
        "plan": "Planning",
        "test": "Writing tests",
        "build": "Building",
        "fixer": "Fixing",
        "fix": "Fixing",
        "resolve": "Resolving conflicts",
        "review": "Reviewing",
        "gates": "Running the gates",
        "security": "Checking security",
        "verify": "Verifying",
        "pr": "Opening the pull request",
        "fix-review": "Reviewing the fix",
    }
    return words.get(name, _capitalise(name.replace("-", " ")))


def _status_words(status: str) -> str:
    return {"planning": "Planning", "building": "Building", "reviewing": "Reviewing",
            "verifying": "Verifying"}.get(status, _capitalise(status.replace("_", " ")))


def _live_claim(row, now: dt.datetime) -> dict | None:
    if row["status"] != "queued" or not row["claim"]:
        return None
    try:
        block = json.loads(row["claim"])
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(block, dict):
        return None
    age = _elapsed(now, str(block.get("heartbeat") or block.get("since") or ""))
    return block if age is not None and age <= claims.TTL else None


def _last_run_end(db: DB, task_id: str) -> str | None:
    runs = db.runs(task_id)
    return runs[-1]["ended_at"] if runs else None


def _record_command(record: handoff.Handoff) -> str:
    match = re.search(r"`(factory [^`]+)`", record.next_step or "")
    return match.group(1) if match else ""


def _local_need(db: DB, row, state: str, since: str | None) -> Need:
    task_id = row["id"]
    status = row["status"]
    if state == "gone":
        reason, full = "Its process ended without a result", ""
        next_step = f"Run `factory status --refresh`, then `factory run {task_id}`."
        command = "factory status --refresh"
    elif status == "conflict":
        reason, full = f"Conflicts with {row['base_ref'] or 'its base'}", ""
        next_step = f"Run `factory run {task_id}` to resolve the conflict."
        command = f"factory run {task_id}"
    else:
        reason, full = sentence(row["note"])
        next_step = {
            "failed": f"Read `factory show {task_id}`, then run `factory run {task_id}`.",
            "ci_failed": f"Run `factory run {task_id}` to fix its failing checks.",
            "changes_requested": f"Run `factory run {task_id}` to address the review.",
        }.get(status, "")
        command = f"factory run {task_id}"
    return Need(task_id, state, db.contract(task_id).goal, reason, full, next_step, command,
                since, row["pr_url"], ())


def _record_need(db: DB, row, record: handoff.Handoff) -> Need:
    return Need(row["id"], record.state, db.contract(row["id"]).goal, record.reason, "",
                record.next_step or "", _record_command(record), record.since,
                row["pr_url"] or record.link, tuple(record.blocks))


def _unmanaged_pr_need(db: DB, row, since: str | None) -> Need:
    number = _pr_number(row["pr_url"])
    if row["stacked_on"]:
        next_step = (f"Review pull request #{number}; merge it after {row['stacked_on']}." if number else
                     f"Review the pull request; merge it after {row['stacked_on']}.")
    else:
        next_step = (f"Review and merge pull request #{number}." if number else
                     "Review and merge the pull request.")
    return Need(row["id"], row["status"], db.contract(row["id"]).goal,
                "Every gate passed. Merging is your approval.", "", next_step, "", since,
                row["pr_url"], ())


def _repository_needs(cases, instances: list[handoff.Instance], open_prs: int,
                      now: dt.datetime) -> list[Need]:
    needs = []
    live = [instance for instance in instances if handoff.running(instance, now)]
    current = max(live, key=lambda instance: _timestamp_key(instance.checked_at), default=None)
    for code, reason, next_step in cases:
        if code not in ("trunk_red", "trunk_no_checks"):
            continue
        title = "The trunk is red" if code == "trunk_red" else "The trunk has no checks"
        url = next((url for _name, url in (current.trunk_failed if current else ()) if url), None)
        needs.append(Need("trunk", "bad", title, reason, "", next_step or "", "",
                          (current.trunk_since or current.checked_at) if current else None, url, ()))

    stopped = [instance for instance in instances
               if (instance.stop_reason and instance.stop_reason != "stopped" and instance.stopped_at and
                   (_elapsed(now, instance.stopped_at) or 0) <= 24 * 3600)]
    if not live and (stopped or open_prs):
        if stopped:
            newest = max(stopped, key=lambda instance: _timestamp_key(instance.stopped_at))
            reason, full = sentence(newest.stop_reason)
            _recorded_reason, next_step = handoff.describe(
                "land_stopped", host=newest.host, stopped_at=newest.stopped_at,
                stop_reason=newest.stop_reason)
            needs.append(Need("landing", "bad", "Landing stopped", reason, newest.stop_reason or full,
                              next_step or "", "factory land --watch", newest.stopped_at, None, ()))
        else:
            _code, reason, next_step = next(case for case in cases if case[0] == "land_not_running")
            needs.append(Need("landing", "off", "Landing off", reason, "", next_step or "",
                              "factory land --watch", None, None, ()))
    return needs


def _blocked_by(record: handoff.Handoff) -> str | None:
    if record.blocked_by:
        return record.blocked_by
    if record.code == "blocked":
        match = re.match(r"Stacked on ([^,]+), which needs you\.", record.reason)
        return match.group(1) if match else None
    return None


def load(db: DB, home: Path, land: bool, now: dt.datetime) -> Board:
    """Project the database and worker.json into one board, without commands or writes."""
    # sync inserts contracts in plan order; rowid keeps that order for dependency-order ties.
    rows = db.conn.execute("SELECT * FROM tasks ORDER BY rowid").fetchall()
    groups = observe.plan_groups(db, rows)
    ordered = [row for _name, group in groups for row in group]
    snapshot, _fetched_at = landstate.cached(db) if land else (landstate.Snapshot(), None)
    records = landstate.current(db, snapshot) if land else {}
    instances = list(snapshot.instances.values())
    worker, budget = _worker(home)
    landing_light = _landing_light(instances, now) if land else None

    needs = []
    if land:
        open_prs = sum(row["status"] == "pr_open" for row in rows)
        cases = handoff.board_cases(instances, open_prs, now)
        needs.extend(_repository_needs(cases, instances, open_prs, now))

    task_needs = []
    landing = []
    for row in rows:
        task_id = row["id"]
        record = records.get(task_id)
        gone = row["status"] in ACTIVE and not pid_alive(row["pid"])
        last_end = _last_run_end(db, task_id)
        since = record.since if record is not None else last_end
        if land and record is not None and row["pr_url"] and record.state == "you" and not gone:
            need = _record_need(db, row, record)
        elif gone:
            need = _local_need(db, row, "gone", since)
        elif (row["status"] in ("failed", "conflict", "ci_failed", "changes_requested") and
              not (record is not None and record.state == "fixing")):
            need = _local_need(db, row, row["status"], since)
        elif not land and row["status"] == "pr_open":
            need = _unmanaged_pr_need(db, row, since)
        else:
            need = None
        if need is not None:
            task_needs.append(need)

        if (land and record is not None and row["pr_url"] and
                record.state in ("blocked", "fixing", "waits", "ready")):
            landing.append(Landing(task_id, row["pr_url"] or record.link, _pr_number(row["pr_url"] or record.link),
                                   _blocked_by(record) or row["stacked_on"], record.reason))

    task_needs.sort(key=lambda need: (need.since is None, _timestamp_key(need.since), need.key))
    needs.extend(task_needs)

    running = []
    for row in ordered:
        claim = _live_claim(row, now)
        if claim is not None:
            started = str(claim.get("since") or "") or None
            heartbeat = str(claim.get("heartbeat") or claim.get("since") or "") or None
            quiet = _elapsed(now, heartbeat)
            kind = str(claim.get("kind") or "build")
            running.append(Running(row["id"], db.contract(row["id"]).goal, _step_words(kind, kind), None, None,
                                   started, int(max(0, quiet)) if quiet is not None else None,
                                   row["cost_usd"], "", str(claim.get("host") or "another board")))
            continue
        if row["status"] not in ACTIVE or not pid_alive(row["pid"]):
            continue
        unfinished = next((run for run in reversed(db.runs(row["id"])) if run["outcome"] is None), None)
        if unfinished is None:
            words = _status_words(row["status"])
        else:
            words = _step_words(unfinished["role"], unfinished["step"])
        match = STEP.search(row["progress"] or "")
        used, limit = (int(match.group(3)), int(match.group(4))) if match else (None, None)
        quiet = _elapsed(now, row["heartbeat_at"])
        started = row["started_at"] or (unfinished["started_at"] if unfinished is not None else None)
        running.append(Running(row["id"], db.contract(row["id"]).goal, words, used, limit, started,
                               int(max(0, quiet)) if quiet is not None else None, row["cost_usd"],
                               activity(row["activity"]), None))

    next_ = [row["id"] for row in ordered
             if row["status"] == "queued" and _live_claim(row, now) is None and db.ready(row["id"])]
    plans = []
    finished = []
    for name, group in groups:
        if all(row["status"] in DONE for row in group):
            finished.append(name)
            continue
        plans.append(Plan(name, group[0]["plan"], tuple((row["id"], row["status"]) for row in group),
                          sum(row["status"] == "merged" for row in group),
                          sum(row["cost_usd"] or 0 for row in group)))
    return Board(worker, landing_light, db.spent_today(), budget, needs, running, landing, next_, plans, finished)
