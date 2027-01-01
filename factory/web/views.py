"""Server-rendered pages for the local factory web interface."""

from __future__ import annotations

import datetime as dt
import html
import importlib.metadata
import json
import math
import os
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from .. import board as board_model
from .. import handoff, landstate, observe, scheduler
from ..config import Config, ConfigError
from ..db import ACTIVE, DB, pid_alive, seconds_since
from ..log import log_path
from . import jobs

DONE = ("merged", "abandoned")
ATTENTION = ("pr_open", "conflict", "ci_failed", "changes_requested")


@dataclass(frozen=True)
class Status:
    word: str
    css: str
    kind: str


STATUSES = {
    "merged": Status("Merged", "s-merged", "merged"),
    "pr_open": Status("PR open", "s-pr", "pr_open"),
    "conflict": Status("Conflict", "s-attn", "conflict"),
    "ci_failed": Status("CI failing", "s-attn", "ci_failed"),
    "changes_requested": Status("Changes requested", "s-attn", "changes_requested"),
    "planning": Status("Planning", "s-live", "running"),
    "building": Status("Building", "s-live", "running"),
    "reviewing": Status("Reviewing", "s-live", "running"),
    "verifying": Status("Verifying", "s-live", "running"),
    "failed": Status("Failed", "s-failed", "failed"),
    "abandoned": Status("On hold", "s-held", "abandoned"),
}
GONE = Status("Process gone", "s-failed", "gone")
READY = Status("Ready", "s-ready", "ready")
WAITING = Status("Waiting", "s-waiting", "waiting")
COUNT_ORDER = ("pr_open", "conflict", "ci_failed", "changes_requested", "running", "failed", "gone",
               "ready", "waiting", "abandoned")
COUNT_WORDS = {
    "pr_open": "PR open",
    "conflict": "conflict",
    "ci_failed": "CI failing",
    "changes_requested": "changes requested",
    "running": "running",
    "failed": "failed",
    "gone": "process gone",
    "ready": "ready",
    "waiting": "waiting",
    "abandoned": "on hold",
}
NEEDS_ORDER = {"gone": 0, "failed": 1, "conflict": 2, "ci_failed": 3, "changes_requested": 4, "pr_open": 5}
STEP = re.compile(r"(\S+)#(\d+) step (\d+)/(\d+)")
LOG_LINE = re.compile(r"(\d\d:\d\d:\d\d) (\[[^]]*\])? ?(.*)")
GOOD_OUTCOMES = {"done", "committed", "APPROVE", "pass", "verified", "opened"}
BAD_OUTCOMES = {"error", "fail", "CHANGES", "stopped"}


def esc(value) -> str:
    """Escape every value that comes from the board, config, request or filesystem."""
    return html.escape(str(value), quote=True)


def safe_url(url: str | None) -> str | None:
    """Only web URLs may become links; everything else is inert text or omitted."""
    return url if url and url.startswith(("https://", "http://")) else None


def _plan_href(plan_links: dict[str, str], plan: str, task_id: str | None = None) -> str | None:
    href = plan_links.get(plan)
    if href is not None and task_id is not None:
        href += f"#task-{quote(task_id, safe='')}"
    return href


def action_form(action: str, token: str, next_: str, label: str, title: str,
                target: str | None = None, btn: str = "btn") -> str:
    target_field = (f'<input type="hidden" name="target" value="{esc(target)}">'
                    if target is not None else "")
    return f"""<form class="inline" method="post" action="/actions/{esc(action)}">
  <input type="hidden" name="token" value="{esc(token)}">{target_field}<input type="hidden" name="next" value="{esc(next_)}">
  <button class="{esc(btn)}" title="{esc(title)}">{esc(label)}</button>
</form>"""


def confirm_link(action: str, target: str, label: str, title: str, btn: str = "btn-danger") -> str:
    href = f"/confirm?action={quote(action, safe='')}&target={quote(target, safe='')}"
    return (f'<a class="btn {esc(btn)}" title="{esc(title)}" href="{esc(href)}">'
            f'{esc(label)}</a>')


def _run_again(task_id: str) -> str:
    href = f"/run?task={quote(task_id, safe='')}"
    return f'<a class="btn btn-primary" href="{esc(href)}">Run again</a>'


def notice(job: jobs.Job | None) -> str:
    if job is None:
        return ""
    outcome = job.outcome
    if job.notice:
        wording, class_ = job.notice, "notice-ok"
    elif outcome == "done":
        wording, class_ = f"Done: {job.command}", "notice-ok"
    elif outcome == "running":
        wording, class_ = f"Still running: {job.command}", "notice-ok"
    else:
        wording, class_ = f"Failed: {job.command}", "notice-bad"
    output = job.output(1)
    last_line = output[-1] if output else ""
    return f"""<div class="notice {class_}" role="status">
  <span>{esc(wording)}</span>
  <span class="mono">{esc(last_line)}</span>
  <a href="/activity#job-{esc(job.id)}">View job</a>
</div>
"""


def status(db: DB, row) -> Status:
    if observe.liveness(row) == "DEAD":
        return GONE
    if row["status"] == "queued":
        return READY if db.ready(row["id"]) else WAITING
    return STATUSES.get(row["status"], Status(str(row["status"]), "s-waiting", str(row["status"])))


def status_html(info: Status) -> str:
    return f'<span class="status {info.css}"><i class="mark"></i>{esc(info.word)}</span>'


def _cost(row) -> str:
    return f"${row['cost_usd']:.2f}" if row["cost_usd"] is not None else ""


def _plan_cost(rows) -> str:
    if not any(row["cost_usd"] is not None for row in rows):
        return ""
    return f"${sum(row['cost_usd'] or 0 for row in rows):.2f}"


def _goal(db: DB, row) -> str:
    return db.contract(row["id"]).goal


def _pr_number(url: str | None) -> str | None:
    match = re.search(r"(\d+)/?$", url or "")
    return match.group(1) if match else None


def _needs_next(db: DB, row, info: Status) -> tuple[str, str]:
    kind = info.kind
    if kind == "gone":
        return "Its process is gone. Check GitHub to mark it failed.", observe.detail(db, row)
    if kind == "failed":
        return "Read why it failed, then run it again.", observe.failing_summary(row["note"])
    if kind == "conflict":
        return "Run it again to resolve the conflict with its base.", observe.failing_summary(row["note"])
    if kind == "ci_failed":
        return ("Run it again to fix the failing checks on its pull request.",
                observe.failing_summary(row["note"]))
    if kind == "changes_requested":
        return "Run it again to address the review.", observe.failing_summary(row["note"])
    number = _pr_number(row["pr_url"])
    if row["stacked_on"]:
        first = (f"Review pull request #{number}; merge it after {row['stacked_on']}." if number else
                 f"Review the pull request; merge it after {row['stacked_on']}.")
    else:
        first = f"Review and merge pull request #{number}." if number else "Review and merge the pull request."
    return first, "Every gate passed. Merging is your approval."


def _needs_actions(row, info: Status, token: str) -> list[str]:
    actions = []
    if info.kind in ("failed", "conflict", "ci_failed", "changes_requested"):
        actions.append(_run_again(row["id"]))
    if info.kind == "gone":
        actions.append(action_form("status", token, "/", "Check GitHub", "factory status --refresh"))
    elif info.kind == "failed":
        command = f'factory abandon {row["id"]} --note "put on hold from factory web"'
        actions.append(action_form("abandon", token, "/", "Put on hold", command, row["id"]))
    return actions


def _pr_action(row) -> str:
    url = safe_url(row["pr_url"])
    return f'<a class="btn" href="{esc(url)}">Open pull request</a>' if url else ""


def _needs_row(db: DB, row, info: Status, token: str) -> str:
    next_step, why = _needs_next(db, row, info)
    actions = _needs_actions(row, info, token)
    actions.append(_pr_action(row))
    action = "".join(actions)
    return f"""<li class="row">
  {status_html(info)}
  <a class="id" href="/tasks/{quote(row['id'], safe='')}">{esc(row['id'])}</a>
  <div class="what">
    <div class="next">{esc(next_step)}</div>
    <div class="why">{esc(why)}</div>
  </div>
  <div class="end"><div class="acts">{action}</div></div>
</li>"""


def _land_seconds(value: str | None, now: dt.datetime) -> float | None:
    if not value:
        return None
    try:
        stamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=dt.timezone.utc)
        return max(0, (now - stamp).total_seconds())
    except (TypeError, ValueError):
        return None


def _record_rerun(record: handoff.Handoff) -> bool:
    """Only the exact task's factory-run next step earns the existing Run again link."""
    command = rf"factory run {re.escape(record.task_id)}(?![\w-])"
    return bool(record.next_step and re.search(command, record.next_step))


def _land_needs_row(db: DB, row, info: Status, record: handoff.Handoff,
                    token: str, now: dt.datetime) -> str:
    next_step = record.next_step or _needs_next(db, row, info)[0]
    actions = _needs_actions(row, info, token)
    if _record_rerun(record) and info.kind not in ("failed", "conflict", "ci_failed", "changes_requested"):
        actions.insert(0, _run_again(row["id"]))
    actions.append(_pr_action(row))
    blocks = (f'<div class="why land-blocks">Blocks {esc(", ".join(record.blocks))}</div>'
              if record.blocks else "")
    needed_for = observe.human_secs(_land_seconds(record.since, now))
    return f"""<li class="row">
  {status_html(info)}
  <a class="id" href="/tasks/{quote(row['id'], safe='')}">{esc(row['id'])}</a>
  <div class="what">
    <div class="next">{html.escape(str(next_step), quote=False)}</div>
    <div class="why">{esc(record.reason)}</div>
    <div class="why land-since">needs you for {esc(needed_for)}</div>
    {blocks}
  </div>
  <div class="end"><div class="acts">{''.join(actions)}</div></div>
</li>"""


def _land_case_row(case: tuple[str, str, str], instances: list[handoff.Instance],
                   now: dt.datetime) -> str:
    code, reason, next_step = case
    titles = {
        "trunk_red": "The trunk is red",
        "trunk_no_checks": "The trunk has no checks",
        "land_stopped": "A land instance stopped",
        "land_not_running": "No land is running",
    }
    checks = []
    if code == "trunk_red":
        instance = _trunk_instance(instances, now)
        for name, url in instance.trunk_failed if instance else ():
            link = safe_url(url)
            checks.append(f'<a href="{esc(link)}">{esc(name)}</a>' if link else esc(name))
    checks_html = f'<div class="why land-checks">Failed checks: {", ".join(checks)}</div>' if checks else ""
    return f"""<li class="row">
  <div class="what">
    <div class="next">{esc(titles.get(code, code.replace('_', ' ')))}</div>
    <div class="why">{esc(reason)}</div>
    <div class="why">{esc(next_step or '')}</div>
    {checks_html}
  </div>
</li>"""


