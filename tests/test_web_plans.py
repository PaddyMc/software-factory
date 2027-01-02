"""polish-t09: /plans and /plans/NAME match docs/design/webui/{plans,plan}.html."""

import html
import re
from dataclasses import replace
from urllib.parse import urlencode

from factory.db import open_db
from factory.web.server import App

from test_web import (PLAN, Recording, _add, _board, _Carried, _contract, _get, _post,
                      _plan_doc, _sync_doc, _write_plan)


def _row(body, name):
    match = re.search(rf'<li class="plan with-title" id="plan-{re.escape(name)}">(.*?)</li>', body, re.S)
    assert match, f"no plan row for {name}"
    return match.group(0)


def _task(body, task_id):
    match = re.search(rf'<li class="task" id="task-{re.escape(task_id)}">(.*?)</li>', body, re.S)
    assert match, f"no task row for {task_id}"
    return match.group(0)


def _finished(body):
    match = re.search(r'<details class="fold" id="finished"[^>]*>(.*?)</details>', body, re.S)
    return match


def _open_section(body):
    match = re.search(r'<section class="block" aria-label="(?:Open|Matching) plans">(.*?)</section>', body, re.S)
    assert match, "the page has no open/matching plans section"
    return match.group(1)


def _main(body):
    return re.search(r'<main class="wrap"[^>]*>(.*?)</main>', body, re.S).group(1)


def test_plans_lists_open_plans_then_the_finished_ones_in_one_folded_group(home, repo):
    db = _board(home, [_contract("demo-t01"), _contract("demo-t02")])
    db.update("demo-t01", status="merged", cost_usd=1.5)
    waiting = db.contract("demo-t02")
    db.upsert_task(replace(waiting, depends_on=("demo-t99",)))
    db.update("demo-t02", cost_usd=0.5)
    _add(db, [_contract("done-t01"), _contract("done-t02")], "docs/plans/done/done.md")
    _add(db, [_contract("held-t01")], "docs/plans/held/held.md")
    for task_id in ("done-t01", "done-t02"):
        db.update(task_id, status="merged")
    db.update("held-t01", status="abandoned")
    db.close()
    _write_plan(repo, _plan_doc("Demo", [_contract("demo-t01"),
                                         _contract("demo-t02", depends=["demo-t99"])]))
    for name in ("done", "held"):
        (repo / "docs/plans" / name).mkdir()
    _write_plan(repo, _plan_doc("All done", [_contract("done-t01"), _contract("done-t02")]),
                "docs/plans/done/done.md")
    _write_plan(repo, _plan_doc("Held", [_contract("held-t01")]), "docs/plans/held/held.md")

    status, _, body = _get(App(home, repo), "/plans")
    assert status == 200
    assert '<div class="head"><h1>1 plan is open.</h1></div>' in body
    demo = _row(body, "demo")
    assert ('<span><a href="/plans/demo" title="docs/plans/demo/demo.md"><b>demo</b></a>'
            '<span class="title">Demo</span></span>') in demo
    assert ('<span class="strip" role="img" aria-label="1 merged, 1 waiting">'
            '<i class="mark s-merged" title="demo-t01: Merged"></i>'
            '<i class="mark s-waiting" title="demo-t02: Waiting"></i></span>') in demo
    assert '<span class="num">1 of 2</span><span class="num cost">$2.00</span>' in demo
    group = _finished(body)
    assert group and " open" not in group.group(0).split(">", 1)[0]
    assert '<summary><b>Finished</b><span class="soft">2 plans</span></summary>' in group.group(0)
    assert re.findall(r'<li class="plan with-title" id="plan-([^"]+)"', group.group(1)) == ["done", "held"]
    assert body.index(group.group(0)) > body.index('id="plan-demo"')
    assert '<main class="wrap" data-refresh="2">' in body
    assert '<link rel="stylesheet" href="/static/style.css">' in body
    for old in ("app.css", "live-dot", "h-plans", "plan-counts"):
        assert old not in body
    assert 'action="/actions/sync"' not in _main(body)


