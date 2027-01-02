"""Server-rendered pages for the local factory web interface."""

from __future__ import annotations

import datetime as dt
import html
import importlib.metadata
import json
import math
import os
import re
import time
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
NOT_LOADED = Status("Not loaded", "s-new", "not_loaded")
READY = Status("Ready", "s-ready", "ready")
WAITING = Status("Waiting", "s-waiting", "waiting")
COUNT_ORDER = ("pr_open", "conflict", "ci_failed", "changes_requested", "running", "failed", "gone",
               "ready", "waiting", "abandoned", "not_loaded")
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
    "not_loaded": "not loaded",
}
NEEDS_ORDER = {"gone": 0, "failed": 1, "conflict": 2, "ci_failed": 3, "changes_requested": 4, "pr_open": 5}
STEP = re.compile(r"(\S+)#(\d+) step (\d+)/(\d+)")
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
                target: str | None = None, btn: str = "btn",
                form_class: str | None = "inline") -> str:
    target_field = (f'<input type="hidden" name="target" value="{esc(target)}">'
                    if target is not None else "")
    class_attr = f' class="{esc(form_class)}"' if form_class is not None else ""
    return f"""<form{class_attr} method="post" action="/actions/{esc(action)}">
  <input type="hidden" name="token" value="{esc(token)}">{target_field}<input type="hidden" name="next" value="{esc(next_)}">
  <button class="{esc(btn)}" title="{esc(title)}">{esc(label)}</button>
</form>"""


def confirm_link(action: str, target: str, label: str, title: str, btn: str = "btn-danger") -> str:
    href = f"/confirm?action={quote(action, safe='')}&target={quote(target, safe='')}"
    classes = btn if btn.split(maxsplit=1)[0] == "item" else f"btn {btn}"
    return (f'<a class="{esc(classes)}" title="{esc(title)}" href="{esc(href)}">'
            f'{esc(label)}</a>')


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


NEED_MARKS = {
    "you": "s-pr",
    "pr_open": "s-pr",
    "conflict": "s-attn",
    "ci_failed": "s-attn",
    "changes_requested": "s-attn",
    "failed": "s-failed",
    "gone": "s-failed",
    "bad": "s-failed",
    "off": "s-failed",
}
NEED_WORDS = {
    "gone": "stopped working",
    "failed": "failed",
    "conflict": "has conflicts",
    "ci_failed": "fails CI",
    "changes_requested": "has a review to address",
}


def _column_age(seconds: float | None) -> str:
    seconds = max(0, int(seconds or 0))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    if seconds < 86400:
        return f"{seconds // 3600}h"
    return f"{seconds // 86400}d"


def _run_link(task_id: str, item: bool = False) -> str:
    href = f"/run?task={quote(task_id, safe='')}"
    class_ = "item" if item else "btn"
    return (f'<a class="{class_}" href="{esc(href)}" title="factory run {esc(task_id)}">'
            'Run again</a>')


def _need_row(db: DB, need: board_model.Need, token: str) -> str:
    task = db.task(need.key)
    key = need.key
    mark = NEED_MARKS.get(need.state, "s-waiting")
    if task is not None:
        words = NEED_WORDS.get(need.state, "needs you")
        title = (f'<a href="/tasks/{quote(key, safe="")}">{esc(key)}</a> '
                 f'{esc(words)}')
    else:
        title = esc(need.title)

    age = ""
    if need.since:
        seconds = seconds_since(need.since)
        age = (f' <span><time datetime="{esc(need.since)}" title="{esc(need.since)}">'
               f'{esc(_relative(seconds))} ago</time></span>')
    more = ""
    if need.full:
        more = (f'<details class="more" id="why-{esc(key)}"><summary>Show the error</summary>'
                f'<pre class="output">{esc(need.full)}</pre></details>')
    blocks = ""
    if need.blocks:
        links = ", ".join(f'<a href="/tasks/{quote(task_id, safe="")}">{esc(task_id)}</a>'
                          for task_id in need.blocks)
        blocks = f'<p class="why">Blocks {links}</p>'

    action = ""
    menu = []
    url = safe_url(need.url)
    if key == "landing":
        action = ('<span class="cmd"><code>factory land --watch</code>'
                  '<button class="copy" type="button" hidden>Copy</button></span>')
    elif key == "trunk":
        if url:
            action = f'<a class="btn" href="{esc(url)}">Failed check</a>'
    elif task is not None:
        running_states = {"failed", "conflict", "ci_failed", "changes_requested"}
        if need.state in running_states:
            action = _run_link(key)
            task_url = safe_url(task["pr_url"])
            if task_url:
                number = _pr_number(task["pr_url"])
                label = f"Open pull request #{number}" if number else "Open pull request"
                menu.append(f'<a class="item" href="{esc(task_url)}">{esc(label)}</a>')
        elif need.state == "gone":
            action = action_form("status", token, "/", "Check GitHub", "factory status --refresh",
                                 form_class=None)
        elif need.state in ("you", "pr_open"):
            if url:
                number = _pr_number(need.url)
                label = f"Open #{number}" if number else "Open pull request"
                action = f'<a class="btn" href="{esc(url)}">{esc(label)}</a>'
            if need.command.startswith("factory run "):
                menu.append(_run_link(key, item=True))
        if task["status"] == "failed" and need.state in running_states | {"you", "pr_open"}:
            command = f'factory abandon {key} --note "put on hold from factory web"'
            menu.append(_menu_action("abandon", token, "/", "Put on hold", command, target=key))
    menu_html = ""
    if menu:
        menu_html = (f'<details class="menu" id="do-{esc(key)}">'
                     '<summary aria-label="More actions">•••</summary>'
                     f'<div>{"".join(menu)}</div></details>')

    return f'''<li class="row">
  <i class="mark {mark}"></i>
  <div>
    <h3>{title}{age}</h3>
    <p class="why">{esc(need.reason)}</p>
    {more}{blocks}
  </div>
  <div class="acts">{action}{menu_html}</div>
</li>'''


