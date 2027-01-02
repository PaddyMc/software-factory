"""Observability: the `factory top` dashboard, merged logs, and transcript rendering."""

from __future__ import annotations

import datetime as dt
import json
import re
import shutil
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from .contracts import ContractError, plan_name, plan_order
from .db import ACTIVE, DB, pid_alive, seconds_since
from .log import clip

DONE = ("merged", "abandoned")
GLYPHS = {"merged": "✓", "pr_open": "◆", "conflict": "≠", "ci_failed": "!", "changes_requested": "↺",
          "failed": "✗", "abandoned": "⊘", "queued": "·"}   # running: ▶


def fit(line: str, width: int) -> str:
    """Truncate to the terminal width without collapsing column padding."""
    return line if len(line) <= width else line[: max(1, width - 1)] + "…"


def human_secs(secs: float | None) -> str:
    if secs is None:
        return "-"
    secs = int(secs)
    if secs < 60:
        return f"{secs}s"
    if secs < 3600:
        return f"{secs // 60}m{secs % 60:02d}s"
    return f"{secs // 3600}h{secs % 3600 // 60:02d}m"


def liveness(row) -> str:
    """For a task in an active state: is its `factory run` process still there?"""
    if row["status"] not in ACTIVE + ("queued",) or not row["pid"]:
        return ""
    return "" if pid_alive(row["pid"]) else "DEAD"


def worker_line(db: DB, home: Path) -> str | None:
    """The worker's current state and today's spend, or None without a readable worker.json."""
    try:
        data = json.loads((home / "worker.json").read_text())
        pid = int(data["pid"])
        updated = dt.datetime.fromisoformat(data["updated_at"]).astimezone(dt.timezone.utc)
        if not pid_alive(pid):
            return (f"worker: pid {pid} is gone (last update {updated:%H:%M} UTC); "
                    "factory start starts a new one")
        started = dt.datetime.fromisoformat(data["started_at"]).astimezone(dt.timezone.utc)
        budget = float(data["budget"])
        return (f"worker: pid {pid} since {started:%H:%M} UTC · {data['state']}"
                f" · ${db.spent_today():.2f} of ${budget:.2f} today · {data['detail']}")
    except (OSError, ValueError, TypeError, KeyError, OverflowError, json.JSONDecodeError):
        return None


def failing_summary(note: str | None) -> str:
    return (note or "").splitlines()[0] if note else ""


def _land_suffix(record) -> str:
    if record.state == "you":
        return f"needs you: {record.reason}"
    if record.state == "blocked":
        blocker = record.blocked_by
        if blocker is None:
            match = re.match(r"Stacked on ([^,]+), which needs you\.", record.reason)
            blocker = match.group(1) if match else "its blocker"
        return f"blocked by {blocker}"
    if record.state == "fixing":
        return f"land: fixing {record.reason}".rstrip()
    if record.state == "ready":
        return "land: ready"
    return f"land: {record.reason or record.state}"


def detail(db: DB, row, record=None) -> str:
    """One-line description of where a task is (shared by `status` and `top`)."""
    st = row["status"]
    if st in ACTIVE:
        dead = liveness(row)
        idle = seconds_since(row["heartbeat_at"])
        parts = [row["progress"] or ""]
        if dead:
            parts.append(f"DEAD: process {row['pid']} is gone (run `factory clean {row['id']}`)")
        elif idle is not None and idle >= 120:
            parts.append(f"quiet {human_secs(idle)}")
        return " · ".join(p for p in parts if p)
    if row["claim"]:
        return db.readiness(row["id"])
    if st in ("queued", "failed"):
        ready = db.readiness(row["id"])
        return ready + (f" · last run: {failing_summary(row['note'])}" if st == "failed" and row["note"] else "")
    if st == "pr_open":
        if record is not None and row["pr_url"]:
            stacked = f"stacked on {row['stacked_on']} · " if row["stacked_on"] else ""
            return f"{stacked}{row['pr_url']} · {_land_suffix(record)}"
        return (row["pr_url"] or "") + (f" · stacked on {row['stacked_on']}" if row["stacked_on"] else "")
    if st in ("conflict", "ci_failed", "changes_requested"):
        if record is not None and row["pr_url"]:
            note = failing_summary(row["note"])
            return (f"{note} · " if note else "") + f"{row['pr_url']} · {_land_suffix(record)}"
        return f"{row['pr_url'] or ''} · {failing_summary(row['note'])}"
    return failing_summary(row["note"])