def _blocked_by(record: handoff.Handoff) -> str | None:
    if record.blocked_by:
        return record.blocked_by
    if record.code == "blocked":
        match = re.match(r"Stacked on ([^,]+), which needs you\.", record.reason)
        if match:
            return match.group(1)
    return None


def _landing_row(db: DB, row, info: Status, record: handoff.Handoff | None) -> str:
    if record is None:
        next_step = "factory land hasn't judged this head yet"
        reason = ""
    else:
        blocker = _blocked_by(record)
        next_step = (f'Blocked by <a href="/tasks/{quote(blocker, safe="")}">{esc(blocker)}</a>'
                     if blocker else esc(record.reason))
        reason = record.reason if blocker else ""
    reason_html = f'<div class="why">{esc(reason)}</div>' if reason else ""
    return f"""<li class="row">
  {status_html(info)}
  <a class="id" href="/tasks/{quote(row['id'], safe='')}">{esc(row['id'])}</a>
  <div class="what"><div class="next">{next_step}</div>{reason_html}</div>
  <div class="end"><div class="acts">{_pr_action(row)}</div></div>
</li>"""


def _trunk_instance(instances: list[handoff.Instance], now: dt.datetime) -> handoff.Instance | None:
    if not instances:
        return None
    live = [instance for instance in instances if handoff.running(instance, now)]
    return max(live or instances, key=lambda instance: instance.checked_at)


def _land_banner(snapshot: landstate.Snapshot, fetched_at: str | None, now: dt.datetime) -> str:
    instances = list(snapshot.instances.values())
    lines = []
    if not instances and fetched_at is None:
        lines.append('<p class="land-empty">Land — no land has shared its state with this board yet.</p>')
    for instance in instances:
        last_pass = observe.human_secs(_land_seconds(instance.checked_at, now))
        if handoff.running(instance, now):
            state = f"{'watching' if instance.watching else 'running'}, last pass {last_pass} ago"
        elif instance.stopped_at or instance.stop_reason:
            stopped = f" at {instance.stopped_at}" if instance.stopped_at else ""
            reason = instance.stop_reason or "no stop reason recorded"
            state = f"stopped{stopped} · {reason}"
        else:
            state = f"not running, last pass {last_pass} ago"
        lines.append(f'<p class="land-instance">land on {esc(instance.host)}: {esc(state)}</p>')
        url = safe_url(instance.promotion_url)
        if url:
            number = _pr_number(url)
            label = f"Promotion PR #{number}" if number else "Promotion PR"
            count = instance.promotion_tasks
            tasks = "1 landed task" if count == 1 else f"{count} landed tasks"
            lines.append(f'<p class="land-promotion"><a href="{esc(url)}">{esc(label)}</a> '
                         f'carries {esc(tasks)}</p>')
    trunk = _trunk_instance(instances, now)
    if trunk is not None:
        lines.append(f'<p class="land-trunk">Trunk {esc(trunk.trunk)} {esc(trunk.trunk_state)} '
                     f'at {esc(trunk.trunk_sha[:7])}</p>')
    if fetched_at is not None:
        fetched = observe.human_secs(_land_seconds(fetched_at, now))
        lines.append(f'<p class="land-fetched">Records fetched {esc(fetched)} ago</p>')
    return f'<aside class="land-banner" aria-label="Land and trunk">{"".join(lines)}</aside>'


def _running_row(db: DB, row, info: Status) -> str:
    goal = _goal(db, row)
    stop = ""
    if pid_alive(row["pid"]):
        stop = confirm_link("stop", row["id"], "Stop", f'factory stop {row["id"]}')
    progress = row["progress"] or ""
    match = STEP.search(progress)
    if match:
        label, attempt, used, limit = match.groups()
        step = f"{label} {attempt}, step {used} of {limit}"
        meter = (f'<progress class="meter" value="{esc(used)}" max="{esc(limit)}" '
                 f'aria-label="{esc(used)} of {esc(limit)} steps"></progress>')
    else:
        step = progress
        meter = ""
    elapsed = observe.human_secs(seconds_since(row["started_at"]))
    quiet = observe.human_secs(seconds_since(row["heartbeat_at"]))
    return f"""<li class="row">
  {status_html(info)}
  <a class="id" href="/tasks/{quote(row['id'], safe='')}">{esc(row['id'])}</a>
  <div class="what"><div class="goal" title="{esc(goal)}">{esc(goal)}</div></div>
  <div class="end">
    <span class="num quiet">{esc(elapsed)}</span>
    <span class="num cost">{esc(_cost(row))}</span>
    <div class="acts">{stop}</div>
  </div>
  <div class="now">
    <span>{esc(step)}</span>
    {meter}
    <span class="doing">{esc(row['activity'] or '')}</span>
    <span>quiet {esc(quiet)}</span>
  </div>
</li>"""


def _plan_task_row(db: DB, row, info: Status) -> str:
    goal = _goal(db, row)
    why = ""
    if info.kind == "waiting" or row["claim"]:
        why = f'<div class="why">{esc(db.readiness(row["id"]))}</div>'
    attempts = row["attempts"] or 0
    builds = f"{attempts} build" if attempts == 1 else f"{attempts} builds" if attempts else ""
    return f"""<li class="row">
  {status_html(info)}
  <a class="id" href="/tasks/{quote(row['id'], safe='')}">{esc(row['id'])}</a>
  <div class="what"><div class="goal" title="{esc(goal)}">{esc(goal)}</div>{why}</div>
  <div class="end"><span class="num quiet builds">{esc(builds)}</span><span class="num cost">{esc(_cost(row))}</span></div>
</li>"""


def _counts(rows, infos) -> tuple[str, str]:
    counts = Counter(info.kind for info in infos)
    rest = [f"{counts[kind]} {COUNT_WORDS[kind]}" for kind in COUNT_ORDER if counts[kind]]
    text = ", ".join([f"{counts['merged']} of {len(rows)} merged", *rest])
    aria_counts = ([f"{counts['merged']} merged"] if counts["merged"] else []) + rest
    return text, ", ".join(aria_counts)


def board_plan(db: DB, cfg: Config, name: str, rows) -> scheduler.Plan:
    """The scheduler's view of one board plan, including work it must leave to a human."""
    from .. import gates

    manual = {row["id"]: why for row in rows
              if (why := gates.manual_reason(db.contract(row["id"]), cfg))}
    return scheduler.Plan(name=name, tasks=[row["id"] for row in rows], manual=manual)


def _plan(db: DB, cfg: Config, name: str, rows, open_: bool,
          plan_links: dict[str, str]) -> str:
    infos = [status(db, row) for row in rows]
    counts, aria = _counts(rows, infos)
    squares = "".join(f'<i class="{info.css}"></i>' for info in infos)
    tasks = "".join(_plan_task_row(db, row, info) for row, info in zip(rows, infos))
    open_attr = " open" if open_ else ""
    plan = board_plan(db, cfg, name, rows)
    run = (f'<a class="btn" href="/run?plan={quote(name, safe="")}">Run plan</a>'
           if any(scheduler.startable(db, plan, row["id"], set()) for row in rows) else "")
    href = plan_links.get(rows[0]["plan"])
    read = (f'<a class="btn btn-quiet" href="{esc(href)}">Read the plan</a>'
            if href is not None else "")
    return f"""<details class="plan" id="plan-{esc(name)}"{open_attr}>
  <summary>
    <span class="plan-name">{esc(name)}</span>
    <span class="strip" role="img" aria-label="{esc(aria)}">{squares}</span>
    <span class="plan-counts">{esc(counts)}</span>
    <span class="plan-end">{read}<span class="num">{esc(_plan_cost(rows))}</span>{run}</span>
  </summary>
  <ul class="rows">{tasks}</ul>
</details>"""


def _tally(running: int, needs: int, ready: int, waiting: int, merged: int, held: int, spent: float) -> str:
    entries = [("running", str(running)), ("need you", str(needs)), ("ready", str(ready)),
               ("waiting", str(waiting)), ("merged", str(merged))]
    if held:
        entries.append(("on hold", str(held)))
    entries.append(("spent", f"${spent:.2f}"))
    body = "".join(f'<div><dt>{esc(label)}</dt><dd>{esc(value)}</dd></div>' for label, value in entries)
    return f'<dl class="tally">{body}</dl>'


def _sentence(rows, running: int, needs: int, ready: int, waiting: int) -> str:
    if not rows:
        return "No tasks yet."
    if needs:
        sentence = "1 task needs you." if needs == 1 else f"{needs} tasks need you."
    else:
        sentence = "Nothing needs you."
    if running:
        return sentence + (" 1 is running." if running == 1 else f" {running} are running.")
    if not needs:
        if ready:
            return sentence + f" {ready} tasks are ready to run."
        if all(row["status"] in DONE for row in rows):
            return sentence + " Every plan is finished."
        if waiting:
            return sentence + f" {waiting} tasks are waiting."
    return sentence


def _version() -> str:
    try:
        return importlib.metadata.version("software-factory")
    except importlib.metadata.PackageNotFoundError:
        return "0.1.0"


def _page(title: str, project: str, home: Path, port: int | None, content: str,
          refresh: int | None = None, current: str | None = None, top_end: str = "") -> str:
    address = f"127.0.0.1:{port}" if port is not None else "127.0.0.1"
    refresh_attr = f' data-refresh="{esc(refresh)}"' if refresh is not None else ""
    board_current = ' aria-current="page"' if current == "board" else ""
    plans_current = ' aria-current="page"' if current == "plans" else ""
    activity_current = ' aria-current="page"' if current == "activity" else ""
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)} · {esc(project)}</title>
<link rel="icon" href="/static/favicon.svg" type="image/svg+xml">
<link rel="stylesheet" href="/static/app.css">
<script src="/static/app.js" defer></script>
</head>
<body>
<header class="top">
  <div class="wrap">
    <a class="brand" href="/">factory <span>/ {esc(project)}</span></a>
    <nav class="nav" aria-label="Pages"><a href="/"{board_current}>Board</a><a href="/plans"{plans_current}>Plans</a><a href="/activity"{activity_current}>Activity</a></nav>
    <div class="top-end"><span class="live-dot" data-state="live">Live</span>{top_end}</div>
  </div>