def _started_seconds(started: str | None, now: dt.datetime) -> float | None:
    if not started:
        return None
    try:
        at = dt.datetime.fromisoformat(started.replace("Z", "+00:00"))
        if at.tzinfo is None:
            at = at.replace(tzinfo=dt.timezone.utc)
        return max(0, (now - at.astimezone(dt.timezone.utc)).total_seconds())
    except (TypeError, ValueError):
        return None


def _running_line(run: board_model.Running, now: dt.datetime) -> str:
    words = run.words + (f" on {run.where}" if run.where else "")
    activity_title = f' title="{esc(run.activity)}"' if run.activity else ""
    first = f'<span{activity_title}>{esc(words)}</span>'
    meter = ""
    if isinstance(run.used, int) and isinstance(run.limit, int):
        second = f'<span>{run.used} of {run.limit} steps</span>'
        meter = (f'<progress class="meter" value="{run.used}" max="{run.limit}" '
                 f'aria-label="{run.used} of {run.limit} steps"></progress>')
    else:
        second = f'<span>{esc(run.activity)}</span>' if run.activity else ""
    age = _column_age(_started_seconds(run.started, now)) if run.started else ""
    cost = f"${run.cost:.2f}" if run.cost is not None else ""
    stop = confirm_link("stop", run.id, "Stop", f"factory stop {run.id}", "btn-quiet")
    return f'''<li class="row running">
  <i class="mark s-live"></i>
  <div><h3><a href="/tasks/{quote(run.id, safe='')}">{esc(run.id)}</a></h3><p class="goal" title="{esc(run.goal)}">{esc(run.goal)}</p></div>
  <div class="stage">{first}{second}{meter}</div>
  <span class="num">{esc(age)}</span><span class="num">{esc(cost)}</span>
  <div class="acts">{stop}</div>
</li>'''


def _landing_line(entry: board_model.Landing) -> str:
    reason = entry.reason or ""
    if entry.after:
        detail = f"Lands after {entry.after}."
        if reason and entry.after not in reason:
            detail += f" {reason}"
    else:
        detail = reason
    action = ""
    url = safe_url(entry.url)
    if url:
        number = entry.number or _pr_number(entry.url)
        label = f"Open #{number}" if number else "Open pull request"
        action = f'<a class="btn" href="{esc(url)}">{esc(label)}</a>'
    return f'''<li class="row">
  <i class="mark s-pr"></i>
  <div><h3><a href="/tasks/{quote(entry.id, safe='')}">{esc(entry.id)}</a></h3><p>{esc(detail)}</p></div>
  <div class="acts">{action}</div>
</li>'''


def _task_line(db: DB, row, info: Status) -> str:
    goal = _goal(db, row)
    return (f'<li class="task"><i class="mark {info.css}"></i>'
            f'<a href="/tasks/{quote(row["id"], safe="")}">{esc(row["id"])}</a>'
            f'<span class="goal" title="{esc(goal)}">{esc(goal)}</span>'
            f'<span class="soft">{esc(info.word)}</span>'
            f'<span class="num cost">{esc(_cost(row))}</span></li>')