def strip(db: DB, rows) -> str:
    """One glyph per task, in plan order: ✓ merged ◆ PR open ≠ PR conflicts ! CI fails ↺ changes requested
    ▶ running ✗ failed · queued ⊘ held."""
    return "".join("▶" if r["status"] in ACTIVE else GLYPHS.get(r["status"], "?") for r in rows)


def counts(db: DB, rows) -> str:
    """Task counter for one plan: '2/5 merged · 1 PR open · 1 running · 1 waiting'."""
    c = Counter()
    for r in rows:
        st = r["status"]
        c["running" if st in ACTIVE else "PR open" if st == "pr_open" else "CI failing" if st == "ci_failed"
          else "changes requested" if st == "changes_requested"
          else "held" if st == "abandoned" else ("ready" if db.ready(r["id"]) else "waiting") if st == "queued"
          else st] += 1
    rest = [f"{c[k]} {k}" for k in ("PR open", "conflict", "CI failing", "changes requested",
                                    "running", "failed", "ready", "waiting", "held")
            if c[k]]
    return " · ".join([f"{c['merged']}/{len(rows)} merged"] + rest)


def needs_attention(db: DB, row) -> bool:
    """Whether plain status lists this task, including claimed work that is still waiting."""
    if liveness(row):
        return True
    status = row["status"]
    if status in ACTIVE + ("pr_open", "conflict", "ci_failed", "changes_requested", "failed"):
        return True
    return status == "queued" and bool(row["claim"] or db.ready(row["id"]))


def plan_groups(db: DB, rows) -> list[tuple[str, list]]:
    """[(plan name, its tasks in dependency order)], plans sorted by name."""
    by: dict[str, list] = {}
    for r in rows:
        by.setdefault(r["plan"], []).append(r)
    out = []
    for plan, rs in sorted(by.items(), key=lambda kv: plan_name(kv[0])):
        try:
            order = {t.id: i for i, t in enumerate(plan_order([db.contract(r["id"]) for r in rs]))}
        except ContractError:
            order = {}
        out.append((plan_name(plan), sorted(rs, key=lambda r: (order.get(r["id"], 0), r["id"]))))
    return out


def in_plan(rows, plan: str | None) -> list:
    """Rows of one plan (by name or path), or all rows."""
    return [r for r in rows if plan in (None, r["plan"], plan_name(r["plan"]))]


def _cost(row) -> str:
    return f"${row['cost_usd']:.2f}" if row["cost_usd"] is not None else "-"


def recent_lines(home: Path, task_ids: list[str], limit: int) -> list[tuple[str, str, str]]:
    """Last `limit` raw log lines across tasks, with their time and task, ordered by time."""
    lines: list[tuple[str, int, str, str]] = []
    for tid in task_ids:
        path = home / "logs" / f"{tid}.log"
        if not path.is_file():
            continue
        tail = path.read_text(errors="replace").splitlines()[-limit:]
        lines += [(line[:8], i, tid, line) for i, line in enumerate(tail)]
    lines.sort(key=lambda x: (x[0], x[1]))
    return [(time, tid, line) for time, _, tid, line in lines[-limit:]]


def recent_events(home: Path, task_ids: list[str], limit: int) -> list[str]:
    """Last `limit` log lines across the given tasks, prefixed with the task and ordered by time."""
    return [f"{tid:<30} {line}" for _, tid, line in recent_lines(home, task_ids, limit)]