def test_invalid_changed_not_loaded_and_contract_free_plans_stay_open_and_say_so(home, repo):
    for name in ("hold", "wait", "stale", "broken", "draft", "notes"):
        (repo / "docs/plans" / name).mkdir()
    db = open_db(home)
    _sync_doc(db, repo, PLAN, (repo / PLAN).read_text())
    _sync_doc(db, repo, "docs/plans/hold/hold.md", _plan_doc("Held", [_contract("hold-t01")]))
    _sync_doc(db, repo, "docs/plans/wait/wait.md",
              _plan_doc("Waiting", [_contract("wait-t01", depends=["wait-t99"])]))
    _sync_doc(db, repo, "docs/plans/stale/stale.md",
              _plan_doc("Stale", [_contract("stale-t01", "Loaded goal"), _contract("stale-t02")]))
    _sync_doc(db, repo, "docs/plans/broken/broken.md", _plan_doc("Broken", [_contract("broken-t01")]))
    _write_plan(repo, _plan_doc("Draft", [_contract("draft-t01")]), "docs/plans/draft/draft.md")
    _add(db, [_contract("shadow-t01")], "docs/plans/shadow/shadow.md")
    _write_plan(repo, _plan_doc("Shadow", [_contract("shadow-t01")]), "docs/plans/shadow.md")
    _write_plan(repo, _plan_doc("Prose only"), "docs/plans/notes/prose.md")
    for task_id in ("demo-t01", "demo-t02", "hold-t01", "stale-t01", "stale-t02", "broken-t01"):
        db.update(task_id, status="abandoned" if task_id == "hold-t01" else "merged")
    db.close()
    # The file has one changed task and one removed task; the invalid file no longer parses.
    _write_plan(repo, _plan_doc("Stale", [_contract("stale-t01", "Changed goal")]),
                "docs/plans/stale/stale.md")
    _write_plan(repo, '# Plan: Broken\n\n```yaml\n- id: broken-t01\n  goal: "unterminated\n```\n',
                "docs/plans/broken/broken.md")

    body = _get(App(home, repo), "/plans")[2]
    assert '<h1>6 plans are open.</h1>' in body
    opened = _open_section(body)
    for name in ("broken", "draft", "prose", "shadow", "stale", "wait"):
        assert f'id="plan-{name}"' in opened
    for name in ("draft", "shadow"):
        row = _row(opened, name)
        assert '<span class="num">Not loaded</span>' in row
        assert 'aria-label="1 not loaded"' in row
        assert 'class="mark s-new"' in row
    assert '<span class="num">Changed</span>' in _row(opened, "stale")
    assert 'aria-label="1 merged"' in _row(opened, "stale")
    broken = _row(opened, "broken")
    assert '<span class="num">Invalid</span>' in broken
    assert '<span class="strip" role="img" aria-label=""></span>' in broken
    prose = _row(opened, "prose")
    assert '<span class="num">No tasks</span>' in prose
    assert '<span class="strip" role="img" aria-label=""></span>' in prose
    group = _finished(body)
    assert group and re.findall(r'id="plan-([^"]+)"', group.group(1)) == ["demo", "hold"]
    assert all(f'id="plan-{name}"' not in group.group(1)
               for name in ("broken", "draft", "prose", "shadow", "stale", "wait"))


def test_a_search_shows_every_match_unfolded_with_its_matching_task(home, repo):
    contracts = [_contract("demo-t01"), _contract("demo-t02", depends=["demo-t01"])]
    _write_plan(repo, _plan_doc("Demo", contracts))
    db = _board(home, contracts)
    db.update("demo-t01", status="merged", cost_usd=1.5)
    db.update("demo-t02", status="merged", cost_usd=0.5)
    db.close()
    app = App(home, repo)

    browse = _get(app, "/plans")[2]
    assert _finished(browse) and not re.search(r'<a[^>]*>\s*Clear\s*</a>', browse)
    body = _get(app, "/plans?" + urlencode({"q": "demo-t01"}))[2]
    assert '<h1>1 plan matches demo-t01.</h1>' in body
    assert _finished(body) is None
    row = _row(_open_section(body), "demo")
    assert '<span class="num">2 of 2</span><span class="num cost">$2.00</span>' in row
    assert ('<span class="title">Matching task <a href="/plans/demo#task-demo-t01">demo-t01</a></span>'
            in row)
    assert '<a class="btn btn-quiet" href="/plans">Clear</a>' in body

    assert '<h1>1 plan matches Demo.</h1>' in _get(app, "/plans?q=Demo")[2]
    query = 'nothing <here> & "now"'
    body = _get(app, "/plans?" + urlencode({"q": query}))[2]
    assert f'<h1>No plans match {html.escape(query, quote=True)}.</h1>' in body
    assert '<p class="sub">No matching plans.</p>' in body
    assert f'value="{html.escape(query, quote=True)}"' in body
    for query in ("", "   "):
        body = _get(app, "/plans?" + urlencode({"q": query}))[2]
        assert _finished(body) and '<a class="btn btn-quiet" href="/plans">Clear</a>' not in body