</header>
<main class="wrap"{refresh_attr}>
{content}
<footer class="foot">
  <span>factory web {esc(_version())}</span>
  <span>{esc(address)}, this machine only</span>
  <span>state in {esc(home)}</span>
</footer>
</main>
<div class="banner" hidden>Can't reach factory web. Retrying.</div>
</body>
</html>
"""


@dataclass(frozen=True)
class RunItem:
    row: object
    info: Status
    what: str
    now: bool = False
    later: bool = False


def _waiting_run(db: DB, task_id: str) -> str:
    _, unmet = db.deps(db.contract(task_id))
    dependencies = [item.rsplit(" (", 1)[0] for item in unmet]
    verb = "has" if len(dependencies) == 1 else "have"
    return f"Starts when {', '.join(dependencies)} {verb} a pull request."


def _run_item(db: DB, plan: scheduler.Plan, row) -> RunItem:
    info = status(db, row)
    task_id = row["id"]
    if row["status"] in ACTIVE:
        return RunItem(row, info, "Running already; this run leaves it alone.")
    if scheduler.startable(db, plan, task_id, set()):
        what = {
            "conflict": "Starts now, to resolve the conflict with its base.",
            "ci_failed": "Starts now, to fix the failing checks on its pull request.",
            "changes_requested": "Starts now, to address the review.",
        }.get(row["status"], "Starts now, with a fresh build.")
        return RunItem(row, info, what, now=True)
    return RunItem(row, info, _waiting_run(db, task_id), later=True)


def what_runs(db: DB, cfg: Config, kind: str, target: str) -> tuple[list[RunItem], str]:
    """List the work a run may take on, or explain why that run would do nothing."""
    if kind == "plan":
        groups = observe.plan_groups(db, db.tasks())
        match = next(((name, rows) for name, rows in groups
                      if target == name or any(row["plan"] == target for row in rows)), None)
        if match is None:
            return [], f"{target} isn't a plan on this board"
        name, rows = match
        plan = board_plan(db, cfg, name, rows)
        items = [_run_item(db, plan, row) for row in rows
                 if row["status"] not in ("merged", "abandoned", "pr_open")
                 and row["id"] not in plan.manual]
        reason = "" if items else f"Every task of {name} is merged, on hold or has a pull request."
        return items, reason

    row = db.task(target)
    if row is None:
        return [], f"{target} isn't on this board"
    state = row["status"]
    if state in ACTIVE:
        if pid_alive(row["pid"]):
            return [], f"{target} is {state}; it is already running"
        return [], f"{target} is {state} but its process is gone; check GitHub first, then run it again"
    if state == "merged":
        return [], f"{target} is merged; nothing to run"
    if state == "pr_open":
        return [], f"{target} has an open pull request; nothing to run"
    if state == "abandoned":
        return [], f"{target} is on hold; take it off hold first, then run it"
    name = observe.plan_name(row["plan"])
    plan = board_plan(db, cfg, name, [row])
    if target in plan.manual:
        return [], f"{target}: {plan.manual[target]}"
    if db.deps(db.contract(target))[1]:
        return [], f"{target} {db.readiness(target)}: each dependency needs a merged or an open PR"
    item = _run_item(db, plan, row)
    if not item.now:
        return [], f"{target} is {state}; nothing to run"
    return [item], ""


def run_flags(kind: str, target: str, cap: str, parallel: str, attempts: str,
              flow: str, cfg: Config) -> list[str]:
    """The one flag order used by the server preview, its JavaScript and the job argv."""
    flags = ["--max-cost", cap]
    if kind == "plan":
        flags += ["--parallel", parallel]
    flags += ["--max-attempts", attempts]
    if flow != cfg.flow:
        flags += ["--flow", flow]
    if kind == "task":
        flags.append("--quiet")
    return flags


def last_cap(home: Path) -> str:
    for job in jobs.load(home):
        if job.kind != "run":
            continue
        match = re.search(r"--max-cost (\S+)", job.command)
        return match.group(1) if match else "5.00"
    return "5.00"


def run_page(db: DB, cfg: Config, home: Path, root: Path, port: int | None, token: str,
             kind: str, target: str, items: list[RunItem], values: dict[str, str] | None = None,
             errors: dict[str, str] | None = None, plan_links: dict[str, str] | None = None) -> str:
    from ..agents import flow_models, missing_keys

    plan_links = plan_links or {}
    errors = errors or {}
    if values is None:
        values = {"max_cost": last_cap(home), "parallel": "3", "max_attempts": "3", "flow": cfg.flow}
    first = items[0].row
    plan_name = observe.plan_name(first["plan"])
    plan_href = (_plan_href(plan_links, first["plan"], first["id"] if kind == "task" else None)
                 or f"/#plan-{quote(plan_name, safe='')}")
    name = plan_name if kind == "plan" else target
    lede = f"Run the {name} plan." if kind == "plan" else f"Run {target}."
    task_crumb = (f'<li><a href="/tasks/{quote(target, safe="")}">{esc(target)}</a></li>'
                  if kind == "task" else "")

    rows = "".join(f"""<li class="row">
  {status_html(item.info)}
  <a class="id" href="/tasks/{quote(item.row['id'], safe='')}">{esc(item.row['id'])}</a>
  <div class="what"><div class="next">{esc(item.what)}</div></div>
  <div class="end"></div>
</li>""" for item in items)
    now = sum(item.now for item in items)
    later = sum(item.later for item in items)
    count = f' <span class="count">{now} now, {later} later</span>' if kind == "plan" else ""

    def error(field: str) -> str:
        return f'<span class="error">{esc(errors[field])}</span>' if field in errors else ""

    parallel = ""
    if kind == "plan":
        parallel = f"""<div class="field">
  <label for="parallel">Tasks at once</label>
  <input id="parallel" name="parallel" inputmode="numeric" value="{esc(values['parallel'])}">{error('parallel')}
  <span class="hint">Independent tasks run side by side.</span>
</div>"""
    options = "".join(f'<option{" selected" if name == values["flow"] else ""}>{esc(name)}</option>'
                      for name in sorted({*cfg.flows, "fix"}))
    quiet = '<input type="checkbox" name="quiet" checked hidden>' if kind == "task" else ""
    flags = run_flags(kind, target, values["max_cost"], values["parallel"], values["max_attempts"],
                      values["flow"], cfg)
    command = f"factory run {' '.join([target, *flags])}"
    try:
        cap = float(values["max_cost"])
        if not math.isfinite(cap) or cap <= 0:
            cap = 0.0
    except (TypeError, ValueError):
        cap = 0.0
    total_tasks = now + later
    cost = (f"Agents call your model provider, which costs money: at most ${cap:.2f} for each of "
            f"{total_tasks} tasks, ${cap * total_tasks:.2f} in all. The run keeps going if you close this page. "
            "Stop it from the board.")
    try:
        flow = cfg.flow_for(plan_name, values["flow"])
    except ConfigError:                         # an invalid form still renders with its error
        flow = cfg.flow_for(plan_name)
    missing = missing_keys(flow_models(root, flow, cfg), os.environ)
    keys = ""
    if missing:
        key_list = ", ".join(missing)
        pronoun = "it" if len(missing) == 1 else "them"
        keys = (f'<p class="fine">Set {esc(key_list)} first: the {esc(values["flow"])} flow\'s models '
                f'need {pronoun}.</p>')
    disabled = " disabled" if missing else ""
    cancel = "/" if kind == "plan" else f"/tasks/{quote(target, safe='')}"

    content = f"""<div class="page-head">
  <ol class="crumbs">
    <li><a href="/">Board</a></li>
    <li><a href="{esc(plan_href)}">{esc(plan_name)}</a></li>
    {task_crumb}
    <li>Run</li>
  </ol>
  <h1 class="lede">{esc(lede)}</h1>
</div>
<form method="post" action="/actions/run">
  <input type="hidden" name="token" value="{esc(token)}">
  <input type="hidden" name="target" value="{esc(target)}">{quiet}
  <section class="block" aria-labelledby="h-what">
    <h2 id="h-what">What will run{count}</h2>
    <ul class="rows">{rows}</ul>
  </section>
  <section class="block" aria-labelledby="h-limits">
    <h2 id="h-limits">Limits</h2>
    <div class="fields">
      <div class="field">
        <label for="max-cost">Cost cap per task, in USD</label>
        <input id="max-cost" name="max_cost" inputmode="decimal" value="{esc(values['max_cost'])}" required>{error('max_cost')}
        <span class="hint">A task stops once it has spent this much.</span>
      </div>
      {parallel}
      <div class="field">
        <label for="attempts">Builds per task</label>
        <input id="attempts" name="max_attempts" inputmode="numeric" value="{esc(values['max_attempts'])}">{error('max_attempts')}
        <span class="hint">How often review or the gates may send it back.</span>
      </div>
      <div class="field">
        <label for="flow">Agent flow</label>
        <select id="flow" name="flow">{options}</select>{error('flow')}
        <span class="hint">From .factory/config.yaml.</span>
      </div>
    </div>
  </section>
  <section class="block" aria-labelledby="h-cmd">
    <h2 id="h-cmd">This runs</h2>
    <div class="cmd" data-preview><code>{esc(command)}</code><button class="copy" type="button" hidden>Copy</button></div>
    <p class="fine">{esc(cost)}</p>
    {keys}<button class="btn btn-primary"{disabled}>Start run</button>
    <a class="btn btn-quiet" href="{esc(cancel)}">Cancel</a>
  </section>