def render_top(db: DB, home: Path, width: int | None = None, events: int = 12, plan: str | None = None) -> str:
    """Plans that are running, have open PRs or failures, each with its task counter and every task;
    the other plans one line each; then the latest events."""
    width = width or shutil.get_terminal_size((160, 40)).columns
    rows = in_plan(db.tasks(), plan)
    by = lambda *sts: [r for r in rows if r["status"] in sts]
    active, prs, failed = by(*ACTIVE), by("pr_open", "conflict", "ci_failed", "changes_requested"), by("failed")
    queued = by("queued")
    ready = [r for r in queued if db.ready(r["id"])]
    total_cost = sum(r["cost_usd"] or 0 for r in rows)
    out = [f"factory · {len(active)} running · {len(prs)} PR open · {len(failed)} failed · "
           f"{len(ready)} ready · {len(queued) - len(ready)} waiting · {len(by(*DONE))} done · "
           f"spent ${total_cost:.2f}"]
    if worker := worker_line(db, home):
        out.append(worker)
    out.append("")
    groups = plan_groups(db, rows)
    live = lambda rs: any(r["status"] in ACTIVE + ("pr_open", "conflict", "ci_failed", "changes_requested", "failed")
                          for r in rs)
    shown = [(n, rs) for n, rs in groups if plan or live(rs)]
    idle = [(n, rs) for n, rs in groups if not (plan or live(rs))]
    head = f"  {'TASK':<32} {'STATUS':<10} {'ELAPSED':>8} {'QUIET':>7} {'COST':>7}  PROGRESS / NOW"
    if shown:
        out += [head, "-" * min(width, len(head) + 40)]
    for name, rs in shown:
        cost = sum(r["cost_usd"] or 0 for r in rs)
        out.append(fit(f"{name}  {strip(db, rs)}  {counts(db, rs)} · ${cost:.2f}", width))
        for r in rs:
            running = r["status"] in ACTIVE
            elapsed = human_secs(seconds_since(r["started_at"])) if running else ""
            quiet = human_secs(seconds_since(r["heartbeat_at"])) if running else ""
            status = "DEAD" if liveness(r) else r["status"]
            out.append(fit(f"  {r['id']:<32} {status:<10} {elapsed:>8} {quiet:>7} {_cost(r):>7}  {detail(db, r)}", width))
            if running and r["activity"]:
                out.append(fit(f"  {'':<32} {'':<10} {'':>8} {'':>7} {'':>7}  ↳ " + clip(r["activity"], 400), width))
    if not shown:
        out.append("(no plan is running or has an open PR or a failure — `factory run <plan>`)")
    if idle:
        out += ["", "other plans"]
        out += [fit(f"  {n:<32} {strip(db, rs):<10} {counts(db, rs)}", width) for n, rs in idle]
    recent_ids = [r["id"] for r in active + failed + prs]
    if recent_ids and events:
        out += ["", "recent events"]
        out += [fit(l, width) for l in recent_events(home, recent_ids, events)]
    return "\n".join(out)


def follow_all(home: Path, lines: int, follow: bool, poll: float = 0.5, stop=None) -> None:
    """Print every task log merged (prefixed with the task id); keep following new lines."""
    logs = home / "logs"
    offsets: dict[Path, int] = {}
    for line in recent_events(home, sorted(p.stem for p in logs.glob("*.log")), lines or 10_000):
        print(line, flush=True)
    for p in logs.glob("*.log"):
        offsets[p] = p.stat().st_size
    while follow and not (stop and stop()):
        for p in sorted(logs.glob("*.log")):
            size = p.stat().st_size
            start = offsets.get(p, 0)
            if size > start:
                with p.open(errors="replace") as f:
                    f.seek(start)
                    for l in f.read().splitlines():
                        print(f"{p.stem:<30} {l}", flush=True)
                offsets[p] = size
        time.sleep(poll)


@dataclass(frozen=True)
class ThoughtEntry:
    """The displayable fields of one saved AI reply, without prompts or tool payloads."""
    reply: int
    recorded_at: str
    thought: str
    thinking_tokens: int
    tool_names: tuple[str, ...]
    reply_excerpt: str


@dataclass(frozen=True)
class ThoughtRun:
    """One task run's timeline entries, or its unavailable transcript."""
    run_id: int
    role: str
    step: str
    attempt: int
    transcript: Path
    entries: tuple[ThoughtEntry, ...] = ()
    missing: bool = False


def transcript_records(path: Path, *, active: bool = False, skip_invalid: bool = False) -> list[dict]:
    """Read JSONL records, optionally leaving an active file's unterminated last line for its writer."""
    lines = path.read_text(encoding="utf-8", errors="replace").split("\n")
    records = []
    for index, raw in enumerate(lines):
        # A live writer may have flushed only part of its last JSON value. Even valid JSON is not
        # committed to the timeline until its terminating newline arrives.
        if active and index == len(lines) - 1:
            continue
        if not raw.strip():
            continue
        try:
            record = json.loads(raw)
        except json.JSONDecodeError:
            if skip_invalid:
                continue
            raise
        if isinstance(record, dict):
            records.append(record)
    return records