def test_a_checkout_without_plan_docs_says_so_and_names_its_globs(home, repo):
    _board(home).close()
    for path in sorted((repo / "docs/plans").rglob("*.md"), reverse=True):
        path.unlink()
    app = App(home, repo)
    for path in ("/plans", "/plans?q=anything"):
        body = _get(app, path)[2]
        assert ('<div class="head"><h1>No plans yet.</h1><p class="sub">The config&#x27;s '
                '<code>plans</code> globs are <code>docs/plans/**/*.md</code>.</p></div>') in body
        assert 'aria-label="Open plans"' not in body and 'aria-label="Matching plans"' not in body
        assert 'id="finished"' not in body


def test_a_plan_page_has_its_title_as_heading_and_its_marks_merged_cost_and_file_as_facts(home, repo):
    tasks = [_contract("demo-t01"), _contract("demo-t02"),
             _contract("demo-t03", depends=["missing-t01"]),
             _contract("demo-t04", depends=["missing-t02"]), _contract("demo-t05")]
    _write_plan(repo, _plan_doc("Demo workstream", tasks))
    db = _board(home, tasks[:4])
    db.update("demo-t01", status="merged", cost_usd=1.0)
    db.update("demo-t02", status="failed", cost_usd=0.5)
    db.close()
    app = App(home, repo)
    body = _get(app, "/plans/demo")[2]
    assert '<title>demo · demo</title>' in body
    assert '<p class="crumb"><a href="/plans">Plans</a></p><h1>Demo workstream</h1>' in body
    assert '<h1>Plan: Demo workstream</h1>' not in body
    facts = re.search(r'<dl class="facts">(.*?)</dl>', body, re.S).group(1)
    assert [html.unescape(label) for label in re.findall(r'<dt>(.*?)</dt> <dd>', facts)] == [
        "Tasks", "Merged", "Cost", "File"]
    assert ('<div><dt>Merged</dt> <dd>1 of 5</dd></div><div><dt>Cost</dt> <dd>$1.50</dd></div>'
            '<div><dt>File</dt> <dd>docs/plans/demo/demo.md</dd></div>') in facts
    assert ('aria-label="1 merged, 1 failed, 2 waiting, 1 not loaded"' in facts
            and 'class="mark s-new" title="demo-t05: Not loaded"' in facts)
    assert 'data-refresh' not in body

    db = open_db(home)
    for task_id in ("demo-t01", "demo-t02", "demo-t03", "demo-t04"):
        db.update(task_id, cost_usd=None)
    db.close()
    assert '<dt>Cost</dt>' not in _get(app, "/plans/demo")[2]
    _write_plan(repo, "# A document without contracts\n\nJust prose.\n", "docs/plans/plain.md")
    plain = _get(app, "/plans/plain")[2]
    assert '<h1>A document without contracts</h1>' in plain
    facts = re.search(r'<dl class="facts">(.*?)</dl>', plain, re.S).group(1)
    assert facts == '<div><dt>File</dt> <dd>docs/plans/plain.md</dd></div>'
    assert 'Run plan' not in plain
    _write_plan(repo, "Just prose, no heading.\n", "docs/plans/stem.md")
    assert '<h1>stem</h1>' in _get(app, "/plans/stem")[2]


def test_run_plan_appears_only_when_a_run_would_start_something(home, repo):
    db = _board(home, [_contract("demo-t01"), _contract("demo-t02", depends=["demo-t01"])])
    db.close()
    app = App(home, repo)
    run = '<a class="btn btn-main" href="/run?plan=demo" title="factory run demo">Run plan</a>'
    assert run in _get(app, "/plans/demo")[2]
    db = open_db(home)
    db.update("demo-t01", status="failed")
    db.close()
    assert run in _get(app, "/plans/demo")[2]
    db = open_db(home)
    db.update("demo-t01", status="merged")
    db.update("demo-t02", status="abandoned")
    db.close()
    body = _get(app, "/plans/demo")[2]
    assert run not in body and '/#plan-' not in body
    _write_plan(repo, _plan_doc("Draft", [_contract("draft-t01")]), "docs/plans/draft.md")
    body = _get(app, "/plans/draft")[2]
    assert run not in body and 'Run plan' not in body and '/#plan-' not in body