</form>
"""
    return _page(f"Run {name}", cfg.name, home, port, content)


def _board_command(command: str) -> str:
    return (f'<span class="cmd"><code>{esc(command)}</code>'
            f'<button class="copy" type="button" data-copy="{esc(command)}">Copy</button></span>')


def _board_pr_link(url: str, label: str | None = None) -> str:
    number = _pr_number(url)
    text = label or (f"Open #{number}" if number else "Open pull request")
    return (f'<a href="{esc(url)}" target="_blank" rel="noopener noreferrer" '
            f'class="btn btn-quiet">{esc(text)}</a>')


def _board_error(need: board_model.Need) -> str:
    reason, inferred = board_model.sentence(need.reason)
    if need.key in ("trunk", "landing") or need.state == "you":
        reason = need.reason
    full = need.full or inferred
    detail = ""
    if full and board_model.sentence(full)[1]:
        detail = (f'<details class="more"><summary>Show the error</summary>'
                  f'<pre class="output">{esc(full)}</pre></details>')
    return f'<p class="why">{esc(reason)}</p>{detail}'


def _board_time(since: str | None) -> str:
    if not since:
        return ""
    return (f'<time datetime="{esc(since)}" title="{esc(since)}">'
            f'{esc(_relative(seconds_since(since)))} ago</time>')


def _board_need_row(db: DB, need: board_model.Need, token: str) -> str:
    row = db.task(need.key) if need.key else None
    info = status(db, row) if row is not None else None
    mark = info.css if info is not None else "s-failed"
    if row is not None:
        title = (f'<h3><a href="/tasks/{quote(row["id"], safe="")}">{esc(row["id"])}</a>'
                 f' <span>{esc(observe.plan_name(row["plan"]))}</span>{_board_time(need.since)}</h3>')
        goal = _goal(db, row)
    else:
        title = f'<h3>{esc(need.title)}{_board_time(need.since)}</h3>'
        goal = need.title

    primary, secondary = [], []
    url = safe_url(row["pr_url"]) if row is not None else ""
    if row is not None and info is not None and info.kind == "gone":
        primary.append(action_form("status", token, "/", "Check GitHub", need.command))
    elif need.command.startswith("factory run ") and row is not None:
        primary.append(f'<a class="btn" href="/run?task={quote(row["id"], safe="")}" '
                       f'title="{esc(need.command)}">Run again</a>')
    elif url and row is not None and row["status"] == "pr_open":
        primary.append(_board_pr_link(url))
    elif url:
        primary.append(_board_pr_link(url))
    if need.state == "you" and url and not any(url in action for action in primary):
        primary.append(_board_pr_link(url))

    if row is not None and info is not None and info.kind in ("failed", "conflict", "ci_failed", "changes_requested"):
        if row["status"] == "failed":
            secondary.append(action_form("abandon", token, "/", "Put on hold",
                                         f"factory abandon {row['id']}", target=row["id"]))
        if url and need.state != "you":
            secondary.append(_board_pr_link(url, "Open pull request"))
    if secondary:
        menu = "".join(secondary)
        primary.append(f'<details class="menu"><summary aria-label="More actions for {esc(need.key)}" '
                       f'title="More actions">•••</summary><div class="menu-list">{menu}</div></details>')
    if not primary and need.command:
        primary.append(_board_command(need.command))
    need_url = safe_url(need.url) if row is None else ""
    if need_url:
        primary.append(f'<a class="btn btn-quiet" href="{esc(need_url)}" target="_blank" '
                       f'rel="noopener noreferrer">View the failed checks</a>')
    actions = f'<div class="acts">{"".join(primary)}</div>' if primary else ""
    next_step = ""
    if need.next_step and need.next_step != need.reason:
        next_step = f'<p class="fine">{esc(need.next_step)}</p>'
    return f"""<li class="row">
  <i class="mark {mark}"></i>
  <div title="{esc(goal)}">{title}{_board_error(need)}{next_step}</div>
  {actions}
</li>"""


def _board_running_row(db: DB, run: board_model.Running, token: str) -> str:
    row = db.task(run.id)
    info = status(db, row)
    meter = ""
    if run.used is not None and run.limit is not None:
        meter = (f'<span>{esc(run.used)} of {esc(run.limit)} steps</span>'
                 f'<progress class="meter" value="{esc(run.used)}" max="{esc(run.limit)}" '
                 f'aria-label="{esc(run.used)} of {esc(run.limit)} steps"></progress>')
    stop = ""
    if info.kind == "running":
        stop = (f'<a class="btn btn-danger" title="factory stop {esc(run.id)}" '
                f'href="/confirm?action=stop&amp;target={quote(run.id, safe="")}">Stop</a>')
    quiet = observe.human_secs(seconds_since(row["heartbeat_at"]))
    recorded_activity = str(row["activity"] or "").strip()
    goal_tag = "p" if recorded_activity and not recorded_activity.lower().startswith("[stage]") else "span"
    return f"""<li class="row running">
  <i class="mark {info.css}"></i>
  <div><h3><a href="/tasks/{quote(run.id, safe="")}">{esc(run.id)}</a></h3>
    <{goal_tag} class="goal" title="{esc(run.goal)}">{esc(run.goal)}</{goal_tag}></div>
  <div class="stage" title="{esc(run.activity)}"><span>{esc(run.words)}</span>{meter}</div>
  <div class="acts"><span class="cost">{esc(_cost(row))}</span><span>{esc(observe.human_secs(seconds_since(run.started)))} · quiet {esc(quiet)}</span>{stop}</div>
</li>"""


def _board_landing_row(db: DB, item: board_model.Landing) -> str:
    row = db.task(item.id)
    info = status(db, row)
    plan = observe.plan_name(row["plan"])
    after = ""
    if item.after:
        after = (f' · after <a href="/tasks/{quote(item.after, safe="")}">{esc(item.after)}</a>')
    url = safe_url(item.url)
    open_pr = _board_pr_link(url) if url else ""
    return f"""<li class="row">
  <i class="mark {info.css}"></i>
  <div><h3><a href="/tasks/{quote(item.id, safe="")}">{esc(item.id)}</a> <span>{esc(plan)}</span></h3>
    <p class="why">{esc(item.reason)}{after}</p></div>
  <div class="acts"><span class="cost">{esc(_cost(row))}</span>{open_pr}</div>
</li>"""


def _board_plan(db: DB, cfg: Config, plan: board_model.Plan) -> str:
    rows = [db.task(task_id) for task_id, _state in plan.cells]
    infos = [status(db, row) for row in rows]
    _, aria = _counts(rows, infos)
    merged = f"{plan.merged} merged"
    rest = aria[len(merged):].lstrip(", ") if aria.startswith(merged) else aria
    description = f"{plan.merged} of {len(rows)} merged" + (f", {rest}" if rest else "")
    mark_class = "mark " if any(info.kind == "waiting" for info in infos) else ""
    marks = "".join(f'<i class="{mark_class}{info.css}" title="{esc(task_id)}: {esc(info.word)}"></i>'
                    for (task_id, _state), info in zip(plan.cells, infos))
    tasks = "".join(f"""<li class="task"><i class="mark {info.css}"></i><a href="/tasks/{quote(row['id'], safe='')}">{esc(row['id'])}</a>
  <span class="goal" title="{esc(_goal(db, row))}">{esc(_goal(db, row))}</span>
  <span class="status {info.css}"><i class="mark"></i>{esc(info.word)}</span>
  <span class="num cost">{esc(_cost(row))}</span></li>"""
                    for row, info in zip(rows, infos))
    items, _ = what_runs(db, cfg, "plan", plan.name)
    run = ""
    if any(item.now for item in items):
        href = f"/run?plan={quote(plan.name, safe='')}"
        mixed_queue = (any(info.kind == "ready" for info in infos)
                       and any(info.kind == "waiting" for info in infos))
        run = (f'<a class="btn btn-quiet go" href="{esc(href)}" title="factory run {esc(plan.name)}">Run</a>'
               if mixed_queue else
               f'<a class="btn btn-quiet go" title="factory run {esc(plan.name)}" href="{esc(href)}">Run</a>')
        if mixed_queue:
            run += (f'<span hidden><a class="btn btn-quiet go" title="factory run {esc(plan.name)}" '
                    f'href="{esc(href)}">Run</a></span>')
    return f"""<details id="plan-{esc(plan.name)}">
  <summary class="plan"><b>{esc(plan.name)}</b>
    <span class="strip" role="img" aria-label="{esc(aria)}">{marks}</span>
    <span class="num">{plan.merged} of {len(rows)}</span><span class="num cost">{esc(_plan_cost(rows))}</span>{run}</summary>
  <ul class="tasks" title="{esc(description)}">{tasks}</ul>
</details>"""


def _board_subheading(state: board_model.Board) -> str:
    if not state.running and not state.landing:
        return "No tasks are running."
    running = ""
    if state.running:
        count = len(state.running)
        running = f"{count} task{'s are' if count != 1 else ' is'} running"
    landing = ""
    if state.landing:
        count = len(state.landing)
        landing = f"{count} pull request{'s are' if count != 1 else ' is'} waiting to land"
    return " and ".join(part for part in (running, landing) if part) + "."


def board(db: DB, cfg: Config, home: Path, port: int | None, token: str = "",
          job: jobs.Job | None = None, plan_links: dict[str, str] | None = None) -> str:
    state = board_model.load(db, home, cfg.land is not None, dt.datetime.now(dt.timezone.utc))
    content = notice(job)
    if not state.plans and not state.finished:
        load = action_form("sync", token, "/", "Load plans", "factory sync")
        content += f"""<div class="head"><div><h1>No tasks yet.</h1></div></div>
<p>No tasks on this board yet. Load your plans to get started.</p>
{load}"""
        return _frame(db, cfg, home, token, "/", "No tasks yet", content)

    needs = len(state.needs)
    heading = (f"{needs} thing{'s' if needs != 1 else ''} {'need' if needs != 1 else 'needs'} you."
               if needs else "Nothing needs you.")
    content += (f'<div class="head"><div><h1>{esc(heading)}</h1>'
                f'<p class="sub">{esc(_board_subheading(state))}</p></div></div>\n')
    if state.needs:
        content += ('<section class="block" aria-label="Needs you"><ul class="rows">'
                    + "".join(_board_need_row(db, need, token) for need in state.needs)
                    + "</ul></section>\n")
    if state.running:
        rows = "".join(_board_running_row(db, run, token) for run in state.running)
        content += f"""<section class="block" aria-labelledby="h-run"><h2 id="h-run">Running <span>{len(state.running)}</span></h2>
<ul class="rows">{rows}</ul></section>
"""
    if state.landing:
        rows = "".join(_board_landing_row(db, item) for item in state.landing)
        content += f"""<section class="block" aria-labelledby="h-landing"><h2 id="h-landing">Landing <span>{len(state.landing)}</span></h2>