def _thinking(event: dict):
    """The saved thinking value from either the current usage shape or the documented nested shape."""
    thinking = event.get("thinking")
    usage = event.get("usage")
    if thinking is None and isinstance(usage, dict):
        thinking = usage.get("reasoning")
        details = usage.get("output_token_details")
        if thinking is None and isinstance(details, dict):
            thinking = details.get("reasoning")
    return thinking


def _reply_excerpt(event: dict) -> str:
    content = event.get("content")
    if content is None:
        content = event.get("text")
    if content is None:
        return ""
    one_line = " ".join(str(content).split())
    return one_line if len(one_line) <= 160 else one_line[:159] + "…"


def _thought_entry(event: dict, ordinal: int) -> ThoughtEntry:
    reply = event.get("step")
    if isinstance(reply, bool) or not isinstance(reply, int) or reply < 0:
        reply = ordinal
    reasoning = event.get("reasoning")
    thought = "" if reasoning is None else str(reasoning)
    thinking = _thinking(event)
    tokens = thinking if isinstance(thinking, int) and not isinstance(thinking, bool) and thinking > 0 else 0

    calls = event.get("tool_calls")
    tool_names = ()
    if isinstance(calls, list):
        tool_names = tuple(str(call["name"]) for call in calls if isinstance(call, dict) and call.get("name"))
    return ThoughtEntry(reply=reply, recorded_at=str(event.get("at") or ""), thought=thought,
                        thinking_tokens=tokens, tool_names=tool_names,
                        reply_excerpt=_reply_excerpt(event))


@dataclass
class _ThoughtPosition:
    """The first unread byte and the AI-turn count before it in one transcript."""
    transcript: Path
    offset: int = 0
    turn: int = 0


class ThoughtCursor:
    """Incrementally read a task timeline, retaining each run's unterminated trailing line."""

    def __init__(self, db: DB, task_id: str, *, role: str | None = None, step: str | None = None,
                 attempt: int | None = None):
        self.db, self.task_id = db, task_id
        self.role, self.step, self.attempt = role, step, attempt
        self.positions: dict[int, _ThoughtPosition] = {}

    def read(self, *, final: bool = False) -> list[ThoughtRun]:
        """Return only entries not consumed by earlier reads, discovering runs on every call.

        A final drain also accepts an unterminated JSON record from a run whose worker is gone.
        """
        groups = []
        for run in sorted(self.db.runs(self.task_id), key=lambda row: row["id"]):
            run_role = str(run["role"] or "")
            run_step = str(run["step"] or run_role)  # runs recorded before step names use their role
            if self.role is not None and run_role != self.role:
                continue
            if self.step is not None and run_step != self.step:
                continue
            if self.attempt is not None and run["attempt"] != self.attempt:
                continue
            if not run["transcript"]:
                continue
            path = Path(run["transcript"])
            position = self.positions.get(run["id"])
            first = position is None or position.transcript != path
            if first:
                position = _ThoughtPosition(path)
                self.positions[run["id"]] = position
            common = dict(run_id=run["id"], role=run_role, step=run_step, attempt=run["attempt"],
                          transcript=path)
            try:
                # Unchanged files need not even be opened; in particular, idle polls never reread history.
                if path.stat().st_size == position.offset:
                    continue
                with path.open("rb") as f:
                    f.seek(position.offset)
                    data = f.read()
            except OSError:
                # A run can be wired to its path before the writer creates it. Announce that once, then retry it.
                if first:
                    groups.append(ThoughtRun(**common, missing=True))
                continue

            # An active writer's last value is not committed until its newline arrives. Leave its first byte
            # unread so a later poll can reread that line, including when valid JSON arrives before its newline.
            consumed = data.rfind(b"\n") + 1 if run["outcome"] is None and not final else len(data)
            raw_records = data[:consumed].split(b"\n")
            position.offset += consumed
            entries = []
            turn = position.turn
            for raw in raw_records:
                if not raw.strip():
                    continue
                try:
                    event = json.loads(raw.decode("utf-8", errors="replace"))
                except json.JSONDecodeError:
                    continue
                if not isinstance(event, dict) or event.get("type") != "ai":
                    continue
                turn += 1
                entry = _thought_entry(event, turn)
                # Before thoughts were recorded, AI replies have neither text nor a positive token count.
                if not entry.thought.strip() and entry.thinking_tokens == 0:
                    continue
                entries.append(entry)
            position.turn = turn
            if entries:
                groups.append(ThoughtRun(**common, entries=tuple(entries)))
        return groups


