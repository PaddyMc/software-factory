"""Plan documents discovered in the checkout, rendered against the local board."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

import yaml

from .. import contracts, observe
from . import markdown, views


@dataclass(frozen=True)
class PlanDoc:
    path: Path
    rel: str
    title: str
    text: str
    tasks: tuple[contracts.Task, ...]
    error: contracts.ContractError | yaml.YAMLError | None

    @property
    def name(self) -> str:
        return self.path.stem


def load_docs(root: Path, config, cache: dict) -> list[PlanDoc]:
    """Read and parse a doc only when its path, size or modification time changes."""
    docs = []
    for path in contracts.discover_plans(root, config):
        try:
            stat = path.stat()
        except FileNotFoundError:
            # A branch switch can remove a doc between discovery and stat.
            continue
        key = (stat.st_size, stat.st_mtime_ns)
        cached = cache.get(path)
        if cached is not None and cached[0] == key:
            docs.append(cached[1])
            continue
        rel = path.relative_to(root).as_posix()
        try:
            text = path.read_bytes().decode("utf-8", errors="replace")
        except FileNotFoundError:
            # Likewise, a doc can disappear after a successful stat.
            continue
        error = None
        try:
            tasks = tuple(contracts.parse_text(text, plan=rel))
        except (contracts.ContractError, yaml.YAMLError) as exc:
            tasks, error = (), exc
        title = markdown.render(text).title
        if title:
            title = re.sub(r"^Plan:\s*", "", title)
        doc = PlanDoc(path, rel, title or path.stem, text, tasks, error)
        cache[path] = (key, doc)
        docs.append(doc)
    return docs


def _url(doc: PlanDoc) -> str:
    return "/plans/" + quote(doc.name, safe="")


def _board_rows(db, doc: PlanDoc, rows):
    return next((tasks for _, tasks in observe.plan_groups(db, rows)
                 if tasks and tasks[0]["plan"] == doc.rel), [])


def _strip(db, doc: PlanDoc, rows):
    """The file's tasks, including contracts this board has not loaded yet."""
    by_id = {row["id"]: row for row in rows}
    infos = [views.status(db, by_id[task.id]) if task.id in by_id else views.NOT_LOADED
             for task in doc.tasks]
    _, aria = views._counts(doc.tasks, infos)
    marks = "".join(
        f'<i class="mark {info.css}" title="{views.esc(task.id)}: {views.esc(info.word)}"></i>'
        for task, info in zip(doc.tasks, infos))
    merged = sum(task.id in by_id and by_id[task.id]["status"] == "merged" for task in doc.tasks)
    html = f'<span class="strip" role="img" aria-label="{views.esc(aria)}">{marks}</span>'
    return html, aria, merged, len(doc.tasks)


def _drift(doc: PlanDoc, rows):
    by_id = {row["id"]: row for row in rows}
    ids = {task.id for task in doc.tasks}
    new = [task.id for task in doc.tasks if task.id not in by_id]
    changed = [task.id for task in doc.tasks
               if task.id in by_id and by_id[task.id]["contract"] != task.to_json()]
    removed = [row["id"] for row in rows if row["plan"] == doc.rel and row["id"] not in ids]
    return new, changed, removed


def _notice(doc: PlanDoc, rows, token: str) -> str:
    if doc.error is not None:
        text = "The board can't load this plan's contracts: " + str(doc.error)
        return ('<div class="notice" role="status"><i class="mark s-failed"></i>'
                f'<span>{views.esc(text)}</span></div>')
    new, changed, removed = _drift(doc, rows)
    if not (new or changed or removed):
        return ""
    parts = []
    if new:
        parts.append(f"{len(new)} new task" + ("s" if len(new) != 1 else ""))
    if changed:
        parts.append(f"{len(changed)} changed")
    if removed:
        parts.append(f"{len(removed)} removed")
    text = "This plan changed after the board loaded it: " + ", ".join(parts) + "."
    form = views.action_form("sync", token, _url(doc), "Load plans", "factory sync", form_class=None)
    return ('<div class="notice" role="status"><i class="mark s-attn"></i>'
            f'<span>{views.esc(text)}</span>{form}</div>')