def _plan_line(db: DB, cfg: Config, plan: board_model.Plan,
               plan_links: dict[str, str]) -> str:
    rows = [db.task(task_id) for task_id, _state in plan.cells]
    rows = [row for row in rows if row is not None]
    infos = [status(db, row) for row in rows]
    _counts_text, aria = _counts(rows, infos)
    marks = "".join(
        f'<i class="mark {info.css}" title="{esc(row["id"])}: {esc(info.word)}"></i>'
        for row, info in zip(rows, infos))
    href = plan_links.get(plan.path)
    name = (f'<b><a href="{esc(href)}">{esc(plan.name)}</a></b>' if href
            else f'<b>{esc(plan.name)}</b>')
    board = board_plan(db, cfg, plan.name, rows)
    run = (f'<a class="btn btn-quiet go" href="/run?plan={quote(plan.name, safe="")}" '
           f'title="factory run {esc(plan.name)}">Run</a>'
           if any(scheduler.startable(db, board, row["id"], set()) for row in rows)
           else "<span></span>")
    tasks = "".join(_task_line(db, row, info) for row, info in zip(rows, infos))
    return f'''<details id="plan-{esc(plan.name)}">
  <summary class="plan">{name}<span class="strip" role="img" aria-label="{esc(aria)}">{marks}</span><span class="num">{plan.merged} of {len(plan.cells)}</span><span class="num cost">{esc(_plan_cost(rows))}</span>{run}</summary>
  <ul class="tasks">{tasks}</ul>
</details>'''


def board(db: DB, cfg: Config, home: Path, token: str = "",
          job: jobs.Job | None = None, plan_links: dict[str, str] | None = None,
          state: board_model.Board | None = None) -> str:
    plan_links = plan_links or {}
    if state is None:
        state = board_model.load(db, home, cfg.land is not None, dt.datetime.now(dt.timezone.utc))
    now = dt.datetime.now(dt.timezone.utc)
    empty = not state.plans and not state.finished
    needs = len(state.needs)
    if empty:
        heading, title = "No tasks yet.", "No tasks yet"
    elif not needs:
        heading, title = "Nothing needs you.", "Nothing needs you"
    else:
        heading = f"{needs} thing{'s' if needs != 1 else ''} need{'s' if needs == 1 else ''} you."
        title = f"{needs} need{'s' if needs == 1 else ''} you"
    sub = []
    if state.running:
        count = len(state.running)
        sub.append(f"{count} task{'s are' if count != 1 else ' is'} running")
    if state.landing:
        count = len(state.landing)
        sub.append(f"{count} pull request{'s are' if count != 1 else ' is'} waiting to land")
    sub_html = f'<p class="sub">{esc(" and ".join(sub))}.</p>' if sub else ""
    content = f'''{_activity_notice(job)}
<div class="head">
  <h1>{esc(heading)}</h1>
  {sub_html}
</div>
'''
    if empty:
        content += ('<p class="soft">Load your plans with factory sync.</p>\n'
                    + action_form("sync", token, "/", "Load plans", "factory sync", form_class=None)
                    + "\n")
        return _frame(db, cfg, home, token, "/", title, content, refresh=2,
                      state=state, current="board")

    if state.needs:
        rows = "".join(_need_row(db, need, token) for need in state.needs)
        content += f'<section class="block" aria-label="Needs you"><ul class="rows">{rows}</ul></section>\n'
    if state.running:
        rows = "".join(_running_line(run, now) for run in state.running)
        content += f'''<section class="block" aria-labelledby="h-run">
  <h2 id="h-run">Running <span>{len(state.running)}</span></h2>
  <ul class="rows">{rows}</ul>
</section>
'''
    if state.landing:
        rows = "".join(_landing_line(entry) for entry in state.landing)
        content += f'''<section class="block" aria-labelledby="h-landing">
  <h2 id="h-landing">Landing <span>{len(state.landing)}</span></h2>
  <ul class="rows">{rows}</ul>
</section>
'''
    if state.next:
        chips = "".join(f'<a href="/tasks/{quote(task_id, safe="")}"><i class="mark s-ready"></i>{esc(task_id)}</a>'
                        for task_id in state.next)
        content += f'''<section class="block" aria-labelledby="h-next">
  <h2 id="h-next">Next <span>{len(state.next)}, when a slot is free</span></h2>
  <div class="chips">{chips}</div>
</section>
'''
    if state.plans or state.finished:
        finished = (f'<a href="/plans#finished">{len(state.finished)} finished</a>'
                    if state.finished else "")
        plans = "".join(_plan_line(db, cfg, plan, plan_links) for plan in state.plans)
        content += f'''<section class="block" aria-labelledby="h-plans">
  <h2 id="h-plans">Plans <span>{len(state.plans)} open</span>{finished}</h2>
  <div class="plans">{plans}</div>
</section>
'''
    return _frame(db, cfg, home, token, "/", title, content, refresh=2,
                  state=state, current="board")


