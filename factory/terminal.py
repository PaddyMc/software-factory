"""Render the shared board for a terminal, with no terminal-specific dependencies."""

from __future__ import annotations

import datetime as dt
import os
import re
import shutil
import textwrap
from dataclasses import dataclass, field
from pathlib import Path

from . import board
from .contracts import ContractError, plan_order
from .db import ACTIVE, DB


@dataclass(frozen=True)
class Style:
    colour: bool
    links: bool
    columns: int
    # Directly constructed styles predate the tty distinction: colour implies a terminal,
    # while a colourless one is treated as a pipe. detect() records it explicitly.
    tty: bool | None = field(default=None, compare=False, repr=False)

    @classmethod
    def detect(cls, stream, no_color: bool = False) -> "Style":
        try:
            tty = bool(stream.isatty())
        except (AttributeError, OSError):
            tty = False
        if not tty:
            return cls(colour=False, links=False, columns=100, tty=False)
        try:
            columns = int(os.environ.get("COLUMNS", ""))
        except ValueError:
            columns = shutil.get_terminal_size((100, 24)).columns
        columns = min(max(columns, 40), 110)
        enabled = not no_color and not os.environ.get("NO_COLOR") and os.environ.get("TERM", "").lower() != "dumb"
        return cls(colour=enabled, links=enabled, columns=columns, tty=True)


def _pipe(style: Style) -> bool:
    return style.tty is False or (style.tty is None and not style.colour and not style.links)