def _readiness(db, text: str, by_id, term) -> str:
    """Link task ids without making the board's '(status)' annotations part of the link."""
    out, at = [], 0
    for match in re.finditer(r"[a-z0-9]+(?:-[a-z0-9]+)*-t\d{2}[a-z]?", text):
        out.append(views.esc(text[at:match.start()]))
        out.append(term(match.group(0), False) or views.esc(match.group(0)))
        at = match.end()
    out.append(views.esc(text[at:]))
    linked = "".join(out)
    if linked.startswith("waits for "):
        linked = "Waits for " + linked[len("waits for "):]
    return f'<span class="waits">{linked}</span>'


def _goal(task: contracts.Task) -> str:
    rendered = markdown.render(task.goal).html
    match = re.fullmatch(r"<p>(.*)</p>", rendered, re.S)
    if match:
        return match.group(1)
    return rendered or views.esc(task.goal)


def _task_row(db, task: contracts.Task, by_id, link, term) -> str:
    row = by_id.get(task.id)
    info = views.status(db, row) if row is not None else views.NOT_LOADED
    ident = (f'<a href="/tasks/{quote(task.id, safe="")}">{views.esc(task.id)}</a>'
             if row is not None and link else f'<span>{views.esc(task.id)}</span>')
    cost = f"${row['cost_usd']:.2f}" if row is not None and row["cost_usd"] is not None else ""
    waits = []
    if row is None and task.depends_on:
        dependencies = ", ".join(term(dep, False) or views.esc(dep) for dep in task.depends_on)
        waits.append(f'<span class="waits">Waits for {dependencies}</span>')
    elif row is not None and (row["claim"] or info.kind == "waiting"):
        waits.append(_readiness(db, db.readiness(task.id), by_id, term))
    if row is not None:
        url = views.safe_url(row["pr_url"])
        number = views._pr_number(url)
        if url and number:
            waits.append(f'<span class="waits"><a href="{views.esc(url)}">pull request #{number}</a></span>')
    return (f'<li class="task" id="task-{views.esc(task.id)}"><i class="mark {info.css}"></i>{ident}'
            f'<span class="soft">{views.esc(info.word)}</span><span class="num cost">{cost}</span>'
            f'<span class="goal">{_goal(task)}</span>{"".join(waits)}</li>')


class _Renderer:
    def __init__(self, db, doc: PlanDoc, docs: list[PlanDoc], rows):
        self.db = db
        self.doc = doc
        self.by_id = {row["id"]: row for row in rows}
        self.by_path = {item.path.resolve(): item for item in docs}
        self.tasks_by_id = {task.id: task for task in doc.tasks}
        self.contract_block = 0
        self.yaml_bodies = {}
        # Markdown requires a clean closing fence while parse_text is looser. A malformed
        # fence remains code; matching later blocks by id keeps their task rows in sync.
        for match in re.finditer(r"^```yaml\n(.*?)^```", doc.text, re.S | re.M):
            body = match.group(1)
            self.yaml_bodies[body] = self.yaml_bodies.get(body, 0) + 1

    def link(self, target: str):
        if target.startswith(("https://", "http://", "#")):
            return target
        try:
            split = urlsplit(target)
        except ValueError:
            return None
        if split.scheme or split.netloc or split.query or not split.path or target.startswith("/"):
            return None
        candidate = (self.doc.path.parent / unquote(split.path)).resolve()
        found = self.by_path.get(candidate)
        if found is None:
            return None
        return _url(found) + (f"#{split.fragment}" if split.fragment else "")

    def term(self, word: str, code: bool):
        row = self.by_id.get(word)
        if row is None:
            return None
        info = views.status(self.db, row)
        label = f"<code>{views.esc(word)}</code>" if code else views.esc(word)
        return (f'<a class="task-ref" href="/tasks/{quote(word, safe="")}">'
                f'<i class="mark {info.css}"></i>{label}</a>')

    @staticmethod
    def _code(body: str) -> str:
        escaped = views.esc(body.removesuffix("\n"))
        return f'<pre><code>{escaped}</code></pre>'

    def fence(self, lang: str, body: str):
        code = self._code(body)
        if self.doc.error is not None or lang != "yaml" or not self.yaml_bodies.get(body):
            return code
        try:
            items = yaml.safe_load(body)
        except yaml.YAMLError:
            return code
        if not isinstance(items, list) or not items or not all(
                isinstance(item, dict) and "id" in item for item in items):
            return code
        tasks = tuple(self.tasks_by_id.get(item["id"]) for item in items)
        if any(task is None for task in tasks):
            return code
        self.contract_block += 1
        self.yaml_bodies[body] -= 1
        rows = "".join(_task_row(self.db, task, self.by_id, True, self.term) for task in tasks)
        return (f'<ul class="plans cards">{rows}</ul>'
                f'<details class="more" id="contracts-{self.contract_block}">'
                f'<summary>Show the contracts as written</summary><pre><code>{views.esc(body)}</code></pre>'
                '</details>')