def thought_timeline(db: DB, task_id: str, *, role: str | None = None, step: str | None = None,
                     attempt: int | None = None, _cursor: ThoughtCursor | None = None) -> list[ThoughtRun]:
    """Read a task's thoughts in run and transcript order, optionally acquiring follow positions as it reads."""
    cursor = _cursor or ThoughtCursor(db, task_id, role=role, step=step, attempt=attempt)
    return cursor.read()


def render_transcript(path: Path, full: bool = False, limit: int = 2000, *, active: bool = False) -> str:
    def cut(text: str) -> str:
        text = str(text)
        return text if full or len(text) <= limit else text[:limit] + f"\n… ({len(text) - limit} more chars; --full)"

    out = []
    for e in transcript_records(path, active=active, skip_invalid=True):
        t, at = e.get("type"), e.get("at", "")[11:19]
        if t == "system":
            out.append(f"{at} [system] model={e.get('model')} max_steps={e.get('max_steps')}"
                       + (f"\n{e['content']}" if full else f" ({len(e.get('content', ''))} chars; --full to show)"))
        elif t == "human":
            out.append(f"{at} [task message]\n{cut(e['content'])}")
        elif t == "said":
            sent_at = e.get("sent_at", "")[11:19]
            out.append(f"{sent_at} [you said, before step {e['before_step']}]\n{cut(e['text'])}")
        elif t == "ai":
            cost = f" ${e['cost_usd']:.4f}" if e.get("cost_usd") is not None else ""
            u = e.get("usage", {})
            think = u.get("reasoning") or 0
            thinking = f" ({think} thinking)" if think > 0 else ""
            out.append(f"{at} [agent step {e['step']}] {u.get('in', 0)} in / {u.get('out', 0)} out{thinking}{cost}")
            reasoning = e.get("reasoning")
            if reasoning:
                out.append("thinks: " + cut(reasoning))
            elif think > 0:
                out.append(f"thinks: ({think} tokens; the model didn't share its reasoning)")
            if e.get("text"):
                out.append(cut(e["text"]))
            for tc in e.get("tool_calls", []):
                args = json.dumps(tc["args"], indent=None, ensure_ascii=False)
                out.append(f"  → {tc['name']} {cut(args)}")
        elif t == "tool":
            flag = "⚠ " if str(e.get("content", "")).startswith("refused") else ""
            out.append(f"{at} [{flag}tool {e.get('name')}]\n{cut(e.get('content', ''))}")
    return "\n".join(out)


def _brief_args(args: dict) -> str:
    for key in ("path", "command", "pattern"):
        if key in args:
            return f"{key}={clip(args[key], 48)}"
    return ",".join(sorted(args))[:48]


def trace_rows(events: list[dict]) -> list[dict]:
    """One row per model call: model and tool time, context size, thinking tokens and cost."""
    import datetime as dt

    def at(e):
        return dt.datetime.fromisoformat(e["at"]) if e.get("at") else None

    rows: list[dict] = []
    mark = at(events[0]) if events else None          # when the model was last handed the conversation
    for i, e in enumerate(events):
        if e["type"] != "ai":
            continue
        t_ai = at(e)
        results = []
        for nxt in events[i + 1:]:
            if nxt["type"] != "tool":
                break
            results.append(nxt)
        t_done = at(results[-1]) if results else t_ai
        u = e.get("usage", {})
        rows.append({
            "step": e["step"],
            "model_s": (t_ai - mark).total_seconds() if t_ai and mark else None,
            "tools_s": (t_done - t_ai).total_seconds() if results and t_ai and t_done else 0.0,
            "ctx_in": u.get("in", 0), "out": u.get("out", 0), "cached": u.get("cache_read", 0) or 0,
            "thinking": u.get("reasoning"),
            "cost": e.get("cost_usd"),
            "calls": [f"{tc['name']}({_brief_args(tc['args'])})" for tc in e.get("tool_calls", [])] or ["(final answer)"],
            "result_chars": sum(len(str(r.get("content", ""))) for r in results),
            "refused": sum(1 for r in results if str(r.get("content", "")).startswith("refused")),
        })
        mark = t_done
    return rows