def _code(text: str) -> str:
    """Escape prose, then render its backtick-delimited spans as code."""
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", esc(text))


def _state_heading(db: DB, row, info: Status, record: handoff.Handoff | None,
                   now: dt.datetime) -> str:
    """The task's state as the words that follow its id in the heading."""
    if info.kind == "gone":
        return "stopped working"
    words = {
        "failed": "failed",
        "conflict": "has conflicts",
        "ci_failed": "fails CI",
        "changes_requested": "has a review to address",
        "merged": "is merged",
        "abandoned": "is on hold",
    }
    if info.kind in words:
        return words[info.kind]
    if row["status"] in ACTIVE and pid_alive(row["pid"]):
        live = next((run for run in reversed(db.runs(row["id"]))
                     if run["outcome"] is None), None)
        step = (board_model._step_words(live["role"], live["step"]) if live is not None
                else board_model._status_words(row["status"]))
        return "is " + step[:1].lower() + step[1:]
    if row["status"] == "queued":
        if db.ready(row["id"]):
            return "is ready to run"
        claim = board_model._live_claim(row, now)
        if claim is not None:
            return f"is running on {claim['host']}"
        contract = db.contract(row["id"])
        _, unmet = db.deps(contract)
        ids = [item.split(" (", 1)[0] for item in unmet]
        return f"is waiting for {', '.join(ids)}"
    if info.kind == "pr_open":
        if record is not None and record.state == "you":
            return "needs your review" if record.code == "review" else "needs you"
        return "is waiting to land"
    return info.word


def _task_menu(home: Path, row, info: Status, token: str,
               record: handoff.Handoff | None, running: bool) -> str:
    """The secondary actions, without dropping any action the old page offered."""
    task_id = row["id"]
    task_href = f"/tasks/{quote(task_id, safe='')}"
    items = []
    if not running and (row["status"] == "queued" or info.kind == "failed"):
        command = f'factory abandon {task_id} --note "put on hold from factory web"'
        items.append(_menu_action("abandon", token, task_href, "Put on hold", command,
                                  target=task_id))
    url = safe_url(row["pr_url"])
    if url:
        number = _pr_number(url)
        label = f"Open pull request #{number}" if number else "Open pull request"
        items.append(f'<a class="item" href="{esc(url)}">{esc(label)}</a>')
    if (info.kind == "pr_open" and record is not None
            and re.search(r"\bfactory run\b", record.next_step or "")):
        items.append(_run_link(task_id, item=True))
    if not running and (home / "worktrees" / task_id).exists():
        items.append(confirm_link("clean", task_id, "Remove worktree",
                                  f"factory clean {task_id}", "item bad"))
    if not items:
        return ""
    return (f'<details class="menu" id="do-more"><summary aria-label="More actions">•••</summary>'
            f'<div>{"".join(items)}</div></details>')