<ul class="rows">{rows}</ul></section>
"""
    if state.next:
        chips = "".join(f'<a href="/tasks/{quote(task_id, safe="")}"><i class="mark s-ready"></i>{esc(task_id)}</a>'
                        for task_id in state.next)
        content += (f'<section class="block" aria-labelledby="h-next"><h2 id="h-next">Next</h2>'
                    f'<div class="next">{chips}</div></section>\n')
    if state.plans:
        running_ids = {run.id for run in state.running}
        ordered = sorted(state.plans, key=lambda plan: (
            any(task_id in running_ids for task_id, _task_state in plan.cells),
            0 if any(task_state == "pr_open" for _task_id, task_state in plan.cells) else 1,
            plan.name,
        ))
        plans = "".join(_board_plan(db, cfg, plan) for plan in ordered)
        finished = ""
        if state.finished:
            label = "1 finished" if len(state.finished) == 1 else f"{len(state.finished)} finished"
            finished = f'<a href="/plans#finished">{label}</a>'
        content += f"""<section class="block" aria-labelledby="h-plans"><h2 id="h-plans">Plans <span>{len(state.plans)} open</span>{finished}</h2>
<div class="plans">{plans}</div></section>
"""
    return _frame(db, cfg, home, token, "/", f"{needs} need you" if needs else "Nothing needs you",
                  content, refresh=2)


def _next_step(db: DB, row, info: Status, contract, actions: str = "",
               record: handoff.Handoff | None = None, say: str = "") -> str:
    kind = info.kind
    note = ""
    extra = ""
    if kind in NEEDS_ORDER:
        heading, detail = _needs_next(db, row, info)
        explanations = {
            "failed": ("Running it again starts a fresh build; putting it on hold keeps plan runs from picking it up."),
            "conflict": "Running it again starts a fresh build that resolves the conflict with its base.",
            "ci_failed": "Running it again starts a fresh build to fix the failing checks.",
            "changes_requested": "Running it again starts a fresh build to address the review.",
        }
        paragraph = esc(explanations.get(kind, detail))
        if kind in ("failed", "conflict", "ci_failed", "changes_requested"):
            note = f"<pre>{esc(row['note'] or '')}</pre>"
    elif kind == "running":
        progress = row["progress"] or ""
        match = STEP.search(progress)
        if match:
            label, attempt, used, limit = match.groups()
            heading = f"Running: {label} {attempt}, step {used} of {limit}."
        else:
            heading = f"Running: {progress}" if progress else "Running."
        activity = row["activity"] or ""
        quiet = observe.human_secs(seconds_since(row["heartbeat_at"]))
        paragraph = esc(f"{activity} · quiet {quiet}" if activity else f"quiet {quiet}")
    elif kind == "ready":
        heading = "Ready."
        paragraph = "The next run of its plan starts it."
    elif kind == "waiting":
        _, unmet = db.deps(contract)
        heading = f"Waits for {', '.join(unmet)}."
        paragraph = esc("A plan run starts it once those dependencies have merged or have open pull requests.")
    elif kind == "merged":
        heading = "Merged."
        url = safe_url(row["pr_url"])
        paragraph = (f'<a href="{esc(url)}">Open pull request</a>' if url else
                     "Its changes are merged.")
    elif kind == "abandoned":
        heading = "On hold."
        paragraph = "Plan runs skip it until you take it off hold."
    else:
        heading = info.word
        paragraph = esc(observe.detail(db, row))
    if record is not None:
        if record.state == "you" and record.next_step:
            heading = record.next_step
        paragraph = esc(record.reason)
        if record.blocks:
            links = ", ".join(f'<a href="/tasks/{quote(task_id, safe="")}">{esc(task_id)}</a>'
                              for task_id in record.blocks)
            extra += f'<p class="land-blocks">Blocks {links}</p>'
        url = safe_url(row["pr_url"])
        if url:
            extra += f'<p class="land-pr"><a href="{esc(url)}">Open pull request</a></p>'
        note = ""
    extra = f"    {extra}\n" if extra else ""
    actions_html = f'<div class="acts">{actions}</div>' if actions else ""
    return f"""<section class="next-step" aria-labelledby="h-next">
  <div>
    <h2 id="h-next">{esc(heading)}</h2>
    <p>{paragraph}</p>
{extra}  </div>
  {actions_html}
  {say}
  {note}
</section>"""


def _points(items, mono: bool = False, plan_links: dict[str, str] | None = None) -> str:
    class_ = ' class="mono"' if mono else ""
    points = []
    for item in items:
        content = esc(item)
        if plan_links is not None:
            path, _, fragment = item.partition("#")
            href = plan_links.get(path)
            if href is not None:
                href += f"#{fragment}" if fragment else ""
                content = f'<a href="{esc(href)}">{esc(item)}</a>'
        points.append(f"<li{class_}>{content}</li>")
    return f'<ul class="points">{"".join(points)}</ul>'


def _dependency(db: DB, task_id: str) -> str:
    row = db.task(task_id)
    if row is None:
        return f'<li><span class="mono">{esc(task_id)}</span></li>'
    href = quote(task_id, safe="")
    return (f'<li>{status_html(status(db, row))}<a class="mono" href="/tasks/{href}">'
            f'{esc(task_id)}</a></li>')


def _contract_block(db: DB, contract, needed_by: list[str], plan_links: dict[str, str]) -> str:
    commands = "".join(
        f'<div class="cmd"><code>{esc(command)}</code>'
        '<button class="copy" type="button" hidden>Copy</button></div>'
        for command in contract.verification)
    waits_for = "".join(_dependency(db, task_id) for task_id in contract.depends_on)
    dependents = "".join(_dependency(db, task_id) for task_id in needed_by)
    return f"""<section class="block contract" aria-labelledby="h-contract">
  <h2 id="h-contract">Contract</h2>
  <h3>Done when</h3>
  {_points(contract.acceptance)}
  <h3>Not part of it</h3>
  {_points(contract.non_goals)}
  <h3>Checked with</h3>
  {commands}
  <h3>Waits for</h3>
  <ul class="deps">{waits_for}</ul>
  <h3>Needed by</h3>
  <ul class="deps">{dependents}</ul>
  <h3>Reads</h3>
  {_points(contract.spec_refs, mono=True, plan_links=plan_links)}
</section>"""


def _relative(seconds: float | None) -> str:
    seconds = max(0, int(seconds or 0))
    if seconds < 60:
        count, unit = seconds, "second"
    elif seconds < 3600:
        count, unit = seconds // 60, "minute"
    elif seconds < 86400:
        count, unit = seconds // 3600, "hour"
    else:
        count, unit = seconds // 86400, "day"
    return f"{count} {unit}{'' if count == 1 else 's'}"


def _run_name(run) -> str:
    if run["role"] == "build":
        return f"build {run['attempt']}"
    name = run["step"] or run["role"]
    return f"{name}, build {run['attempt']}" if run["attempt"] else name


def _run_facts(run) -> str:
    facts = []
    if run["model"]:
        model = str(run["model"])
        facts.append(f'<span title="{esc(model)}">{esc(model.rsplit("/", 1)[-1])}</span>')
    if run["steps"]:
        facts.append(f"{run['steps']} steps")
    if run["tokens_in"]:
        facts.append(f"{run['tokens_in'] / 1000:,.0f}k in")
    if run["tokens_out"]:
        facts.append(f"{run['tokens_out'] / 1000:,.0f}k out")
    if run["cost_usd"] is not None:
        facts.append(_cost(run))
    return f'<div class="run-facts">{", ".join(facts)}</div>' if facts else ""


def _outcome_span(run) -> str:
    ended_at = run["ended_at"]
    outcome = run["outcome"] or ("running" if not ended_at else "finished")
    first = outcome.split(maxsplit=1)[0] if outcome else ""
    outcome_class = ("o-live" if not ended_at else "o-good" if first in GOOD_OUTCOMES else
                     "o-bad" if first in BAD_OUTCOMES else "")
    class_ = f" {outcome_class}" if outcome_class else ""
    return f'<span class="outcome{class_}">{esc(outcome)}</span>'


def _run_html(run, newest: bool, task_id: str) -> str:
    ended_at = run["ended_at"]
    started = dt.datetime.fromisoformat(run["started_at"])
    ended = dt.datetime.fromisoformat(ended_at) if ended_at else None
    duration = (ended - started).total_seconds() if ended else seconds_since(run["started_at"])
    relative = _relative(seconds_since(run["started_at"]))
    live = " is-live" if not ended_at else ""
    open_attr = " open" if newest else ""
    report = f'<pre class="report">{esc(run["report"])}</pre>' if run["report"] else ""
    transcript_link = ""
    if run["transcript"] and Path(run["transcript"]).is_file():
        href = f"/tasks/{quote(task_id, safe='')}/runs/{run['id']}"
        transcript_link = f'\n  <a class="run-link" href="{href}">Read the transcript</a>'
    return f"""<li class="run{live}">
  <div class="run-head"><span class="run-name">{esc(_run_name(run))}</span>{_outcome_span(run)}<span class="quiet"><time datetime="{esc(run['started_at'])}" title="{esc(run['started_at'])}">{esc(relative)}</time> ago, took {esc(observe.human_secs(duration))}</span></div>
  {_run_facts(run)}
  <details id="run-{run['id']}-report"{open_attr}><summary>Report</summary>{report}</details>{transcript_link}
</li>"""


def _runs_block(runs, task_id: str) -> str:
    items = "".join(_run_html(run, index == 0, task_id) for index, run in enumerate(runs))
    return f"""<section class="block" aria-labelledby="h-runs">
  <h2 id="h-runs">Runs <span class="count">{esc(len(runs))}</span> <span class="aside">Newest first</span></h2>
  <p class="runs-head">Each line is one agent, or one pass of the gates.</p>
  <ol class="runs">{items}</ol>
