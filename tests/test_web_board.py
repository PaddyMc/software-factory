"""The Board renders board.load in order, counts needs, folds long errors,
marks and links every plan task, drops the old page furniture, keeps every
action reachable, and escapes task, agent and record text.
"""
import datetime as dt
import html
import os
import re

import pytest

from factory import board
from factory.web.server import App
from test_web import Recording, _add, _board, _contract, _get, _post, open_db
from test_web_land import H1, H2, LAND_CONFIG, _cache, _instance, _record


@pytest.fixture
def land_repo(repo):
    (repo / ".factory/config.yaml").write_text("name: demo\n" + LAND_CONFIG)
    return repo


def _state(home, land=True):
    database = open_db(home)
    try:
        return board.load(database, home, land, dt.datetime.now(dt.timezone.utc))
    finally:
        database.close()


def _section(body, label):
    if label == "needs":
        match = re.search(r'<section class="block" aria-label="Needs you">(.*?)</section>', body, re.S)
    else:
        match = re.search(rf'<section class="block" aria-labelledby="h-{label}">(.*?)</section>', body, re.S)
    return match.group(1) if match else ""


def _row_keys(section):
    keys = []
    for heading in re.findall(r'<h3>(.*?)</h3>', section, re.S):
        link = re.search(r'<a href="/tasks/[^"]+">([^<]+)</a>', heading)
        if link:
            keys.append(html.unescape(link.group(1)))
        else:
            label = re.sub(r"<[^>]+>", "", heading)
            keys.append("landing" if label.startswith("Landing stopped") else
                        "trunk" if label.startswith("The trunk") else html.unescape(label).strip())
    return keys


def _busy(home):
    db = _board(home, [_contract(task) for task in
                       ("failed-t01", "record-t02", "waits-t03", "live-t04", "next-t05",
                        "merged-t06", "hold-t07", "plain-t08")])
    _add(db, [_contract("done-t01")], "docs/plans/done/done.md")
    note = "unit tests failed\ntest_web.py::test_old -- AssertionError"
    db.update("failed-t01", status="failed", note=note)
    run = db.start_run("failed-t01", "build", "build", 1)
    db.finish_run(run, "error", "unit tests failed")
    db.conn.execute("UPDATE runs SET ended_at=? WHERE id=?",
                    ((dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=3)).isoformat(), run))
    db.update("record-t02", status="pr_open", pr_url="https://github.test/pr/42", candidate_sha=H1)
    db.update("waits-t03", status="pr_open", pr_url="https://github.test/pr/43", candidate_sha=H2)
    db.update("live-t04", status="building", progress="build#1 step 14/120")
    db.claim("live-t04", os.getpid())
    db.update("merged-t06", status="merged")
    db.update("hold-t07", status="abandoned")
    db.update("plain-t08", status="failed", note="one line only")
    db.update("done-t01", status="merged")
    record = _record("record-t02", H1, "you", "risk_high", pr_url="https://github.test/pr/42")
    waits = _record("waits-t03", H2, "waits", reason="CI is running.")
    stopped = _instance("laptop", "laptop", stopped_at=dt.datetime.now(dt.timezone.utc).isoformat(),
                        stop_reason="PipelineError: git worktree add failed\nfatal: the worktree exists")
    _cache(db, tasks=[("record-t02", record), ("waits-t03", waits)], instances=[("laptop", stopped)])
    db.close()


def test_the_board_lists_what_board_load_lists_in_its_order(home, land_repo):
    _busy(home)
    state = _state(home)
    _, _, body = _get(App(home, land_repo))
    assert _row_keys(_section(body, "needs")) == [need.key for need in state.needs]
    assert _row_keys(_section(body, "run")) == [run.id for run in state.running]
    assert _row_keys(_section(body, "landing")) == [entry.id for entry in state.landing]
    chips = re.search(r'<div class="chips">(.*?)</div>', _section(body, "next"), re.S).group(1)
    next_ids = re.findall(r'<a href="/tasks/[^"]+"><i class="mark s-ready"></i>([^<]+)</a>', chips)
    assert next_ids == state.next
    positions = [body.index('aria-label="Needs you"')] + [body.index(f'id="h-{name}"')
                for name in ("run", "landing", "next", "plans")]
    assert positions == sorted(positions)