def _task_panel(db: DB, home: Path, row, info: Status, token: str, runs,
                live, record: handoff.Handoff | None, now: dt.datetime) -> str:
    """What to do next, or the live progress and message box."""
    task_id = row["id"]
    task_href = f"/tasks/{quote(task_id, safe='')}"
    running = row["status"] in ACTIVE and pid_alive(row["pid"])
    if running:
        current = next((run for run in reversed(runs) if run["outcome"] is None), live)
        step = (board_model._step_words(current["role"], current["step"])
                if current is not None else board_model._status_words(row["status"]))
        stage = board_model.activity(row["activity"] or "") or step
        match = STEP.fullmatch(row["progress"] or "")
        elapsed = _relative(seconds_since(live["started_at"] if live is not None else row["started_at"]))
        if match:
            _, _, used, limit = match.groups()
            detail = f"{used} of {limit} steps, {elapsed}"
            meter = (f'<progress class="meter" value="{used}" max="{limit}" '
                     f'aria-label="{used} of {limit} steps"></progress>')
        else:
            detail, meter = elapsed, ""
        say = _say_box(db, task_id, token, runs, live)
        return f"""<section class="do" aria-label="Now">
  <div class="stage"><span>{esc(stage)}</span><span>{esc(detail)}</span>{meter}</div>
  {say}
</section>"""

    # Ready, waiting and merged tasks have no next-step panel. Their actions,
    # when they have any, sit in the heading instead.
    if info.kind == "merged" or row["status"] == "queued":
        return ""

    next_step = {
        "failed": "Read why it failed, then run it again. A new run starts a fresh build.",
        "conflict": "Its pull request has conflicts with its base. Run it again to rebase and resolve the conflicts.",
        "ci_failed": "Its pull request fails CI. Run it again to fix the failing checks.",
        "changes_requested": "Its review asked for changes. Run it again to address the review.",
        "abandoned": "Plan runs skip it until you take it off hold.",
        "pr_open": "Every gate passed. Merging is your approval.",
    }.get(info.kind)
    if info.kind == "gone":
        next_step = "Its process ended without a result. Check GitHub, then run it again."
    if next_step is None:
        next_step = observe.detail(db, row)

    main = ""
    if info.kind == "gone":
        main = action_form("status", token, task_href, "Check GitHub", "factory status --refresh",
                           task_id, "btn-main", form_class=None)
    elif info.kind in ("failed", "conflict", "ci_failed", "changes_requested"):
        url = f"/run?task={quote(task_id, safe='')}"
        main = (f'<a class="btn btn-main" href="{url}" '
                f'title="factory run {esc(task_id)}">Run again</a>')
    elif info.kind == "pr_open":
        url = safe_url(row["pr_url"])
        if url:
            number = _pr_number(url)
            main = f'<a class="btn btn-main" href="{esc(url)}">Open {esc(f"#{number}" if number else "the pull request")}</a>'
    elif info.kind == "abandoned":
        main = action_form("requeue", token, task_href, "Take off hold", f"factory requeue {task_id}",
                           task_id, "btn-main", form_class=None)

    reason = ""
    if record is not None:
        if record.next_step and (record.state == "you" or info.kind == "pr_open"):
            next_step = record.next_step
        blocks = ""
        if record.blocks:
            links = ", ".join(f'<a href="/tasks/{quote(block, safe="")}">{esc(block)}</a>'
                              for block in record.blocks)
            blocks = f"<br>Blocks {links}"
        reason = f"<p>{_code(record.reason)}{blocks}</p>" if record.reason or blocks else ""
    note = ""
    if info.kind in ("failed", "conflict", "ci_failed", "changes_requested") and row["note"]:
        note = f'<pre class="output">{esc(row["note"])}</pre>'
    menu = _task_menu(home, row, info, token, record, running=False)
    actions = f'<div class="acts">{main}{menu}</div>' if main or menu else ""
    return f"""<section class="do" aria-label="What to do">
  <p>{_code(next_step)}</p>
  {actions}
  {reason}
  {note}
</section>"""


def _points(items, code: bool = False, plan_links: dict[str, str] | None = None) -> str:
    points = []
    for item in items:
        body = _code(str(item)) if code else esc(str(item))
        if plan_links:
            match = re.match(r"(?P<path>[^:#]+\.md)(?P<anchor>#[-\w]+)?(?P<rest>:\s*.*)?$", str(item))
            if match and match.group("path") in plan_links:
                href = plan_links[match.group("path")] + (match.group("anchor") or "")
                body = (f'<a href="{esc(href)}">{esc(match.group("path") + (match.group("anchor") or ""))}</a>'
                        + esc(match.group("rest") or ""))
        points.append(f"<li>{body}</li>")
    return "".join(points)


def _dependency(db: DB, task_id: str) -> tuple[str, str]:
    row = db.task(task_id)
    word = status(db, row).word.lower() if row is not None else "not in factory"
    summary = f"{task_id}, {word}"
    item = (f'<li><a href="/tasks/{quote(task_id, safe="")}">{esc(task_id)}</a>, '
            f"{esc(word)}</li>")
    return summary, item


def _fold(id_: str, title: str, summary: str, inner: str) -> str:
    return f"""<details class="fold" id="{esc(id_)}"><summary><b>{esc(title)}</b><span class="soft">{esc(summary)}</span></summary>
  <div>{inner}</div>
</details>"""


def _contract_block(db: DB, contract, needed_by: list[str], plan_links: dict[str, str]) -> str:
    """The contract and its two dependency directions as quiet folds."""
    count = len(contract.acceptance)
    exclusions = len(contract.non_goals)
    checks = len(contract.verification)
    summary = (f"{count} condition{'s' if count != 1 else ''}, "
               f"{exclusions} exclusion{'s' if exclusions != 1 else ''}, "
               f"{checks} check{'s' if checks != 1 else ''}")
    inner = f'<h3>Done when</h3><ul class="points">{_points(contract.acceptance, code=True)}</ul>'
    if contract.non_goals:
        inner += f'<h3>Not part of this</h3><ul class="points">{_points(contract.non_goals, code=True)}</ul>'
    if contract.verification:
        commands = "".join(f"<li><code>{esc(command)}</code></li>" for command in contract.verification)
        inner += f'<h3>Checked by</h3><ul class="points">{commands}</ul>'
    if contract.spec_refs:
        inner += f'<h3>Read first</h3><ul class="points">{_points(contract.spec_refs, plan_links=plan_links)}</ul>'
    folds = [_fold("contract", "Contract", summary, inner)]

    waits = [_dependency(db, task_id) for task_id in contract.depends_on]
    waits_summary = ", ".join(item[0] for item in waits) if waits else "Nothing"
    waits_inner = f'<ul class="points">{"".join(item[1] for item in waits)}</ul>'
    folds.append(_fold("waits-for", "Waits for", waits_summary, waits_inner))

    needed = [_dependency(db, task_id) for task_id in needed_by]
    needed_summary = ", ".join(item[0] for item in needed) if needed else "No task"
    needed_inner = f'<ul class="points">{"".join(item[1] for item in needed)}</ul>'
    folds.append(_fold("needed-by", "Needed by", needed_summary, needed_inner))
    return "".join(folds)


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
    """The transcript pages' run label (kept distinct from the task row's step name)."""
    if run["role"] == "build":
        return f"build {run['attempt']}"
    name = run["step"] or run["role"]
    return f"{name}, build {run['attempt']}" if run["attempt"] else name