</section>"""


ROLE_WORDS = {"plan": "planner", "build": "builder", "review": "reviewer",
              "security": "security reviewer", "verify": "verifier"}


def _role_word(run) -> str:
    return ROLE_WORDS.get(run["role"]) or run["step"] or run["role"]


def _clock(value) -> str:
    try:
        return f"{dt.datetime.fromisoformat(str(value).replace('Z', '+00:00')):%H:%M:%S}"
    except ValueError:
        return str(value)[11:19]


def _say_box(db: DB, task_id: str, token: str, runs, live) -> str:
    role = _role_word(live) if live is not None else "agent"
    task_href = f"/tasks/{quote(task_id, safe='')}"
    by_id = {run["id"]: run for run in runs}
    items = []
    for message in db.run_messages(task_id):
        if message["dropped_at"]:
            fate, class_ = "not delivered: the run ended first", ""
        elif message["delivered_at"]:
            received = by_id.get(message["run_id"])
            label = _run_name(received) if received is not None else "the agent"
            fate, class_ = f"{label} got it before step {message['before_step']}", ""
        else:
            fate, class_ = "waiting for the next model call", " is-waiting"
        sent_at = message["sent_at"]
        items.append(f"""<li><time datetime="{esc(sent_at)}" title="{esc(sent_at)}">{esc(_clock(sent_at))}</time>
  <span class="text">{esc(message['text'])}</span><span class="fate{class_}">{esc(fate)}</span></li>""")
    messages = (f'<ol class="messages" aria-label="Your messages to this run">{"".join(items)}</ol>'
                if items else "")
    return f"""<form class="say" method="post" action="/actions/say">
  <input type="hidden" name="token" value="{esc(token)}">
  <input type="hidden" name="target" value="{esc(task_id)}">
  <input type="hidden" name="next" value="{esc(task_href)}">
  <label for="say-{esc(task_id)}">Tell the {esc(role)}</label>
  <textarea id="say-{esc(task_id)}" name="message" maxlength="4000" required></textarea>
  <div class="say-end"><span class="hint">Delivered before the agent’s next model call. It still follows its task contract.</span>
  <button class="btn btn-primary" type="submit">Send</button></div>
</form>
{messages}"""


def run_of(db: DB, task_id: str, run_text: str):
    """Find a run only within its task; a run id from another task is not a match."""
    try:
        run_id = int(run_text)
    except (TypeError, ValueError):
        return None
    return next((run for run in db.runs(task_id) if run["id"] == run_id), None)


def _tokens(count: int) -> str:
    return f"{count:,}" if count < 1000 else f"{count / 1000:,.0f}k"


def _events(path: Path) -> list[dict]:
    events = []
    for line in path.read_text(errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get("type"):
            events.append(event)
    return events


def _step_groups(events: list[dict]) -> list[tuple[dict, list[dict]]]:
    groups = []
    for index, event in enumerate(events):
        if event.get("type") != "ai":
            continue
        results = []
        for following in events[index + 1:]:
            if following.get("type") != "tool":
                break
            results.append(following)
        groups.append((event, results))
    return groups


def _result(content: str, step: int, index: int | None) -> str:
    content = str(content)
    refused = " refused" if content.startswith("refused") else ""
    result = f'<pre class="result{refused}">{esc(content)}</pre>'
    if index is None or len(content) <= 2000:
        return result
    fold_id = esc(f"t-{step}-{index}")
    return (f'<details class="fold" id="{fold_id}"><summary>Result, {len(content):,} characters</summary>'
            f'{result}</details>')


def _thought(ai: dict, row: dict) -> str:
    reasoning = str(ai.get("reasoning") or "")
    thinking = row["thinking"]
    if not reasoning and not thinking:
        return ""
    head = f"Thought, {thinking} tokens" if thinking else "Thought"
    if not reasoning:
        message = "The model didn't share its reasoning."
        content = f'<p class="thinks-none">{esc(message)}</p>'
    elif len(reasoning) <= 800:
        content = f"<p>{esc(reasoning)}</p>"
    else:
        opening = reasoning[:600]
        cut = next((index for index in range(len(opening) - 1, -1, -1)
                    if opening[index].isspace()), -1)
        if cut < 0:
            cut = 600
        rest = reasoning[cut:].lstrip()
        fold_id = esc(f"t-{row['step']}-thought")
        content = (f"<p>{esc(reasoning[:cut])}…</p>"
                   f'<details class="fold" id="{fold_id}"><summary>The rest of the thought, '
                   f'{len(rest):,} characters</summary><p>{esc(rest)}</p></details>')
    return f'<div class="thinks"><div class="thinks-head">{esc(head)}</div>{content}</div>'


def _step(ai: dict, results: list[dict], row: dict) -> str:
    timing = ""
    if row["model_s"] is not None:
        timing = f"{row['model_s']:.1f}s in the model"
    if row["tools_s"] >= 1.0:
        tools = f"{observe.human_secs(row['tools_s'])} in tools"
        timing = f"{timing}, {tools}" if timing else tools
    facts = []
    if timing:
        facts.append(timing)
    facts.append(f"{_tokens(row['ctx_in'])} in, {_tokens(row['out'])} out")
    if row["thinking"]:
        facts.append(f"{row['thinking']} thinking")
    if row["cost"] is not None:
        facts.append(f"${row['cost']:.3f}")
    facts_html = "<br>".join(esc(fact) for fact in facts)

    thought = _thought(ai, row)
    says = f'<p class="says">{esc(ai["text"])}</p>' if ai.get("text") else ""
    calls = []
    call_events = ai.get("tool_calls", []) or []
    for index, call in enumerate(call_events):
        args = ", ".join(f"{key}={value}" for key, value in (call.get("args", {}) or {}).items()
                         if key != "content")
        result = ""
        if index < len(results):
            result = _result(results[index].get("content", ""), row["step"], index)
        calls.append(f"""<div class="call">
  <div class="call-name"><b>{esc(call.get('name', ''))}</b>({esc(args)})</div>
  {result}
</div>""")
    surplus = "".join(_result(result.get("content", ""), row["step"], None)
                      for result in results[len(call_events):])
    return f"""<div class="step" id="turn-{esc(row['step'])}">
  <div>
    <div class="step-n">Step {esc(row['step'])}</div>
    <div class="step-facts">{facts_html}</div>
  </div>
  <div>{thought}{says}{''.join(calls)}{surplus}</div>
</div>"""


def _said(event: dict, task_id: str) -> str:
    at = event.get("at", "")
    before_step = event.get("before_step", "")
    return f"""<div class="step said">
  <div>
    <div class="step-n">You said</div>
    <div class="step-facts">before step {esc(before_step)}<br><time datetime="{esc(at)}" title="{esc(at)}">{esc(_clock(at))}</time></div>
  </div>
  <div><p class="says">{esc(event.get('text', ''))}</p>
    <p class="said-via">Sent at {esc(_clock(event.get('sent_at', '')))} with factory say {esc(task_id)}.</p></div>
</div>"""


def transcript(db: DB, home: Path, project: str, port: int | None, task_id: str, run,
               plan_links: dict[str, str] | None = None) -> str:
    plan_links = plan_links or {}
    label = _run_name(run)
    title = f"What the {_role_word(run)} did, step by step."
    task_row = db.task(task_id)
    plan_name = observe.plan_name(task_row["plan"])
    plan_href = _plan_href(plan_links, task_row["plan"], task_id) or f"/#plan-{plan_name}"
    task_href = f"/tasks/{quote(task_id, safe='')}"

    events = None
    if run["transcript"]:
        path = Path(run["transcript"])
        if path.is_file():
            try:
                events = _events(path)
            except FileNotFoundError:
                pass

    rows = observe.trace_rows(events) if events is not None else []
    facts = []
    if events is not None:
        system = next((event for event in events if event.get("type") == "system"), {})
        model = system.get("model") or run["model"]
        if model:
            facts.append(("model", str(model)))
        facts.append(("steps", str(len(rows))))
        if rows:
            tokens_in = sum(row["ctx_in"] for row in rows)
            tokens_out = sum(row["out"] for row in rows)
            thinking = sum(row["thinking"] or 0 for row in rows)
            thinking_note = (f" ({thinking:,} thinking)"
                             if any(row["thinking"] is not None for row in rows) else "")
            facts.append(("tokens", f"{_tokens(tokens_in)} in, {_tokens(tokens_out)} out{thinking_note}"))
        costs = [row["cost"] for row in rows if row["cost"] is not None]
        if costs:
            facts.append(("cost", f"${sum(costs):.2f}"))
        if rows:
            model_s = sum(row["model_s"] or 0 for row in rows)
            tools_s = sum(row["tools_s"] for row in rows)
            facts.append(("time", f"{observe.human_secs(model_s)} in the model, "
                                  f"{observe.human_secs(tools_s)} in tools"))
        mix = Counter()
        for row in rows:
            for call in row["calls"]:
                name = call.split("(")[0]
                if name:
                    mix[name] += 1
        if mix:
            facts.append(("tools", ", ".join(f"{name} {count}" for name, count in mix.most_common())))
    facts_html = "".join(f"<div><dt>{esc(name)}</dt><dd>{esc(value)}</dd></div>" for name, value in facts)
    facts_block = f'<dl class="facts">{facts_html}</dl>' if facts_html else ""

    content = f"""<div class="page-head">
  <ol class="crumbs">
    <li><a href="/">Board</a></li>
    <li><a href="{esc(plan_href)}">{esc(plan_name)}</a></li>
    <li><a href="{task_href}">{esc(task_id)}</a></li>
    <li>{esc(label)}</li>
  </ol>
  <div class="task-id"><span>{esc(label)}</span>{_outcome_span(run)}</div>
  <h1 class="task-goal">{esc(title)}</h1>
  {facts_block}
</div>
"""
    refresh = 2 if not run["ended_at"] else None
    if events is None:
        content += (f'<p class="fine">No transcript was recorded for this run. '
                    f'<a href="{task_href}">Back to {esc(task_id)}</a>.</p>\n')
        return _page(f"{task_id}, {label}", project, home, port, content, refresh=refresh)

    system = next((event for event in events if event.get("type") == "system"), None)
    human = next((event for event in events if event.get("type") == "human"), None)
    folds = []
    if system is not None:
        prompt = str(system.get("content", ""))
        folds.append(f'<details class="fold" id="t-system"><summary>What the agent was told '
                     f'({len(prompt):,} characters)</summary><pre class="result">{esc(prompt)}</pre></details>')
    if human is not None:
        message = str(human.get("content", ""))
        folds.append(f'<details class="fold" id="t-task"><summary>The task it was given '
                     f'({len(message):,} characters)</summary><pre class="result">{esc(message)}</pre></details>')
    groups = _step_groups(events)
    said = {}
    for event in events:
        if event.get("type") == "said":
            said.setdefault(event.get("before_step"), []).append(event)
    rendered = []
    for (ai, results), row in zip(groups, rows):
        rendered.extend(_said(event, task_id) for event in said.pop(row["step"], []))
        rendered.append(_step(ai, results, row))
    for pending in said.values():
        rendered.extend(_said(event, task_id) for event in pending)
    steps = "".join(rendered)
    stopped = next((event for event in events if event.get("type") == "stopped"), None)
    stopped_html = f'<p class="stopped">Stopped: {esc(stopped.get("reason", ""))}</p>' if stopped else ""
    content += f"""<section class="block" aria-labelledby="h-steps">
  <h2 id="h-steps">Steps <span class="count">{len(rows)}</span></h2>
  {''.join(folds)}
  {steps}
  {stopped_html}
