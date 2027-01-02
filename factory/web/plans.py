"""Plan documents discovered in the checkout, rendered against the local board."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, unquote, urlencode, urlsplit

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


def _sync_form(token: str, next_: str) -> str:
    return views.action_form("sync", token, next_, "Load plans", "factory sync")


def _board_rows(db, doc: PlanDoc, rows):
    return next((tasks for _, tasks in observe.plan_groups(db, rows)
                 if tasks and tasks[0]["plan"] == doc.rel), [])


def _strip(db, rows, empty_label: str = "") -> str:
    infos = [views.status(db, row) for row in rows]
    _, aria = views._counts(rows, infos)
    squares = "".join(f'<i class="{info.css}"></i>' for info in infos)
    return (f'<span class="strip" role="img" aria-label="{views.esc(aria or empty_label)}">'
            f'{squares}</span>')


def _page_head(db, doc: PlanDoc, rows, config) -> str:
    counts, _ = views._counts(rows, [views.status(db, row) for row in rows])
    spent = f"${sum(row['cost_usd'] or 0 for row in rows):.2f}"
    facts = (
        '<dl class="facts">'
        f'<div><dt>tasks</dt><dd>{_strip(db, rows)}</dd></div>'
        f'<div><dt>status</dt><dd>{views.esc(counts)}</dd></div>'
        f'<div><dt>spent</dt><dd>{spent}</dd></div>'
        f'<div><dt>file</dt><dd>{views.esc(doc.rel)}</dd></div></dl>'
    )
    crumbs = ('<ol class="crumbs"><li><a href="/">Board</a></li>'
              '<li><a href="/plans">Plans</a></li>'
              f'<li>{views.esc(doc.name)}</li></ol>')
    actions = _page_actions(db, doc, rows, config)
    return (f'<div class="page-head">{crumbs}<h1 class="lede">{views.esc(doc.title)}</h1>'
            f'{facts}{actions}</div>')


def _page_actions(db, doc: PlanDoc, rows, config) -> str:
    if not rows:
        return ""
    from ..scheduler import startable

    plan = views.board_plan(db, config, doc.name, rows)
    run = ""
    if any(startable(db, plan, row["id"], set()) for row in rows):
        run = f'<a class="btn" href="/run?plan={quote(doc.name, safe="")}">Run plan</a>'
    board = f'<a class="btn btn-quiet" href="/#plan-{quote(doc.name, safe="")}">Show on the board</a>'
    return f'<div class="page-acts">{run}{board}</div>'


def _drift(doc: PlanDoc, rows) -> tuple[list[str], list[str], list[str]]:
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
        return f'<div class="notice notice-bad" role="status"><span>{views.esc(text)}</span></div>'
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
    text = ("This plan has changed since the board loaded it: " + ", ".join(parts)
            + ". Load plans to bring the board up to date.")
    return ('<div class="notice notice-you" role="status">'
            f'<span>{views.esc(text)}</span>{_sync_form(token, _url(doc))}</div>')


def _task_href(tid: str, by_id) -> str:
    return (f"/tasks/{quote(tid, safe='')}" if tid in by_id
            else f"#task-{quote(tid, safe='')}")


def _link_task_id(tid: str, by_id) -> str:
    return f'<a href="{views.esc(_task_href(tid, by_id))}">{views.esc(tid)}</a>'


def _link_ids(text: str, by_id) -> str:
    out, at = [], 0
    for match in re.finditer(r"[a-z0-9]+(?:-[a-z0-9]+)*-t\d{2}[a-z]?", text):
        out.append(views.esc(text[at:match.start()]))
        out.append(_link_task_id(match.group(0), by_id))
        at = match.end()
    out.append(views.esc(text[at:]))
    return "".join(out)


def _goal(task: contracts.Task) -> str:
    rendered = markdown.render(task.goal).html
    match = re.fullmatch(r"<p>(.*)</p>", rendered, re.S)
    if match:
        return match.group(1)
    return rendered or views.esc(task.goal)


def _task_row(db, task: contracts.Task, by_id, link, term) -> str:
    row = by_id.get(task.id)
    if row is None:
        state = '<span class="status s-new"><i class="mark"></i>Not loaded</span>'
        ident = f'<span class="id">{views.esc(task.id)}</span>'
        why = ""
        if task.depends_on:
            why = "waits for " + ", ".join(_link_task_id(dep, by_id) for dep in task.depends_on)
        attempts, cost = 0, None
    else:
        info = views.status(db, row)
        state = views.status_html(info)
        ident = (f'<a class="id" href="/tasks/{quote(task.id, safe="")}">'
                 f'{views.esc(task.id)}</a>')
        why = _link_ids(db.readiness(task.id), by_id) if info.kind == "waiting" or row["claim"] else ""
        url = views.safe_url(row["pr_url"])
        number = views._pr_number(url)
        if url and number:
            pr = f'<a href="{views.esc(url)}">pull request #{number}</a>'
            why = (why + " · " if why else "") + pr
        attempts, cost = row["attempts"], row["cost_usd"]
    what = f'<div class="goal">{_goal(task)}</div>'
    if why:
        what += f'<div class="why">{why}</div>'
    builds = f"{attempts} build" + ("s" if attempts != 1 else "") if attempts else ""
    cost_text = f"${cost:.2f}" if cost is not None else ""
    end = (f'<div class="end"><span class="num quiet">{views.esc(task.risk)}</span>'
           f'<span class="num quiet builds">{builds}</span>'
           f'<span class="num cost">{cost_text}</span></div>')
    return (f'<li class="row" id="task-{views.esc(task.id)}">{state}{ident}'
            f'<div class="what">{what}</div>{end}</li>')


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
                f'<i class="{info.css}"></i>{label}</a>')

    @staticmethod
    def _code(body: str) -> str:
        text = body.removesuffix("\n")
        return f'<pre class="code"><code>{views.esc(text)}</code></pre>'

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
        rows = "".join(_task_row(self.db, task, self.by_id, self.link, self.term) for task in tasks)
        count = len(tasks)
        summary = f"The contracts as written, {count} task" + ("s" if count != 1 else "")
        return (f'<ul class="rows task-cards">{rows}</ul>'
                f'<details class="fold" id="contracts-{self.contract_block}">'
                f'<summary>{summary}</summary><pre class="code"><code>{views.esc(body)}</code></pre></details>')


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
    return ('<nav class="toc" aria-labelledby="h-toc"><h2 id="h-toc">Contents</h2>'
            f'<ol>{"".join(items)}</ol></nav>')


def plan_page(db, doc: PlanDoc, docs: list[PlanDoc], config, home, port, token: str) -> str:
    rows = db.tasks()
    board = _board_rows(db, doc, rows)
    renderer = _Renderer(db, doc, docs, rows)
    rendered = markdown.render(doc.text, fence=renderer.fence, link=renderer.link, term=renderer.term)
    body = (_page_head(db, doc, board, config) + _notice(doc, rows, token)
            + f'<div class="doc">{_contents(rendered.headings)}<div class="prose">{rendered.html}</div></div>')
    return views._page(doc.name, config.name, home, port, body, current="plans")


def _awaiting_board(doc: PlanDoc) -> bool:
    return bool(doc.tasks) or doc.error is not None


def _search_form(query: str) -> str:
    clear = '<a class="btn btn-quiet" href="/plans">Clear</a>' if query else ""
    return (f'<form class="plan-search" method="get" action="/plans">'
            f'<div class="field"><label for="plan-search-q">Search plans</label>'
            f'<input id="plan-search-q" type="search" name="q" value="{views.esc(query)}" '
            'aria-describedby="plan-search-hint" autocomplete="off">'
            '<span class="hint" id="plan-search-hint">Name, title, path or task ID</span></div>'
            f'<div class="plan-search-actions"><button class="btn" type="submit">Search</button>'
            f'{clear}</div></form>')


def _search_hit(doc: PlanDoc, query: str) -> tuple[PlanDoc, str | None] | None:
    """Return a document and, for an ID-only hit, its first matching task ID."""
    metadata = any(query in field.casefold() for field in (doc.name, doc.title, doc.rel))
    task_id = next((task.id for task in doc.tasks if query in task.id.casefold()), None)
    if not metadata and task_id is None:
        return None
    return doc, None if metadata else task_id


def _finished(doc: PlanDoc, board) -> bool:
    return (doc.error is None and bool(doc.tasks) and bool(board)
            and not any(_drift(doc, board))
            and all(row["status"] in observe.DONE for row in board))


def _plan_item(db, doc: PlanDoc, board, task_id: str | None = None, folded: bool = False) -> str:
    if board:
        counts, _ = views._counts(board, [views.status(db, row) for row in board])
        empty_label = ""
    else:
        awaiting = _awaiting_board(doc)
        counts = "Not on the board yet" if awaiting else "No task contracts"
        empty_label = "not on the board" if awaiting else "no task contracts"
    match = ""
    if task_id is not None:
        href = f"{_url(doc)}#task-{quote(task_id, safe='')}"
        match = (f'<span class="plan-match">Matching task '
                 f'<a href="{views.esc(href)}">{views.esc(task_id)}</a></span>')
    path_class = "plan-path plan-path-finished" if folded else "plan-path"
    return (f'<li id="plan-{views.esc(doc.name)}">'
            f'<a class="plan-name" href="{_url(doc)}">{views.esc(doc.name)}</a>'
            f'{_strip(db, board, empty_label)}'
            f'<span class="plan-about"><span class="plan-title">{views.esc(doc.title)}</span>'
            f'<span class="{path_class}">{views.esc(doc.rel)}</span>{match}</span>'
            f'<span class="plan-end"><span class="plan-counts">{views.esc(counts)}</span>'
            f'<span class="num">{views._plan_cost(board)}</span></span></li>')


def plans_page(db, docs: list[PlanDoc], config, home, port, token: str, query: str = "") -> str:
    query = query.strip()
    rows = db.tasks()
    ordered = sorted(docs, key=lambda doc: (doc.name, doc.rel))
    groups = observe.plan_groups(db, rows)
    board_by_path = {tasks[0]["plan"]: tasks for _, tasks in groups if tasks}
    working = sum(bool(board_by_path.get(doc.rel)) and any(
        row["status"] not in ("merged", "abandoned", "on_hold")
        for row in board_by_path[doc.rel]) for doc in ordered)
    unloaded = sum(_awaiting_board(doc) and not board_by_path.get(doc.rel) for doc in ordered)
    if query:
        folded_query = query.casefold()
        visible = [hit for doc in ordered if (hit := _search_hit(doc, folded_query)) is not None]
        finished = []
        lede = f"{len(visible)} of {len(ordered)} plans"
    else:
        if ordered:
            lede = f"{len(ordered)} plan" + ("s" if len(ordered) != 1 else "") + f", {working} with work left."
            if unloaded:
                lede += f" {unloaded} " + ("isn't" if unloaded == 1 else "aren't") + " on the board yet."
        else:
            lede = "No plans yet."
        visible, finished = [], []
        for doc in ordered:
            target = finished if _finished(doc, board_by_path.get(doc.rel, [])) else visible
            target.append((doc, None))
    if not ordered:
        lede = "No plans yet."
    items = "".join(_plan_item(db, doc, board_by_path.get(doc.rel, []), task_id)
                    for doc, task_id in visible)
    listing = f'<ul class="plan-list">{items}</ul>'
    if query and not visible and ordered:
        listing += '<p class="empty">No matching plans.</p>'
    if finished:
        folded = "".join(_plan_item(db, doc, board_by_path.get(doc.rel, []), folded=True)
                         for doc, _ in finished)
        label = "1 finished plan" if len(finished) == 1 else f"{len(finished)} finished plans"
        listing += (f'<details class="finished plans-finished" id="finished">'
                    f'<summary>{label}</summary><ul class="plan-list">{folded}</ul></details>')
    empty = ""
    if not ordered:
        empty = ('<p class="fine">The config\'s <code>plans</code> globs are '
                 f'<code>{views.esc(", ".join(config.plans))}</code>.</p>')
    heading = (f'<h2 id="h-plans">Plans <span class="count">{len(ordered)}</span> '
               f'<span class="aside mono">{views.esc(", ".join(config.plans))}</span></h2>')
    section = (f'<section class="block" aria-labelledby="h-plans">{heading}{_search_form(query)}'
               f'{listing}</section>')
    body = f'<div class="page-head"><h1 class="lede">{views.esc(lede)}</h1>{empty}</div>{section}'
    next_ = "/plans" + ("?" + urlencode({"q": query}) if query else "")
    return views._page("Plans", config.name, home, port, body, refresh=2, current="plans",
                       top_end=_sync_form(token, next_))


def plan_error(name: str, matches: list[PlanDoc], config, home, port) -> str:
    if matches:
        paths = ", ".join(doc.rel for doc in sorted(matches, key=lambda doc: doc.rel))
        lede = f"{name} names more than one plan doc: {paths}"
    else:
        lede = f"{name} isn't a plan in this repository"
    body = (f'<div class="page-head"><h1 class="lede">{views.esc(lede)}</h1>'
            '<p class="fine"><a href="/plans">Back to all plans</a></p></div>')
    return views._page("Plans", config.name, home, port, body, current="plans")