def render_trace(path: Path, width: int | None = None) -> str:
    from collections import Counter

    width = width or shutil.get_terminal_size((160, 40)).columns
    events = [json.loads(l) for l in path.read_text().splitlines() if l.strip()]
    system = next((e for e in events if e["type"] == "system"), {})
    human = next((e for e in events if e["type"] == "human"), {})
    stopped = next((e for e in events if e["type"] == "stopped"), None)
    rows = trace_rows(events)
    out = [f"model {system.get('model', '?')} · max_steps {system.get('max_steps', '?')} · system prompt "
           f"{len(system.get('content', ''))} chars · task message {len(human.get('content', ''))} chars", ""]
    head = f"{'step':>4} {'model':>7} {'tools':>7} {'ctx in':>8} {'cached':>7} {'out':>6} {'think':>6} {'cost':>8} {'result':>7}  calls"
    out += [head, "-" * min(width, 120)]
    for r in rows:
        secs = lambda v: "-" if v is None else f"{v:.1f}s"
        cost = "-" if r["cost"] is None else f"${r['cost']:.4f}"
        think = "-" if r["thinking"] is None else str(r["thinking"])
        flag = f" ⚠{r['refused']} refused" if r["refused"] else ""
        out.append(fit(f"{r['step']:>4} {secs(r['model_s']):>7} {secs(r['tools_s']):>7} {r['ctx_in']:>8} "
                       f"{r['cached']:>7} {r['out']:>6} {think:>6} {cost:>8} {r['result_chars']:>7}  "
                       f"{', '.join(r['calls'])}{flag}", width))
    if not rows:
        return "\n".join(out + ["(no model calls recorded)"])
    tin = sum(r["ctx_in"] for r in rows)
    tout = sum(r["out"] for r in rows)
    cached = sum(r["cached"] for r in rows)
    thinking = sum(r["thinking"] or 0 for r in rows)
    thinking_note = (f" ({thinking:,} thinking)"
                     if any(r["thinking"] is not None for r in rows) else "")
    model_s = sum(r["model_s"] or 0 for r in rows)
    tools_s = sum(r["tools_s"] for r in rows)
    costs = [r["cost"] for r in rows if r["cost"] is not None]
    mix = Counter((c.split("(")[0] or "final answer") for r in rows for c in r["calls"])
    heavy = sorted(rows, key=lambda r: r["result_chars"], reverse=True)[:3]
    slow = sorted(rows, key=lambda r: r["tools_s"], reverse=True)[:3]
    out += ["", "summary",
            f"  steps {len(rows)}" + (f" — stopped: {stopped['reason']}" if stopped else ""),
            f"  time  model {human_secs(model_s)} · tools {human_secs(tools_s)}",
            f"  tokens  input {tin:,} (context re-sent every step: {rows[0]['ctx_in']:,} → {rows[-1]['ctx_in']:,}"
            f"; {cached:,} served from cache) · output {tout:,}{thinking_note}",
            f"  cost  {'$%.4f' % sum(costs) if costs else 'unknown'}"
            + (f" · input share {100 * tin / max(1, tin + tout):.0f}% of tokens" if rows else ""),
            "  tool mix  " + ", ".join(f"{k} ×{v}" for k, v in mix.most_common()),
            "  largest results (they stay in context for every later step)  "
            + "; ".join(f"step {r['step']}: {r['result_chars']:,} chars {r['calls'][0]}" for r in heavy if r["result_chars"]),
            "  slowest tools  " + "; ".join(f"step {r['step']}: {human_secs(r['tools_s'])} {r['calls'][0]}"
                                           for r in slow if r["tools_s"])]
    return "\n".join(fit(l, width) if l.startswith("  ") else l for l in out)