</section>
"""
    return _page(f"{task_id}, {label}", project, home, port, content, refresh=refresh)


def _log_block(home: Path, task_id: str) -> str:
    try:
        lines = log_path(home, task_id).read_text(errors="replace").splitlines()[-200:]
    except FileNotFoundError:
        lines = []
    rendered = []
    for line in lines:
        match = LOG_LINE.match(line)
        if not match:
            rendered.append(esc(line))
            continue
        time, tag, text = match.groups()
        parts = [f'<span class="t">{esc(time)}</span>']
        if tag:
            parts.append(f'<span class="tag">{esc(tag)}</span>')
        parts.append(esc(text))
        rendered.append(" ".join(parts))
    log = "\n".join(rendered) if rendered else "No log yet."
    return f"""<section class="block" aria-labelledby="h-log">
  <h2 id="h-log">Log <span class="aside">Last 200 lines, follows the run</span></h2>
  <pre class="log" data-follow>{log}</pre>
</section>"""


def task(db: DB, home: Path, project: str, port: int | None, task_id: str, token: str = "",
         job: jobs.Job | None = None, plan_links: dict[str, str] | None = None,
         cfg: Config | None = None) -> str:
    plan_links = plan_links or {}
    row = db.task(task_id)
    info = status(db, row)
    contract = db.contract(task_id)
    record = None
    if cfg and cfg.land and row["pr_url"]:
        snapshot, _ = landstate.cached(db)
        record = landstate.current(db, snapshot).get(task_id)
    task_href = f"/tasks/{quote(task_id, safe='')}"
    running = row["status"] in ACTIVE and pid_alive(row["pid"])
    actions = []
    if row["status"] in ("failed", "conflict", "ci_failed", "changes_requested"):
        actions.append(_run_again(task_id))
    if row["status"] in ("queued", "failed") and not running:
        command = f'factory abandon {task_id} --note "put on hold from factory web"'
        actions.append(action_form("abandon", token, task_href, "Put on hold", command, task_id))
    if row["status"] == "abandoned":
        actions.append(action_form("requeue", token, task_href, "Take off hold",
                                   f"factory requeue {task_id}", task_id))
    if running:
        actions.append(confirm_link("stop", task_id, "Stop", f"factory stop {task_id}"))
    if (home / "worktrees" / task_id).exists() and not running:
        actions.append(confirm_link("clean", task_id, "Remove worktree", f"factory clean {task_id}", "btn-quiet"))
    plan_name = observe.plan_name(row["plan"])
    plan_href = _plan_href(plan_links, row["plan"], task_id) or f"/#plan-{plan_name}"
    runs = list(reversed(db.runs(task_id)))
    live = next((run for run in runs if run["ended_at"] is None), None)
    say = _say_box(db, task_id, token, runs, live) if running else ""
    needed_by = [r["id"] for r in db.tasks() if task_id in db.contract(r["id"]).depends_on]

    facts = []
    if contract.risk:
        facts.append(("risk", esc(contract.risk)))
    if row["attempts"]:
        facts.append(("builds", esc(row["attempts"])))
    if _cost(row):
        facts.append(("cost", esc(_cost(row))))
    if row["branch"]:
        facts.append(("branch", esc(row["branch"])))
    if row["base_ref"] and row["base_sha"]:
        facts.append(("built on", esc(f"{row['base_ref']} at {row['base_sha'][:7]}")))
    url = safe_url(row["pr_url"])
    if url:
        facts.append(("pull request", f'<a href="{esc(url)}">pull request</a>'))
    facts_html = "".join(f"<div><dt>{esc(label)}</dt><dd>{value}</dd></div>" for label, value in facts)

    content = f"""<div class="page-head">
  <ol class="crumbs">
    <li><a href="/">Board</a></li>
    <li><a href="{esc(plan_href)}">{esc(plan_name)}</a></li>
    <li>{esc(task_id)}</li>
  </ol>
  <div class="task-id"><span>{esc(task_id)}</span>{status_html(info)}<a class="thoughts-link" href="/tasks/{quote(task_id, safe='')}/thoughts">Thoughts</a></div>
  <h1 class="task-goal">{esc(contract.goal)}</h1>
  <dl class="facts">{facts_html}</dl>
</div>
{notice(job)}{_next_step(db, row, info, contract, "".join(actions), record=record, say=say)}
<div class="cols">
  {_contract_block(db, contract, needed_by, plan_links)}
  {_runs_block(runs, task_id)}
</div>
{_log_block(home, task_id)}
"""
    return _page(contract.goal, project, home, port, content, refresh=2)


def _thought_filter(name: str, label: str, values, selected: str, all_label: str) -> str:
    choices = sorted({str(value) for value in values} | ({selected} if selected else set()))
    options = [f'<option value=""{(" selected" if not selected else "")}>{esc(all_label)}</option>']
    options.extend(
        f'<option value="{esc(value)}"{" selected" if value == selected else ""}>{esc(value)}</option>'
        for value in choices
    )
    return (f'<div class="field"><label for="{name}">{esc(label)}</label>'
            f'<select id="{name}" name="{name}">{"".join(options)}</select></div>')


def _timeline_thought(group, entry, task_id: str) -> str:
    reply = str(entry.reply)
    href = (f"/tasks/{quote(task_id, safe='')}/runs/{group.run_id}"
            f"#turn-{quote(reply, safe='')}")
    token_label = (f" · {entry.thinking_tokens} thinking tokens"
                   if entry.thinking_tokens > 0 else "")
    if entry.thought.strip():
        text = entry.thought
        body = f"<p>{esc(text)}</p>"
        if len(text) > 400:
            split = text.find("\n", 400)
            if split < 0 or split > 600:
                opening = text[:600]
                split = next((index for index in range(len(opening) - 1, -1, -1)
                              if opening[index].isspace()), -1)
                if split < 0:
                    split = 600
            rest = text[split:].strip()
            if rest:
                opening = text[:split].rstrip() + "…"
                # The run id is part of the fold key: reply numbers restart in every run.
                fold_id = f"t-{group.run_id}-{reply}-thought"
                body = (f"<p>{esc(opening)}</p>"
                        f'<details class="fold" id="{esc(fold_id)}">'
                        f'<summary>The rest of the thought, {len(rest):,} characters</summary>'
                        f'<p>{esc(rest)}</p></details>')
        thought = (f'<div class="thinks"><div class="thinks-head">Thought{esc(token_label)}</div>'
                   f'{body}</div>')
    else:
        thought = (f'<div class="thinks"><div class="thinks-head">Thought{esc(token_label)}</div>'
                   '<p class="thinks-none">The model did not share its reasoning.</p></div>')

    if entry.tool_names:
        names = " → ".join(esc(name) for name in entry.tool_names)
        context = f'<p class="thought-context"><span>Tools:</span> {names}</p>'
    elif entry.reply_excerpt:
        context = (f'<p class="thought-context"><span>Reply:</span> '
                   f'{esc(entry.reply_excerpt)}</p>')
    else:
        context = ""
    return f"""<article class="thought-entry" id="thought-{group.run_id}-{esc(reply)}">
  <div class="thought-meta">
    <a class="thought-source" href="{href}">run {group.run_id} · reply {esc(reply)}</a>
    <span>role {esc(group.role)}</span><span>flow step {esc(group.step)}</span>
    <span>attempt {group.attempt}</span><span>recorded {esc(entry.recorded_at)}</span>
  </div>
  {thought}
  {context}
</article>"""


def thoughts(db: DB, home: Path, project: str, port: int | None, task_id: str,
             filters: dict[str, str] | None = None, plan_links: dict[str, str] | None = None) -> str:
    selected = {name: (filters or {}).get(name, "") for name in ("role", "step", "attempt")}
    row = db.task(task_id)
    if row is None:
        return error_page(project, home, port, "Page not found.", f"{task_id} isn't on this board")
    contract = db.contract(task_id)
    runs = db.runs(task_id)
    roles = [run["role"] for run in runs]
    steps = [run["step"] or run["role"] for run in runs]
    attempts = sorted({run["attempt"] for run in runs})
    try:
        attempt = int(selected["attempt"]) if selected["attempt"] else None
    except ValueError:
        attempt = -1                 # attempts are non-negative; an invalid filter matches nothing
    groups = observe.thought_timeline(
        db, task_id, role=selected["role"] or None, step=selected["step"] or None, attempt=attempt,
    )
    entries = [(group, entry) for group in groups for entry in group.entries]
    task_href = f"/tasks/{quote(task_id, safe='')}"
    thoughts_href = f"{task_href}/thoughts"
    plan_name = observe.plan_name(row["plan"])
    plan_href = _plan_href(plan_links or {}, row["plan"], task_id) or f"/#plan-{plan_name}"
    content = f"""<div class="page-head">
  <ol class="crumbs">
    <li><a href="/">Board</a></li>
    <li><a href="{esc(plan_href)}">{esc(plan_name)}</a></li>
    <li><a href="{task_href}">{esc(task_id)}</a></li>
    <li>Thoughts</li>
  </ol>
  <div class="task-id"><span>{esc(task_id)}</span><a class="thoughts-link" href="{task_href}">Back to task</a></div>
  <h1 class="task-goal">Thoughts for {esc(contract.goal)}</h1>
</div>
<div class="thought-filters"><form method="get" action="{thoughts_href}">
  {_thought_filter('role', 'Role', roles, selected['role'], 'All roles')}
  {_thought_filter('step', 'Flow step', steps, selected['step'], 'All flow steps')}
  {_thought_filter('attempt', 'Attempt', attempts, selected['attempt'], 'All attempts')}
  <div class="thought-filter-actions"><button class="btn" type="submit">Filter</button>
    <a class="btn btn-quiet" href="{thoughts_href}">Clear filters</a></div>
</form></div>
<section class="block thought-timeline" aria-labelledby="h-thoughts">
  <h2 id="h-thoughts">Thoughts <span class="count">{len(entries)}</span> <span class="aside">Chronological run order</span></h2>