def _moment(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    try:
        moment = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return moment.replace(tzinfo=dt.timezone.utc) if moment.tzinfo is None else moment.astimezone(dt.timezone.utc)


def _duration(seconds: int) -> str:
    seconds = max(0, seconds)
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    if seconds < 86400:
        return f"{seconds // 3600}h"
    return f"{seconds // 86400}d"


def _age(now: dt.datetime, value: str | None) -> str:
    moment = _moment(value)
    if moment is None:
        return ""
    current = now.replace(tzinfo=dt.timezone.utc) if now.tzinfo is None else now.astimezone(dt.timezone.utc)
    return _duration(int((current - moment).total_seconds()))


def _cost(value: float | None) -> str:
    return f"${value:.2f}" if value is not None else ""


def _budget(value: float | None) -> str:
    if value is None:
        return ""
    return f"${value:.2f}".rstrip("0").rstrip(".")


def _clip(text: str, width: int) -> str:
    if len(text) <= width:
        return text
    text = " ".join(text.split())
    if len(text) <= width:
        return text
    if width <= 1:
        return "…"[:max(0, width)]
    return text[:width - 1].rstrip() + "…"


def _wrap(text: str, width: int) -> list[str]:
    return textwrap.wrap(" ".join(text.split()), max(1, width), break_long_words=False,
                         break_on_hyphens=False) or [""]


def _mark(state: str, ready: bool = False) -> str:
    if state in ACTIVE:
        return "▶"
    if state == "queued":
        return "□" if ready else "·"
    return {
        "merged": "■", "pr_open": "◆", "you": "◆", "conflict": "≠", "ci_failed": "!",
        "changes_requested": "↺", "failed": "✗", "gone": "✗", "bad": "✗", "off": "✗",
        "abandoned": "–", "ready": "□",
    }.get(state, "·")


def _right(left: str, right: str, columns: int) -> str:
    if not right:
        return left
    if len(left) + 2 + len(right) <= columns:
        return left + " " * (columns - len(left) - len(right)) + right
    return left + "  " + right


def _osc(number: str, url: str | None) -> str:
    return f"\x1b]8;;{url}\x1b\\#{number}\x1b]8;;\x1b\\"


def _use_links(style: Style) -> bool:
    # Colour off is a promise that the result contains no escape byte, hyperlinks included.
    return style.colour and style.links


def _pr(number: str | None, url: str | None, style: Style) -> tuple[str, tuple[str, str] | None]:
    if not number:
        return (url or ""), None
    label = f"#{number}"
    if _use_links(style) and url:
        return label, (label, _osc(number, url))
    return (label + (f" {url}" if url else "")), None


def _linked(line: str, link: tuple[str, str] | None) -> str:
    return line.replace(link[0], link[1], 1) if link else line


def _light(light: board.Light, kind: str, now: dt.datetime) -> str:
    glyph = {"on": "●", "off": "○", "bad": "✗"}.get(light.state, "○")
    if kind == "worker":
        words = {"on": "up", "off": "off", "bad": "stopped"}.get(light.state, light.state)
        if light.state == "on":
            age = _age(now, light.since)
            words += f" {age}" if age else ""
    else:
        words = {"on": "on", "off": "off", "bad": "stopped"}.get(light.state, light.state)
    return f"{kind} {glyph} {words}"


def _header(b: board.Board, style: Style, name: str, now: dt.datetime) -> list[str]:
    parts = [_light(b.worker, "worker", now)]
    if b.landing_light is not None:
        parts.append(_light(b.landing_light, "land", now))
    spend = _cost(b.spent)
    budget = _budget(b.budget)
    parts.append(f"{spend} of {budget} today" if budget else f"{spend} today")
    right = "   ".join(parts)
    if len(name) + 2 + len(right) <= style.columns:
        return [name + " " * (style.columns - len(name) - len(right)) + right]
    return [name, right]


def _need_lines(need: board.Need, style: Style, now: dt.datetime, *, top: bool = False) -> list[str]:
    prefix = f"  {_mark(need.state)} {need.key:<22}"
    indent = " " * 26
    age = _age(now, need.since)
    suffix = f"  {age}" if age else ""
    width = max(1, style.columns - len(prefix) - len(suffix))
    reason = " ".join(need.reason.split())
    short_stopped_landing = (not top and need.key == "landing" and need.state == "bad" and
                             len(reason) <= width)
    if _pipe(style):
        chunks = _wrap(reason, width)
        # Keep the age after the whole reason, not between two of its wrapped lines.
        lines = [prefix + chunks[0]]
        lines.extend(indent + chunk for chunk in chunks[1:-1])
        if len(chunks) > 1:
            lines.append(indent + chunks[-1] + suffix)
        else:
            padding = "" if short_stopped_landing else " " * (width - len(chunks[0]))
            lines[0] = prefix + chunks[0] + padding + suffix
    else:
        reason = _clip(reason, width)
        padding = "" if short_stopped_landing else " " * (width - len(reason))
        lines = [prefix + reason + padding + suffix]

    if need.command:
        lines.append(indent + "run " + need.command)
    elif need.next_step:
        sentence = need.next_step.replace("`", "")
        lines.extend(indent + part for part in _wrap(sentence, style.columns - 26))
    if need.blocks:
        blocked = "Holds up: " + ", ".join(need.blocks)
        lines.extend(indent + part for part in _wrap(blocked, style.columns - 26))
    return lines


def _bar(used: int, limit: int, width: int) -> str:
    if limit <= 0 or width <= 0:
        return ""
    done = int(max(0, min(used, limit)) / limit * width + 0.5)
    return "━" * done + "─" * (width - done)


def _running_line(run: board.Running, style: Style, now: dt.datetime) -> str:
    prefix = f"  ▶ {run.id:<22}"
    words = _clip(run.words, 20).ljust(20)
    steps = f"{run.used} of {run.limit}" if run.used is not None and run.limit is not None else ""
    right = "    ".join(part for part in (_age(now, run.started), _cost(run.cost)) if part)
    natural = len(prefix) + 20 + 10 + 4 + len(right)
    has_bar = run.used is not None and run.limit is not None and run.limit > 0
    if style.columns >= 80 and has_bar:
        extra = max(0, style.columns - natural)
        bar_width = min(20, extra)
        remaining = extra - bar_width
        step_width = 10 + min(2, remaining)
        remaining -= step_width - 10
        gap = 4 + remaining
        return (prefix + words + _bar(run.used, run.limit, bar_width) + steps.rjust(step_width) +
                " " * gap + right)
    width = max(natural, style.columns)
    line = prefix + words + steps.rjust(10) + " " * (width - natural + 4) + right
    return line if right else line.rstrip()


def _landing_line(item: board.Landing, style: Style) -> str:
    number, link = _pr(item.number, item.url, style)
    parts = [number] if number else []
    if item.after:
        parts.append("after " + item.after)
    elif item.reason:
        reason = item.reason
        if not _pipe(style):
            used = 26 + len(number) + (2 if number else 0)
            if style.columns - used > 0:
                reason = _clip(reason, style.columns - used)
        parts.append(reason)
    line = f"  ◆ {item.id:<22}" + "  ".join(parts)
    return _linked(line, link)


def _next_lines(ids: list[str], columns: int) -> list[str]:
    indent = "    "
    width = max(1, columns - len(indent))
    first: list[str] = []
    for task_id in ids:
        candidate = "  ".join(first + [task_id])
        if first and len(candidate) > width:
            break
        first.append(task_id)  # An id is never clipped, even if it is wider than the terminal.
    remaining = ids[len(first):]
    if not remaining:
        return [indent + "  ".join(first)]
    if len(remaining) == 1:
        return [indent + "  ".join(first), indent + remaining[0]]

    second: list[str] = []
    for task_id in remaining:
        shown = second + [task_id]
        left = len(remaining) - len(shown)
        summary = [f"and {left} more"] if left else []
        if len("  ".join(shown + summary)) > width:
            break
        second = shown
    left = len(remaining) - len(second)
    tail = second + ([f"and {left} more"] if left else [])
    if not tail:  # No id plus summary fits; the summary still names the omitted count.
        tail = [f"and {len(remaining)} more"]
    return [indent + "  ".join(first), indent + "  ".join(tail)]


def _plan_lines(plans: list[board.Plan], ready: set[str], style: Style) -> list[str]:
    lines = []
    for plan in plans:
        name = _clip(plan.name, 18).ljust(18)
        cells = "".join(_mark(state, task_id in ready) for task_id, state in plan.cells)
        left = f"    {name}{cells:<12} {plan.merged} of {len(plan.cells)}"
        cost = _cost(plan.cost) if plan.cost else ""
        lines.append(_right(left, cost, style.columns))
    return lines


def _view(b: board.Board, style: Style, name: str, now: dt.datetime, *,
          top: bool = False, interval: float = 2, empty: bool = False) -> str:
    blocks = [_header(b, style, name, now)]
    if b.needs:
        needs = [f"Needs you  {len(b.needs)}"]
        for need in b.needs:
            needs.extend(_need_lines(need, style, now, top=top))
        blocks.append(needs)
    elif empty:
        blocks.append(["No tasks yet.", "Run factory sync to load the plans."])
    else:
        blocks.append(["Nothing needs you."])
    if b.running:
        running = [f"Running  {len(b.running)}"]
        for run in b.running:
            running.append(_running_line(run, style, now))
            if top:
                activity = run.activity
                if run.quiet is not None and run.quiet >= 120:
                    quiet = f"quiet for {_duration(run.quiet)}"
                    activity = f"{activity}, {quiet}" if activity else quiet.capitalize()
                if activity:
                    text = activity if _pipe(style) else _clip(activity, max(1, style.columns - 26))
                    if _pipe(style):
                        running.extend(" " * 26 + part for part in _wrap(text, style.columns - 26))
                    else:
                        running.append(" " * 26 + text)
        blocks.append(running)
    if b.landing:
        blocks.append([f"Landing  {len(b.landing)}"] + [_landing_line(item, style) for item in b.landing])
    if b.next:
        blocks.append([f"Next  {len(b.next)}"] + _next_lines(b.next, style.columns))
    if b.plans or b.finished:
        plans = [f"Plans  {len(b.plans)} open, {len(b.finished)} finished"]
        plans.extend(_plan_lines(b.plans, set(b.next), style))
        blocks.append(plans)
    if top:
        interval_words = f"{interval:g}s"
        blocks.append([f"Updated {now:%H:%M:%S}, every {interval_words}. Ctrl-C to leave."])
    elif style.columns >= 80:
        blocks.append(["factory status PLAN shows one plan, -v every task."])
    return _paint("\n\n".join("\n".join(block) for block in blocks), style, name=name)


def _ago_seconds(now: dt.datetime, seconds: int) -> str:
    return (now - dt.timedelta(seconds=seconds)).isoformat(timespec="seconds")


def status_view(b: board.Board, style: Style, *, name: str = "software-factory",
                now: dt.datetime | None = None, empty: bool = False) -> str:
    now = now or dt.datetime.now(dt.timezone.utc)
    return _view(b, style, name, now, empty=empty)


def top_view(b: board.Board, style: Style, *, name: str = "software-factory",
             now: dt.datetime | None = None, interval: float = 2) -> str:
    now = now or dt.datetime.now(dt.timezone.utc)
    return _view(b, style, name, now, top=True, interval=interval)


def _pr_number(url: str | None) -> str | None:
    match = re.search(r"/pull/(\d+)(?:[/?#]|$)", url or "") or re.search(r"/(\d+)/?$", url or "")
    return match.group(1) if match else None


def _selected_plan(db: DB, b: board.Board, ref: str):
    selected = next((p for p in b.plans if ref in (p.name, p.path)), None)
    rows = [row for row in db.tasks() if ref in (row["plan"], Path(row["plan"]).stem)]
    if selected is None and rows:
        try:
            contracts = plan_order([db.contract(row["id"]) for row in rows])
            order = {task.id: index for index, task in enumerate(contracts)}
            rows.sort(key=lambda row: (order.get(row["id"], 0), row["id"]))
        except ContractError:
            pass
        cells = tuple((row["id"], row["status"]) for row in rows)
        selected = board.Plan(Path(rows[0]["plan"]).stem, rows[0]["plan"], cells,
                              sum(row["status"] == "merged" for row in rows),
                              sum(row["cost_usd"] or 0 for row in rows))
    return selected, {row["id"]: row for row in rows}


def _waiting_text(db: DB, task_id: str) -> str:
    readiness = db.readiness(task_id)
    if readiness.startswith("waits for "):
        deps = readiness[len("waits for "):].split(", ")
        return "waits for " + ", ".join(re.sub(r"\s+\([^()]*\)$", "", dep) for dep in deps)
    return readiness


def _plan_task_text(db: DB, row, run: board.Running | None, style: Style):
    status = row["status"]
    link = None
    if run is not None:
        text = status.replace("_", " ")
        if run.used is not None and run.limit is not None:
            text += f", {run.used} of {run.limit} steps"
    elif status == "merged":
        text = "merged"
    elif status == "pr_open":
        number, link = _pr(_pr_number(row["pr_url"]), row["pr_url"], style)
        text = "PR open" + (f"  {number}" if number else "")
        if row["stacked_on"]:
            text += f"  after {row['stacked_on']}"
    elif status == "queued":
        text = _waiting_text(db, row["id"])
    else:
        text = {
            "ci_failed": "CI failing", "changes_requested": "changes requested", "abandoned": "on hold",
        }.get(status, status.replace("_", " "))
    return text, link


def _plan_task_lines(db: DB, row, run: board.Running | None, style: Style) -> list[str]:
    ready = row["status"] == "queued" and run is None and db.ready(row["id"])
    status = "building" if run is not None and row["status"] not in ACTIVE else row["status"]
    prefix = f"  {_mark(status, ready)} {row['id']:<22}"
    text, link = _plan_task_text(db, row, run, style)
    attempts = row["attempts"] or 0
    builds = f"{attempts} build{'s' if attempts != 1 else ''}    " if attempts else ""
    right = builds + _cost(row["cost_usd"])
    field = max(1, style.columns - len(prefix) - len(right))
    text_width = max(1, field - 2)
    chunks = _wrap(text, text_width) if _pipe(style) else [_clip(text, text_width)]
    lines = [_linked(prefix + chunks[0].ljust(field) + right, link)]
    lines.extend(_linked(" " * 26 + chunk, link) for chunk in chunks[1:])
    return lines


def _legend(columns: int) -> list[str]:
    source = [
        "■ merged  ▶ running  ◆ PR open  ≠ conflict  ! CI failing  ↺ changes requested",
        "✗ failed  □ ready  · waiting  – on hold",
    ]
    lines = []
    for source_line in source:
        if len(source_line) <= columns:
            lines.append(source_line)
            continue
        entries = source_line.split("  ")
        current = ""
        for entry in entries:
            candidate = current + ("  " if current else "") + entry
            if current and len(candidate) > columns:
                lines.append(current)
                current = entry
            else:
                current = candidate
        if current:
            lines.append(current)
    return lines


def plan_view(db: DB, b: board.Board, plan: str, style: Style) -> str:
    selected, rows = _selected_plan(db, b, plan)
    if selected is None:
        return ""
    running = {run.id: run for run in b.running}
    heading = f"{selected.name}  {selected.merged} of {len(selected.cells)} merged"
    lines = [_right(heading, _cost(selected.cost), style.columns), selected.path, ""]
    for task_id, _state in selected.cells:
        row = rows.get(task_id)
        if row is not None:
            lines.extend(_plan_task_lines(db, row, running.get(task_id), style))
    lines.append("")
    lines.extend(_legend(style.columns))
    return _paint("\n".join(lines), style, name=selected.name, plan=True)


def _paint(text: str, style: Style, *, name: str, plan: bool = False) -> str:
    if not style.colour:
        return text

    def code(number: str, value: str) -> str:
        return f"\x1b[{number}m{value}\x1b[0m"

    lines = []
    for index, line in enumerate(text.split("\n")):
        if line == "factory status PLAN shows one plan, -v every task." or line.startswith("Updated "):
            lines.append(code("2", line))
            continue
        if line == "Nothing needs you.":
            lines.append(code("1;33", line))
            continue
        heading = re.match(r"^(Needs you|Running|Landing|Next|Plans)(.*)$", line)
        if heading:
            colour = "1;33" if heading.group(1) == "Needs you" else "1"
            line = code(colour, heading.group(1)) + code("2", heading.group(2))
            lines.append(line)
            continue
        # Match all durations before inserting SGR: a reset ends in the same "0m" shape.
        line = re.sub(r"(?<=up )\d+[smhd]\b|\b\d+[smhd](?=    |\s*$)",
                      lambda match: code("2", match.group()), line)
        line = re.sub(r"\$\d+(?:\.\d+)?", lambda match: code("2", match.group()), line)
        line = re.sub(r"\b\d+ of \d+\b", lambda match: code("2", match.group()), line)
        line = re.sub(r"\b\d+ builds?\b", lambda match: code("2", match.group()), line)
        for glyph, colour in (("■", "32"), ("▶", "36"), ("◆", "33"), ("≠", "33"), ("!", "33"),
                              ("↺", "33"), ("✗", "31"), ("●", "32"), ("○", "2"), ("·", "2"), ("–", "2")):
            line = line.replace(glyph, code(colour, glyph))
        command = re.match(r"^(\s+)run (.*)$", line)
        if command:
            line = command.group(1) + code("2", "run") + " " + code("1", command.group(2))
        if index == 0:
            if line.startswith(name):
                line = code("1", name) + line[len(name):]
            elif plan:
                line = re.sub(r"^\S+", lambda match: code("1", match.group()), line, count=1)
        lines.append(line)
    return "\n".join(lines)