def _outcome_span(run) -> str:
    """The old run/transcript pages' outcome badge."""
    ended_at = run["ended_at"]
    outcome = run["outcome"] or ("running" if not ended_at else "finished")
    first = outcome.split(maxsplit=1)[0] if outcome else ""
    outcome_class = ("o-live" if not ended_at else "o-good" if first in GOOD_OUTCOMES else
                     "o-bad" if first in BAD_OUTCOMES else "")
    class_ = f" {outcome_class}" if outcome_class else ""
    return f'<span class="outcome{class_}">{esc(outcome)}</span>'


def _run_step_name(run) -> str:
    names = {"plan": "Plan", "test": "Tests", "build": "Build", "review": "Review",
             "security": "Security", "pr": "Pull request"}
    if run["role"] == "verify":
        return "Gates" if run["step"] == "gates" else "Verify"
    if run["role"] in names:
        return names[run["role"]]
    name = str(run["step"] or run["role"]).replace("-", " ").replace("_", " ")
    return name[:1].upper() + name[1:]


def _run_row(run, task_id: str, open_: bool) -> str:
    live = run["ended_at"] is None
    raw = str(run["outcome"] or "")
    bad = raw.split(maxsplit=1)[0] in BAD_OUTCOMES if raw else False
    dot = "live" if live else "bad" if bad else "ok"
    outcome = "Running" if live else board_model.outcome(run) or "Finished"
    outcome_class = ' class="t-live"' if live else ' class="t-bad"' if bad else ""
    model = str(run["model"] or "")
    title = f' title="{esc(model)}"' if model else ""
    started = dt.datetime.fromisoformat(run["started_at"])
    ended = dt.datetime.fromisoformat(run["ended_at"]) if run["ended_at"] else None
    duration = (ended - started).total_seconds() if ended else seconds_since(run["started_at"])
    cost = f"${run['cost_usd']:.2f}" if run["cost_usd"] is not None else ""
    cells = (f'<i class="dot {dot}"></i><b>{esc(_run_step_name(run))}</b>'
             f'<span{outcome_class}>{esc(outcome)}</span>'
             f'<span class="soft model"{title}>{esc(model.rsplit("/", 1)[-1])}</span>'
             f'<span class="num">{esc(_column_age(duration))}</span>'
             f'<span class="num cost">{cost}</span>')
    transcript = ""
    if run["transcript"] and Path(run["transcript"]).is_file():
        href = f"/tasks/{quote(task_id, safe='')}/runs/{run['id']}"
        transcript = f'<div class="links"><a href="{href}">Read the transcript</a></div>'
    report = f'<pre class="output">{esc(run["report"])}</pre>' if run["report"] else ""
    if not transcript and not report:
        return f'<div class="run"><div class="line">{cells}</div></div>'
    opened = " open" if open_ else ""
    return f"""<details class="run" id="run-{run['id']}"{opened}><summary>{cells}</summary>
  {transcript}
  {report}
</details>"""


def _opened_or_merged(run) -> bool:
    first = str(run["outcome"] or "").split(maxsplit=1)[0:1]
    return ((run["role"] == "pr" and first == ["opened"])
            or (run["role"] == "land" and run["step"] == "merge")
            or run["role"] == "merge")


def _build_groups(runs):
    """Group an oldest-first run list into newest-first builds."""
    groups, group = [], []
    last_attempt = 0
    boundary = False
    for run in runs:
        attempt = int(run["attempt"] or 0)
        has_attempt = any(int(item["attempt"] or 0) for item in group)
        if group and (boundary or (attempt and last_attempt and attempt != last_attempt and has_attempt)):
            groups.append(group)
            group = []
            boundary = False
        group.append(run)
        if attempt:
            last_attempt = attempt
        boundary = _opened_or_merged(run)
    if group:
        groups.append(group)
    return list(reversed(groups))