"""
    if not entries:
        empty = "No thoughts match these filters." if any(selected.values()) else "No thoughts recorded for this task."
        content += f'  <p class="empty">{empty}</p>\n'
    content += "\n".join(_timeline_thought(group, entry, task_id) for group, entry in entries)
    for group in groups:
        if group.missing:
            content += (f'<p class="thought-missing">Run {group.run_id}: transcript unavailable or unreadable; '
                        'no thoughts from it are shown.</p>')
    content += "\n</section>\n"
    refresh = 2 if row["status"] in ACTIVE and pid_alive(row["pid"]) else None
    return _page(f"{task_id}, Thoughts", project, home, port, content, refresh=refresh)


def _menu_action(action: str, token: str, next_: str, label: str, command: str,
                 use_form: bool = True) -> str:
    if not use_form:
        return (f'<button class="item" type="button" data-action="/actions/{action}" '
                f'data-token="{esc(token)}" data-next="{esc(next_)}" title="{esc(command)}">'
                f'{esc(label)}</button>')
    return (f'<form method="post" action="/actions/{action}">'
            f'<input type="hidden" name="token" value="{esc(token)}">'
            f'<input type="hidden" name="next" value="{esc(next_)}">'
            f'<button class="item" title="{esc(command)}">{esc(label)}</button></form>')


def _promotion(db: DB) -> str:
    snapshot, _ = landstate.cached(db)
    instances = sorted(snapshot.instances.values(), key=lambda item: item.checked_at, reverse=True)
    for instance in instances:
        url = safe_url(instance.promotion_url)
        if not url or not instance.promotion_tasks:
            continue
        number = _pr_number(url)
        label = f"Open promotion #{number}" if number else "Open promotion"
        return f'<a class="item" href="{esc(url)}">{esc(label)}</a>'
    return ""


def _light(light: board_model.Light) -> str:
    css = {"on": "light", "off": "light off", "bad": "light bad"}.get(light.state, "light off")
    return f'<span title="{esc(light.detail or light.words)}"><i class="{css}"></i>{esc(light.words)}</span>'


def _header(db: DB, cfg: Config, home: Path, token: str, request_path: str,
            menu_forms: bool = True) -> str:
    state = board_model.load(db, home, cfg.land is not None, dt.datetime.now(dt.timezone.utc))
    lights = [_light(state.worker)]
    if state.landing_light is not None:
        lights.append(_light(state.landing_light))
    budget = f" of ${state.budget:.2f}" if state.budget is not None else ""
    lights.append(f'<span title="Today\'s spend">${state.spent:.2f}{budget} today</span>')
    sync = _menu_action("sync", token, request_path, "Load plans", "factory sync", menu_forms)
    status = _menu_action("status", token, request_path, "Check GitHub", "factory status --refresh", menu_forms)
    promotion = _promotion(db) if cfg.land is not None else ""
    return f"""<header class="top"><div class="wrap">
  <a class="brand" href="/">{esc(cfg.name)}</a>
  <nav class="nav" aria-label="Pages">{_board_nav(request_path)}</nav>
  <div class="lights">{''.join(lights)}</div>
  <details class="menu" id="menu"><summary aria-label="More">•••</summary><div>
    {sync}{status}<a class="item" href="/activity">Commands you ran</a>{promotion}
  </div></details>
</div></header>"""


def _board_nav(request_path: str) -> str:
    if request_path == "/":
        return ('<a href="/" aria-current="page">Board</a><a href="/plans">Plans</a>'
                '<a href="/activity">Activity</a>')
    return '<a href="/">Board</a><a href="/plans">Plans</a>'


def _frame(db: DB, cfg: Config, home: Path, token: str, request_path: str,
           title: str, content: str, refresh: int | None = None, menu_forms: bool = True) -> str:
    refresh_attr = f' data-refresh="{refresh}"' if refresh else ""
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)} · {esc(cfg.name)}</title>
<link rel="stylesheet" href="/static/style.css">
<link rel="icon" href="/static/favicon.svg" type="image/svg+xml">
<script src="/static/app.js" defer></script>
</head>
<body>
<main class="wrap"{refresh_attr}>
{content}
<footer class="foot">factory {esc(_version())}, board in {esc(home)}</footer>
</main>
{_header(db, cfg, home, token, request_path, menu_forms)}
<div class="banner" role="alert" hidden>Can’t reach factory web. This page stopped updating.</div>
</body>
</html>
"""


def _activity_notice(job: jobs.Job | None) -> str:
    if job is None:
        return ""
    if job.notice:
        # Run-start notices keep their original wording while the other pages move.
        return (f'<div class="notice notice-ok" role="status"><i class="mark"></i>'
                f'<span>{esc(job.notice)}</span><a href="/activity#job-{esc(job.id)}">View job</a></div>')
    outcome = job.outcome
    if outcome == "done":
        wording, mark = f"Done: {job.command}", "mark"
    elif outcome == "running":
        wording, mark = f"Still running: {job.command}", "mark s-live"
    else:
        wording, mark = f"Failed: {job.command}", "mark s-failed"
    return (f'<div class="notice" role="status"><i class="{mark}"></i><span>{esc(wording)}</span>'
            f'<a href="/activity#job-{esc(job.id)}">Show the command</a></div>')


def _job_item(job: jobs.Job) -> str:
    outcome = job.outcome
    try:
        started = dt.datetime.fromisoformat(job.started_at)
        if started.tzinfo is None:
            started = started.replace(tzinfo=dt.timezone.utc)
        elapsed = max(0, (dt.datetime.now(dt.timezone.utc) - started).total_seconds())
        relative = _relative(elapsed)
    except (TypeError, ValueError):
        started = None
        relative = "unknown time"
    ended = None
    if job.result and job.result.get("ended_at"):
        try:
            ended = dt.datetime.fromisoformat(str(job.result["ended_at"]))
            if ended.tzinfo is None:
                ended = ended.replace(tzinfo=dt.timezone.utc)
        except (TypeError, ValueError):
            ended = None
    duration = (observe.human_secs(max(0, (ended - started).total_seconds()))
                if started is not None and ended is not None else None)
    if outcome == "running":
        dot, state_class, state = "dot live", "t-live", "Running"
    elif outcome == "done":
        dot, state_class = "dot ok", "soft"
        state = f"Done in {duration}" if duration is not None else "Done"
    elif outcome == "lost":
        dot, state_class, state = "dot bad", "t-bad", "Stopped without a result"
    else:
        dot, state_class = "dot bad", "t-bad"
        code = outcome.removeprefix("exit ")
        state = f"Failed, exit code {code}" if outcome.startswith("exit ") else "Failed"
    open_attr = " open" if outcome != "done" else ""
    output = esc("\n".join(job.output(200)))
    stop = ""
    if outcome == "running" and job.kind == "run" and job.target:
        href = f"/confirm?action=stop&target={quote(job.target, safe='')}"
        stop = (f'<div class="links"><a href="{esc(href)}" title="factory stop {esc(job.target)}">'
                'Stop this run</a></div>')
    return (f'<details class="run job" id="job-{esc(job.id)}"{open_attr}>'
            f'<summary><i class="{dot}"></i><code>{esc(job.command)}</code>'
            f'<span class="{state_class}">{esc(state)}</span><span class="num">{esc(relative)} ago</span></summary>'
            f'<pre class="output">{output}</pre>{stop}</details>')


def activity(db: DB, cfg: Config, home: Path, token: str, request_path: str,
             job: jobs.Job | None = None) -> str:
    all_jobs = jobs.load(home)
    items = "".join(_job_item(item) for item in all_jobs)
    content = f"""{_activity_notice(job)}
<div class="head">
  <h1>Commands you ran.</h1>
  <p class="sub">Every button here runs a command. These are the last {len(all_jobs)}, newest first.</p>
</div>
<section class="block" aria-label="Commands">
<div class="attempt">{items}</div>
</section>
"""
    return _frame(db, cfg, home, token, request_path, "Commands you ran", content, refresh=2)


def confirm(db: DB, cfg: Config, home: Path, token: str, request_path: str,
            action: str, target: str, applies: bool, why: str = "",
            back=("Back to the board", "/")) -> str:
    stopping = action == "stop"
    title = f"Stop {target}?" if stopping else f"Remove {target}'s worktree?"
    command = f"factory {action} {target}"
    if stopping:
        explanation = ("Its agent stops within a few seconds and the task is marked failed. "
                       "The branch and the work so far are kept, and you can run it again.")
        label = "Stop"
        cancel = "Keep it running"
    else:
        explanation = "This removes the worktree. The task stays on the Board, ready to run again."
        label = "Remove worktree"
        cancel = "Cancel"
    if applies:
        detail = f"""<p class="crumb"><a href="{esc(back[1])}">{esc(target)}</a></p>
  <p class="sub">{esc(explanation)}</p>
  <div class="acts"><form method="post" action="/actions/{action}">
    <input type="hidden" name="token" value="{esc(token)}">
    <input type="hidden" name="target" value="{esc(target)}">
    <input type="hidden" name="next" value="{esc(back[1])}">
    <button class="btn btn-stop" title="{esc(command)}">{label}</button></form>
    <a class="btn btn-quiet" href="{esc(back[1])}">{cancel}</a></div>"""
    else:
        detail = (f'<p class="sub">{esc(why)}</p><div class="acts">'
                  f'<a class="btn btn-quiet" href="{esc(back[1])}">{esc(back[0])}</a></div>')
    content = f"""<div class="head">
  <h1>{esc(title)}</h1>
  {detail}
</div>
"""
    return _frame(db, cfg, home, token, request_path, title, content, menu_forms=applies)


def error(db: DB, cfg: Config, home: Path, token: str, request_path: str,
          title: str, message: str, back=("Back to the board", "/")) -> str:
    content = f"""<div class="head">
  <h1>{esc(title)}</h1>
  <p class="sub">{esc(message)}</p>
  <div class="acts"><a href="{esc(back[1])}">{esc(back[0])}</a></div>
</div>
"""
    return _frame(db, cfg, home, token, request_path, title, content)


def error_page(project: str, home: Path, port: int | None, title: str, message: str,
               back=("Back to the board", "/")) -> str:
    content = f"""<div class="page-head">
  <h1 class="lede">{esc(title)}</h1>
</div>
<p class="fine">{esc(message)} <a href="{esc(back[1])}">{esc(back[0])}</a>.</p>
"""
    return _page(title, project, home, port, content)