def test_the_drift_notice_offers_load_plans_and_an_invalid_plan_says_why(home, repo):
    contracts = [_contract("demo-t01"), _contract("demo-t02", depends=["demo-t01"])]
    _write_plan(repo, _plan_doc("Demo", contracts))
    db = _board(home, contracts)
    db.close()
    app = App(home, repo)
    assert '<div class="notice" role="status">' not in _get(app, "/plans/demo")[2]
    tasks = [_contract("demo-t01", "Changed goal"), _contract("demo-t03"), _contract("demo-t04")]
    _write_plan(repo, _plan_doc("Demo", tasks))
    body = _get(app, "/plans/demo")[2]
    notice = re.search(r'<div class="notice" role="status">.*?</form></div>', body, re.S).group(0)
    assert '<i class="mark s-attn"></i>' in notice
    assert 'This plan changed after the board loaded it: 2 new tasks, 1 changed, 1 removed.' in notice
    assert '<form method="post" action="/actions/sync">' in notice
    assert 'name="token"' in notice and 'name="next" value="/plans/demo"' in notice
    assert 'title="factory sync">Load plans</button>' in notice
    assert 'Load plans to bring the board up to date' not in notice

    _write_plan(repo, _plan_doc("Demo", [_contract("demo-t01", "Changed again"),
                                         _contract("demo-t02", depends=["demo-t01"])]))
    notice = re.search(r'<div class="notice" role="status">.*?</form></div>',
                       _get(app, "/plans/demo")[2], re.S).group(0)
    assert ': 1 changed.' in notice and 'new tasks' not in notice and 'removed' not in notice

    _write_plan(repo, '# Plan: Demo\n\n```yaml\n- id: demo-t01\n  goal: "unterminated\n```\n')
    body = _get(app, "/plans/demo")[2]
    notice = re.search(r'<div class="notice" role="status">.*?</div>', body, re.S).group(0)
    assert '<i class="mark s-failed"></i>' in notice
    assert 'The board can&#x27;t load this plan&#x27;s contracts:' in notice
    assert '<form' not in notice
    assert '<ul class="plans cards">' not in body and '<details class="more"' not in body
    assert '<pre><code>' in body and '<pre class="code">' not in body


def test_contracts_are_task_lines_with_anchors_dependency_links_and_the_yaml_behind_one_link(home, repo):
    tasks = [_contract("demo-t01", "Use `inline code`"),
             _contract("demo-t02", depends=["demo-t01"]),
             _contract("demo-t03", depends=["demo-t01", "ghost-t99"]),
             _contract("demo-t04")]
    text = ("# Plan: Demo\n\n## The work\n\n```yaml\n" + "".join(tasks[:2]) + "```\n\n"
            "```python\nprint('ok')\n```\n\n```yaml\n" + "".join(tasks[2:]) + "```\n")
    _write_plan(repo, text)
    db = _board(home, [tasks[0], tasks[1], tasks[3]])
    db.update("demo-t01", cost_usd=0.25)
    db.update("demo-t04", status="pr_open", pr_url="https://github.test/pr/7")
    db.close()
    body = _get(App(home, repo), "/plans/demo")[2]
    assert body.count('<ul class="plans cards">') == 2
    assert re.findall(r'<li class="task" id="task-([^"]+)">', body) == [
        "demo-t01", "demo-t02", "demo-t03", "demo-t04"]
    ready = _task(body, "demo-t01")
    assert '<i class="mark s-ready"></i><a href="/tasks/demo-t01">demo-t01</a>' in ready
    assert '<span class="soft">Ready</span><span class="num cost">$0.25</span>' in ready
    assert '<span class="goal">Use <code>inline code</code></span>' in ready
    waiting = _task(body, "demo-t02")
    assert ('<span class="waits">Waits for <a class="task-ref" href="/tasks/demo-t01">'
            '<i class="mark s-ready"></i>demo-t01</a> (queued)</span>') in waiting
    unloaded = _task(body, "demo-t03")
    assert '<i class="mark s-new"></i><span>demo-t03</span><span class="soft">Not loaded</span>' in unloaded
    assert ('Waits for <a class="task-ref" href="/tasks/demo-t01"><i class="mark s-ready"></i>'
            'demo-t01</a>, ghost-t99') in unloaded
    assert '<a href="https://github.test/pr/7">pull request #7</a>' in _task(body, "demo-t04")
    for number in (1, 2):
        assert (f'<details class="more" id="contracts-{number}"><summary>Show the contracts as written</summary>'
                '<pre><code>') in body
    assert "<pre><code>print(&#x27;ok&#x27;)</code></pre>" in body
    assert '<h2 id="the-work">The work</h2>' in body