def _runs_block(runs, task_id: str, base_ref: str) -> str:
    heading = (f'<h2 id="h-runs">What happened <a href="/tasks/{quote(task_id, safe="")}/thoughts">'
               "Read its thoughts</a></h2>")
    if not runs:
        return (f'<section class="block" aria-labelledby="h-runs">{heading}'
                '<p class="soft">Nothing has run yet.</p></section>')
    newest_bad = next((run["id"] for run in reversed(runs)
                       if str(run["outcome"] or "").split(maxsplit=1)[0:1]
                       and str(run["outcome"] or "").split(maxsplit=1)[0] in BAD_OUTCOMES), None)
    groups_html = []
    for group in _build_groups(runs):
        family = [run for run in group if run["role"] in ("plan", "test", "build")]
        attempt = next((int(run["attempt"] or 0) for run in reversed(family) if run["attempt"]), 0)
        label = f"Build {attempt}" if attempt else f"Moved onto a newer {base_ref}"
        age = seconds_since(group[0]["started_at"])
        suffix = "now" if age < 60 else f"{_relative(age)} ago"
        rows = "".join(_run_row(run, task_id, run["id"] == newest_bad) for run in group)
        groups_html.append(f'<div class="attempt"><h3>{esc(label)}, {esc(suffix)}</h3>{rows}</div>')
    return (f'<section class="block" aria-labelledby="h-runs">{heading}'
            f'{"".join(groups_html)}</section>')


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
    latest = live or next((run for run in reversed(runs) if run["role"] in ROLE_WORDS), None)
    role = _role_word(latest) if latest is not None else "agent"
    task_href = f"/tasks/{quote(task_id, safe='')}"
    by_id = {run["id"]: run for run in runs}
    items = []
    for message in db.run_messages(task_id):
        if message["dropped_at"]:
            fate, class_ = "Not delivered: the run ended first", "fate"
        elif message["delivered_at"]:
            received = by_id.get(message["run_id"])
            label = _role_word(received) if received is not None else "agent"
            fate, class_ = f"The {label} read it before step {message['before_step']}", "fate"
        else:
            fate, class_ = "Waiting for the next step", "fate waiting"
        sent_at = message["sent_at"]
        items.append(f"""<li><span>{esc(_clock(sent_at))}</span>
  <span>{esc(message['text'])}</span><span class="{class_}">{esc(fate)}</span></li>""")
    messages = (f'<ol class="messages" aria-label="Your messages to this run">{"".join(items)}</ol>'
                if items else "")
    stop = confirm_link("stop", task_id, "Stop", f"factory stop {task_id}", "btn-quiet")
    return f"""<form class="say" method="post" action="/actions/say">
  <input type="hidden" name="token" value="{esc(token)}">
  <input type="hidden" name="target" value="{esc(task_id)}">
  <input type="hidden" name="next" value="{esc(task_href)}">
  <label for="say-{esc(task_id)}">Tell the {esc(role)}</label>
  <textarea id="say-{esc(task_id)}" name="message" maxlength="4000" required></textarea>
  <div class="acts"><button class="btn btn-main" type="submit" title="factory say {esc(task_id)} MESSAGE">Send</button>{stop}</div>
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


def _log_block(home: Path, task_id: str, running: bool) -> str:
    path = log_path(home, task_id)
    try:
        lines = path.read_text(errors="replace").splitlines()[-200:]
        age = _relative(max(0, time.time() - path.stat().st_mtime))
        summary = "following" if running else f"last line {age} ago"
    except FileNotFoundError:
        lines = []
        summary = "following" if running else "No log yet"
    log = esc("\n".join(lines)) if lines else "No log yet."
    inner = f'<pre class="output" data-follow>{log}</pre>'
    return _fold("log", "Log", summary, inner)


def task(db: DB, home: Path, project: str, port: int | None, task_id: str, token: str = "",
         job: jobs.Job | None = None, plan_links: dict[str, str] | None = None,
         cfg: Config | None = None, request_path: str | None = None) -> str:
    plan_links = plan_links or {}
    cfg = cfg or config.load(home)
    row = db.task(task_id)
    info = status(db, row)
    contract = db.contract(task_id)
    record = None
    if cfg.land and row["pr_url"]:
        snapshot, _ = landstate.cached(db)
        record = landstate.current(db, snapshot).get(task_id)
    task_href = f"/tasks/{quote(task_id, safe='')}"
    request_path = request_path or task_href
    now = dt.datetime.now(dt.timezone.utc)
    runs = db.runs(task_id)
    live = next((run for run in reversed(runs) if run["ended_at"] is None), None)
    running = row["status"] in ACTIVE and pid_alive(row["pid"])
    if not running:
        live = None
    needed_by = [r["id"] for r in db.tasks() if task_id in db.contract(r["id"]).depends_on]

    heading = _state_heading(db, row, info, record, now)
    panel = _task_panel(db, home, row, info, token, runs, live, record, now)
    head_actions = ""
    if not panel:
        main = ""
        if info.kind == "ready":
            href = f"/run?task={quote(task_id, safe='')}"
            main = (f'<a class="btn btn-main" href="{href}" title="factory run {esc(task_id)}">Run</a>')
        menu = _task_menu(home, row, info, token, record, running=False)
        if main or menu:
            head_actions = f'<div class="acts">{main}{menu}</div>'

    plan_name = observe.plan_name(row["plan"])
    plan_href = _plan_href(plan_links, row["plan"], task_id) or f"/#plan-{plan_name}"
    facts = []
    cost = _cost(row)
    if cost:
        facts.append(("Cost", esc(cost)))
    if contract.risk:
        facts.append(("Risk", esc(contract.risk)))
    url = safe_url(row["pr_url"])
    if url:
        number = _pr_number(url)
        label = f"#{number}" if number else "Open pull request"
        facts.append(("Pull request", f'<a href="{esc(url)}">{esc(label)}</a>'))
    if row["branch"]:
        facts.append(("Branch", esc(row["branch"])))
    if row["base_ref"] and row["base_sha"]:
        facts.append(("Built on", esc(f"{row['base_ref']} at {row['base_sha'][:7]}")))
    facts_html = "".join(f"<div><dt>{esc(label)}</dt><dd>{value}</dd></div>" for label, value in facts)
    reference = (_contract_block(db, contract, needed_by, plan_links)
                 + _log_block(home, task_id, running))
    content = f"""{_activity_notice(job)}