def test_the_heading_and_title_count_what_needs_you_and_one_line_says_what_runs_and_lands(home, land_repo):
    _busy(home)
    state = _state(home)
    _, _, body = _get(App(home, land_repo))
    assert f'<h1>{len(state.needs)} things need you.</h1>' in body
    assert f'<title>{len(state.needs)} need you · demo</title>' in body
    assert '<p class="sub">1 task is running and 1 pull request is waiting to land.</p>' in body
    db = open_db(home)
    db.conn.execute("DELETE FROM tasks")
    db.conn.commit()
    _add(db, [_contract("single-t01")])
    db.update("single-t01", status="failed", note="one failure")
    _cache(db, instances=[("devbox", _instance("devbox", "devbox"))])
    db.close()
    _, _, one = _get(App(home, land_repo))
    assert '<h1>1 thing needs you.</h1>' in one and '<title>1 needs you · demo</title>' in one
    db = open_db(home)
    db.conn.execute("DELETE FROM tasks")
    db.conn.commit()
    db.close()
    _, _, empty = _get(App(home, land_repo))
    assert '<p class="sub">' not in empty


def test_the_quiet_board_says_nothing_needs_you(home, land_repo):
    db = _board(home, [_contract("live-t01")])
    db.update("live-t01", status="building", progress="build#1 step 1/8")
    db.claim("live-t01", os.getpid())
    _cache(db, instances=[("devbox", _instance("devbox", "devbox"))])
    db.close()
    app = App(home, land_repo)
    _, _, body = _get(app)
    assert '<h1>Nothing needs you.</h1>' in body and '<title>Nothing needs you · demo</title>' in body
    assert 'aria-label="Needs you"' not in body
    assert 'id="h-run"' in body and 'id="h-plans"' in body
    app.launcher = Recording(exit_code=0, output="Done: factory sync")
    status, headers, _ = _post(app, "status", {"next": "/"})
    assert status == 303
    _, _, noticed = _get(app, headers["Location"])
    assert re.search(r'<main class="wrap"[^>]*>\s*<div class="notice" role="status">', noticed)
    assert "Show the command" in noticed


def test_an_error_is_one_sentence_with_the_recorded_text_behind_show_the_error(home, land_repo):
    _busy(home)
    _, _, body = _get(App(home, land_repo))
    needs = _section(body, "needs")
    failed = re.search(r'<li class="row">(?:(?!</li>).)*failed-t01.*?</li>', needs, re.S).group(0)
    assert '<p class="why">Unit tests failed</p>' in failed
    assert '<details class="more" id="why-failed-t01"><summary>Show the error</summary><pre class="output">' in failed
    assert "test_web.py::test_old -- AssertionError" in failed
    assert 'id="why-plain-t08"' not in needs
    landing = re.search(r'<li class="row">(?:(?!</li>).)*Landing stopped.*?</li>', needs, re.S).group(0)
    assert "PipelineError" not in re.search(r'<p class="why">(.*?)</p>', landing, re.S).group(1)
    assert 'id="why-landing"' in landing and "PipelineError: git worktree add failed" in landing


def test_each_plan_line_has_one_mark_per_task_and_links_its_tasks_when_opened(home, land_repo):
    _busy(home)
    state = _state(home)
    _, _, body = _get(App(home, land_repo))
    plans = _section(body, "plans")
    demo = re.search(r'<details id="plan-demo">(.*?)</details>', plans, re.S).group(1)
    strip = re.search(r'<span class="strip"[^>]*>(.*?)</span>', demo, re.S).group(1)
    marks = re.findall(r'<i class="mark [^"]+" title="([^"]+)"></i>', strip)
    expected = next(plan for plan in state.plans if plan.name == "demo")
    assert [mark.split(":", 1)[0] for mark in marks] == [task_id for task_id, _ in expected.cells]
    assert all(re.match(r"[^:]+: \S", mark) for mark in marks)
    assert 'aria-label="' in demo and f'>{expected.merged} of {len(expected.cells)}</span>' in demo
    assert re.search(r'<span class="num cost">[^<]*</span>', demo)
    assert '<a class="btn btn-quiet go" href="/run?plan=demo" title="factory run demo">Run</a>' in demo
    assert '<b><a href="/plans/demo">demo</a></b>' in demo
    tasks = re.search(r'<ul class="tasks">(.*?)</ul>', demo, re.S).group(1)
    assert re.findall(r'<li class="task">.*?<a href="/tasks/[^"]+">([^<]+)</a>', tasks, re.S) == [task_id for task_id, _ in expected.cells]
    assert 'id="plan-done"' not in plans and '<a href="/plans#finished">1 finished</a>' in plans