def _contents(headings: list[markdown.Heading]) -> str:
    entries = []
    for heading in headings:
        item = f'<a href="#{views.esc(heading.id)}">{views.esc(heading.text)}</a>'
        if heading.level == 2:
            entries.append([item, []])
        elif entries:
            entries[-1][1].append(item)
    if not entries:
        return ""
    items = []
    for item, children in entries:
        nested = f'<ol>{"".join(f"<li>{child}</li>" for child in children)}</ol>' if children else ""
        items.append(f"<li>{item}{nested}</li>")
    return f'<nav class="toc" aria-label="Contents"><ol>{"".join(items)}</ol></nav>'


def plan_page(db, doc: PlanDoc, docs: list[PlanDoc], config, home: Path, token: str,
              request_path: str, job=None) -> str:
    rows = _board_rows(db, doc, db.tasks())
    strip, _, merged, total = _strip(db, doc, rows)
    facts = []
    if total:
        facts.append(f'<div><dt>Tasks</dt> <dd>{strip}</dd></div>')
        facts.append(f'<div><dt>Merged</dt> <dd>{merged} of {total}</dd></div>')
    cost = views._plan_cost(rows)
    if cost:
        facts.append(f'<div><dt>Cost</dt> <dd>{cost}</dd></div>')
    facts.append(f'<div><dt>File</dt> <dd>{views.esc(doc.rel)}</dd></div>')
    actions = ""
    if rows:
        from ..scheduler import startable
        plan = views.board_plan(db, config, doc.name, rows)
        if any(startable(db, plan, row["id"], set()) for row in rows):
            actions = (f'<div class="acts"><a class="btn btn-main" href="/run?plan={quote(doc.name, safe="")}" '
                       f'title="factory run {views.esc(doc.name)}">Run plan</a></div>')
    body = views._activity_notice(job)
    body += (f'<div class="head"><p class="crumb"><a href="/plans">Plans</a></p>'
             f'<h1>{views.esc(doc.title)}</h1><dl class="facts">{"".join(facts)}</dl>{actions}</div>')
    body += _notice(doc, rows, token)
    renderer = _Renderer(db, doc, docs, db.tasks())
    rendered = markdown.render(doc.text, fence=renderer.fence, link=renderer.link, term=renderer.term)
    body += (f'<div class="doc">{_contents(rendered.headings)}'
             f'<div class="prose">{rendered.html}</div></div>')
    return views._frame(db, config, home, token, request_path, doc.name, body, current="plans")


def _search_hit(doc: PlanDoc, query: str):
    """Metadata and defined task ids match; task prose and other plans' references do not."""
    folded = query.casefold()
    if any(folded in text.casefold() for text in (doc.name, doc.title, doc.rel)):
        return doc, None
    hit = next((task.id for task in doc.tasks if folded in task.id.casefold()), None)
    return (doc, hit) if hit is not None else None


def _finished(doc: PlanDoc, rows) -> bool:
    return (doc.error is None and bool(doc.tasks) and bool(rows) and not any(_drift(doc, rows))
            and all(row["status"] in ("merged", "abandoned") for row in rows))