<div class="head">
  <p class="crumb"><a href="{esc(plan_href)}">{esc(plan_name)}</a></p>
  <h1>{esc(f"{task_id} {heading}.")}</h1>
  <p class="sub">{esc(contract.goal)}</p>
  <dl class="facts">{facts_html}</dl>
  {head_actions}
</div>
{panel}
{_runs_block(runs, task_id, row["base_ref"] or "base")}
<section class="block" aria-label="Reference">{reference}</section>
"""
    return _frame(db, cfg, home, token, request_path, f"{task_id} {heading}", content, refresh=2)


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
                 use_form: bool = True, target: str | None = None) -> str:
    if not use_form:
        return (f'<button class="item" type="button" data-action="/actions/{action}" '
                f'data-token="{esc(token)}" data-next="{esc(next_)}" title="{esc(command)}">'
                f'{esc(label)}</button>')
    target_field = (f'<input type="hidden" name="target" value="{esc(target)}">'
                    if target is not None else "")
    return (f'<form method="post" action="/actions/{action}">'
            f'<input type="hidden" name="token" value="{esc(token)}">{target_field}'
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
            menu_forms: bool = True, state: board_model.Board | None = None,
            current: str | None = None) -> str:
    if state is None:
        state = board_model.load(db, home, cfg.land is not None, dt.datetime.now(dt.timezone.utc))
    lights = [_light(state.worker)]
    if state.landing_light is not None:
        lights.append(_light(state.landing_light))
    budget = f" of ${state.budget:.2f}" if state.budget is not None else ""
    lights.append(f'<span title="Today\'s spend">${state.spent:.2f}{budget} today</span>')
    sync = _menu_action("sync", token, request_path, "Load plans", "factory sync", menu_forms)
    status = _menu_action("status", token, request_path, "Check GitHub", "factory status --refresh", menu_forms)
    promotion = _promotion(db) if cfg.land is not None else ""
    board_current = ' aria-current="page"' if current == "board" else ""
    plans_current = ' aria-current="page"' if current == "plans" else ""
    return f"""<header class="top"><div class="wrap">
  <a class="brand" href="/">{esc(cfg.name)}</a>
  <nav class="nav" aria-label="Pages"><a href="/"{board_current}>Board</a><a href="/plans"{plans_current}>Plans</a></nav>
  <div class="lights">{''.join(lights)}</div>
  <details class="menu" id="menu"><summary aria-label="More">•••</summary><div>
    {sync}{status}<a class="item" href="/activity">Commands you ran</a>{promotion}
  </div></details>
</div></header>"""


def _frame(db: DB, cfg: Config, home: Path, token: str, request_path: str,
           title: str, content: str, refresh: int | None = None, menu_forms: bool = True,
           state: board_model.Board | None = None, current: str | None = None) -> str:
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
{_header(db, cfg, home, token, request_path, menu_forms, state=state, current=current)}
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