def test_the_old_parts_are_gone_and_an_empty_board_says_how_to_load_plans(home, land_repo):
    _busy(home)
    app = App(home, land_repo)
    _, _, body = _get(app)
    for old in ('class="tally"', 'land-banner', 'class="worker"', 'Search plans', 'id="finished"', 'h-you'):
        assert old not in body
    db = open_db(home)
    db.conn.execute("DELETE FROM tasks")
    db.conn.commit()
    db.close()
    _, _, empty = _get(app)
    assert '<h1>No tasks yet.</h1>' in empty and '<title>No tasks yet · demo</title>' in empty
    main = re.search(r'<main class="wrap"[^>]*>(.*?)</main>', empty, re.S).group(1)
    assert '<p class="soft">Load your plans with factory sync.</p>' in main
    assert main.count("Load plans") == 1
    assert 'action="/actions/sync"' in main and 'title="factory sync"' in main
    assert f'name="token" value="{app.token}"' in main and "<section" not in main


def test_every_action_stays_reachable_from_the_board(home, repo):
    db = _board(home, [_contract(task) for task in ("failed-t01", "gone-t02", "open-t03", "live-t04", "ready-t05")])
    db.update("failed-t01", status="failed", pr_url="https://github.test/pr/41", note="failed")
    db.update("gone-t02", status="building")
    db.update("open-t03", status="pr_open", pr_url="https://github.test/pr/43")
    db.update("live-t04", status="building")
    db.claim("live-t04", os.getpid())
    db.close()
    app = App(home, repo)
    _, _, body = _get(app)
    assert '<a class="btn" href="/run?task=failed-t01" title="factory run failed-t01">Run again</a>' in body
    menu = re.search(r'<details class="menu" id="do-failed-t01"><summary aria-label="More actions">•••</summary><div>(.*?)</div></details>', body, re.S).group(1)
    assert 'action="/actions/abandon"' in menu and 'name="target" value="failed-t01"' in menu
    assert 'name="next" value="/"' in menu and f'name="token" value="{app.token}"' in menu
    assert "Put on hold" in menu and "Open pull request #41" in menu
    assert 'action="/actions/status"' in body and "Check GitHub" in body
    assert '<a class="btn btn-quiet" title="factory stop live-t04" href="/confirm?action=stop&amp;target=live-t04">Stop</a>' in body
    assert '<a class="btn btn-quiet go" href="/run?plan=demo" title="factory run demo">Run</a>' in body
    assert '<a class="btn" href="https://github.test/pr/43">Open #43</a>' in body
    assert "Load plans" in body


def test_text_from_tasks_agents_and_records_is_escaped(home, land_repo):
    payload = '<script>alert("x")</script>'
    db = _board(home, [_contract("failed-t01", f"Goal {payload}"), _contract("record-t02"),
                        _contract("live-t03", f"Run {payload}"), _contract("waits-t04"), _contract("evil-t05")])
    db.update("failed-t01", status="failed", note=f"failed {payload}\nmore")
    db.update("record-t02", status="pr_open", pr_url="https://github.test/pr/42", candidate_sha=H1)
    db.update("evil-t05", status="pr_open", pr_url="javascript:alert(1)")
    db.update("live-t03", status="building")
    db.claim("live-t03", os.getpid())
    db.heartbeat("live-t03", f'→ run(command=echo {payload})')
    db.update("waits-t04", status="pr_open", pr_url="https://github.test/pr/44", candidate_sha=H2)
    record = _record("record-t02", H1, "you", reason=f"Review {payload}", pr_url="https://github.test/pr/42")
    waits = _record("waits-t04", H2, "waits", reason=f"Waiting {payload}")
    stopped = _instance("laptop", "laptop", stopped_at=dt.datetime.now(dt.timezone.utc).isoformat(),
                        stop_reason=f"PipelineError: stopped {payload}\nmore")
    _cache(db, tasks=[("record-t02", record), ("waits-t04", waits)], instances=[("laptop", stopped)])
    db.close()
    _, _, body = _get(App(home, land_repo))
    escaped = html.escape(payload, quote=True)
    assert payload not in body and escaped in body
    assert 'href="javascript:' not in body
    assert f'title="Run {escaped}"' in body
    assert f'Review {escaped}' in body and f'Waiting {escaped}' in body
    assert f'stopped {escaped}' in body