def _plan_note(doc: PlanDoc, rows) -> str | None:
    if doc.error is not None:
        return "Invalid"
    if not rows:
        return "Not loaded" if doc.tasks else "No tasks"
    if any(_drift(doc, rows)):
        return "Changed"
    return None


def _plan_row(db, doc: PlanDoc, rows, match=None) -> str:
    strip, _, merged, total = _strip(db, doc, rows)
    matching = ""
    if match is not None:
        matching = (f'<span class="title">Matching task <a href="{_url(doc)}#task-{quote(match, safe="")}">'
                    f'{views.esc(match)}</a></span>')
    note = _plan_note(doc, rows)
    count = note or f"{merged} of {total}"
    return (f'<li class="plan with-title" id="plan-{views.esc(doc.name)}"><span>'
            f'<a href="{_url(doc)}" title="{views.esc(doc.rel)}"><b>{views.esc(doc.name)}</b></a>'
            f'<span class="title">{views.esc(doc.title)}</span>{matching}</span>{strip}'
            f'<span class="num">{views.esc(count)}</span>'
            f'<span class="num cost">{views._plan_cost(rows)}</span></li>')


def plans_page(db, docs: list[PlanDoc], config, home: Path, token: str, query: str = "",
               request_path: str = "/plans", job=None) -> str:
    query = query.strip()
    docs = sorted(docs, key=lambda doc: (doc.name, doc.rel))
    groups = observe.plan_groups(db, db.tasks())
    board = {rows[0]["plan"]: rows for _, rows in groups if rows}
    searching = bool(query)
    if searching:
        visible = [hit for doc in docs if (hit := _search_hit(doc, query))]
        finished = []
        count = len(visible)
        heading = ("No plans match" if count == 0 else
                   f"{count} plan{'s' if count != 1 else ''} match{'es' if count == 1 else ''}")
        heading += f" {views.esc(query)}."
    else:
        visible = [(doc, None) for doc in docs if not _finished(doc, board.get(doc.rel, []))]
        finished = [(doc, None) for doc in docs if _finished(doc, board.get(doc.rel, []))]
        count = len(visible)
        heading = (f"{count} plan{'s' if count != 1 else ''} "
                   f"{'is' if count == 1 else 'are'} open.")
    if not docs:
        heading = "No plans yet."
    sub = ""
    if not docs:
        globs = ", ".join(config.plans)
        sub = f'<p class="sub">The config&#x27;s <code>plans</code> globs are <code>{views.esc(globs)}</code>.</p>'
    field = (f'<input type="search" name="q" value="{views.esc(query)}" '
             'aria-label="Find a plan or a task" placeholder="Find a plan or a task">')
    clear = '<a class="btn btn-quiet" href="/plans">Clear</a>' if searching else ""
    form = (f'<form class="search" method="get" action="/plans" role="search">{field}'
            f'<button class="btn">Search</button>{clear}</form>')
    body = views._activity_notice(job)
    body += f'<div class="head"><h1>{heading}</h1>{sub}</div>{form}'
    if visible or (searching and docs):
        label = "Matching plans" if searching else "Open plans"
        rows = "".join(_plan_row(db, doc, board.get(doc.rel, []), match) for doc, match in visible)
        empty = '<p class="sub">No matching plans.</p>' if searching and not visible else ""
        body += f'<section class="block" aria-label="{label}"><ul class="plans">{rows}</ul>{empty}</section>'
    if finished:
        rows = "".join(_plan_row(db, doc, board.get(doc.rel, [])) for doc, _ in finished)
        count = len(finished)
        body += ('<section class="block" aria-label="Finished plans"><details class="fold" id="finished">'
                 f'<summary><b>Finished</b><span class="soft">{count} plan{"s" if count != 1 else ""}</span></summary>'
                 f'<div><ul class="plans">{rows}</ul></div></details></section>')
    return views._frame(db, config, home, token, request_path, "Plans", body,
                        refresh=2, current="plans")