def test_raw_html_in_a_plan_is_shown_as_text(home, repo):
    goal = "Goal with <script>alert(1)</script> and <img src=x onerror=alert(1)>"
    _write_plan(repo, f'''# Plan: <script>alert(1)</script> Demo

<script>alert(1)</script>

<div onmouseover="x()">hi</div>

Raw <img src=x onerror=alert(1)> image and a [bad](javascript:alert(1)) link.

```yaml
{_contract("demo-t01", goal=goal)}```
''')
    _board(home, [_contract("demo-t01", goal=goal)]).close()
    app = App(home, repo)
    body = _get(app, "/plans/demo")[2]
    assert "<script>alert" not in body
    assert html.escape("<script>alert(1)</script>", quote=True) in body
    assert html.escape('<div onmouseover="x()">hi</div>', quote=True) in body
    assert html.escape("<img src=x onerror=alert(1)>", quote=True) in body
    assert html.escape(goal, quote=True) in body
    assert 'href="javascript:' not in body
    assert '<span class="ref" title="javascript:alert(1)">bad</span>' in body
    for page in (body, _get(app, "/plans")[2]):
        carried = _Carried()
        carried.feed(page)
        assert carried.scripts == ["/static/app.js"]
        assert carried.dangerous == []


def test_the_plan_pages_wear_the_new_frame_and_keep_every_anchor(home, repo):
    contracts = [_contract("demo-t01"), _contract("demo-t02", depends=["demo-t01"])]
    _write_plan(repo, _plan_doc("Demo", contracts))
    db = _board(home, contracts)
    db.update("demo-t01", status="merged")
    db.update("demo-t02", status="merged")
    db.close()
    recording = Recording(exit_code=0, output="synced\n")
    app = App(home, repo, launch=recording)
    for path, next_ in (("/plans?q=demo", "/plans?q=demo"), ("/plans/demo", "/plans/demo")):
        body = _get(app, path)[2]
        assert '<link rel="stylesheet" href="/static/style.css">' in body
        assert '<header class="top">' in body
        assert '<a href="/plans" aria-current="page">Plans</a>' in body
        menu = re.search(r'<form method="post" action="/actions/sync">.*?</form>', body, re.S).group(0)
        assert f'name="next" value="{html.escape(next_, quote=True)}"' in menu
    assert 'id="finished"' in _get(app, "/plans")[2]

    status, headers, _ = _post(app, "sync", {"next": "/plans/demo"})
    assert status == 303
    body = _get(app, headers["Location"])[2]
    main = _main(body)
    assert main.lstrip().startswith('<div class="notice"')
    assert main.index('<div class="notice"') < main.index('<div class="head">')

    for path, message in (("/plans/nope", "nope isn&#x27;t a plan in this repository"),
                          ("/plans/look-t01", "look-t01 isn&#x27;t a plan in this repository")):
        status, _, body = _get(app, path)
        assert status == 404 and message in body
        assert '<link rel="stylesheet" href="/static/style.css">' in body
        assert '<a href="/plans">Back to all plans</a>' in body
    _write_plan(repo, _plan_doc("Twin"), "docs/plans/twin.md")
    status, _, body = _get(app, "/plans/demo")
    assert status == 200
    (repo / "docs/plans/other").mkdir()
    _write_plan(repo, _plan_doc("Other demo"), "docs/plans/other/demo.md")
    status, _, body = _get(app, "/plans/demo")
    assert status == 404
    assert 'demo names more than one plan doc:' in body
    assert '<a href="/plans">Back to all plans</a>' in body
