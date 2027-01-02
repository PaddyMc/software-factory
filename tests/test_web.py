"""The read-only board, its loopback HTTP server, and the `factory web` command."""

import datetime as dt
import hashlib
import html
import json
import os
import re
import shlex
import socket
import socketserver
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from collections import Counter
from pathlib import Path
from dataclasses import replace
from types import SimpleNamespace
from urllib.parse import parse_qs, quote, urlencode, urlsplit
from html.parser import HTMLParser

import pytest

from factory import board as board_model, contracts, observe
from factory.cli import main
from factory.contracts import Task, parse_text
from factory.db import open_db
from factory.web import jobs, server as web_server
from factory.web.server import App, make_server
from conftest import plan_text

PLAN = "docs/plans/demo/demo.md"
HOST = {"Host": "127.0.0.1:8765"}


def _contract(task_id, goal=None, depends=()):
    return f"""- id: {task_id}
  goal: {json.dumps(goal or f'Goal for {task_id}')}
  spec_refs: []
  depends_on: {json.dumps(list(depends))}
  non_goals: []
  acceptance: ["Done"]
  verification: ["true"]
  risk: low
"""


def _add(db, contracts, plan=PLAN):
    tasks = parse_text(plan_text("".join(contracts)), plan)
    db.sync({task.id: task for task in tasks})
    return tasks


def _board(home, contracts=(), plan=PLAN):
    db = open_db(home)
    if contracts:
        _add(db, contracts, plan)
    return db


def _at(seconds):
    if isinstance(seconds, str):       # a test can also name its recorded time exactly
        return seconds
    base = dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)
    return (base + dt.timedelta(seconds=seconds)).isoformat(timespec="milliseconds")


def _system(at, content, model="test/model"):
    return {"type": "system", "at": _at(at), "model": model, "max_steps": 20, "content": content}


def _human(at, content):
    return {"type": "human", "at": _at(at), "content": content}


def _ai(step, at, text="", calls=(), tokens=(100, 10), cost=0.001, reasoning=None, think=None):
    event = {
        "type": "ai", "at": _at(at), "step": step, "text": text,
        "usage": {"in": tokens[0], "out": tokens[1], "cache_read": 0}, "cost_usd": cost,
        "tool_calls": [{"name": name, "args": args} for name, args in calls],
    }
    if reasoning is not None:
        event["reasoning"] = reasoning
    if think is not None:
        event["usage"]["reasoning"] = think
    return event


def _tool(at, name, content):
    return {"type": "tool", "at": _at(at), "name": name, "content": content}


def _write_transcript(db, home, task_id, run_id, events):
    path = home / "transcripts" / task_id / f"{run_id:05d}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(event) + "\n" for event in events))
    db.conn.execute("UPDATE runs SET transcript=? WHERE id=?", (str(path), run_id))
    db.conn.commit()
    return path


def _dead_pid():
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait()
    return process.pid


def _get(app, path="/", headers=HOST, method="GET"):
    status, response_headers, body = app.handle(method, path, headers, b"")
    return status, dict(response_headers), body.decode()


def _post(app, action, fields=None, headers=None, body=None):
    fields = dict(fields or {})
    fields.setdefault("token", app.token)
    if body is None:
        body = urlencode(fields).encode()
    request_headers = {**HOST, "Content-Type": "application/x-www-form-urlencoded"}
    for name, value in (headers or {}).items():
        if value is None:
            request_headers = {key: existing for key, existing in request_headers.items()
                               if key.lower() != name.lower()}
        else:
            request_headers[name] = value
    status, response_headers, response_body = app.handle("POST", f"/actions/{action}", request_headers, body)
    return status, dict(response_headers), response_body.decode()


class Recording:
    """A launch double; optionally finish the command before the server starts waiting."""
    def __init__(self, exit_code=None, output="", pid=None):
        self.exit_code = exit_code
        self.output = output
        self.pid = pid
        self.calls = []

    def __call__(self, argv, cwd):
        self.calls.append((argv, cwd))
        directory = Path(argv[-1])
        if self.exit_code is not None:
            (directory / "output.log").write_text(self.output)
            (directory / "result.json").write_text(json.dumps({
                "exit": self.exit_code,
                "ended_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            }))
        return SimpleNamespace(pid=self.pid)


def _job_dir(home, number, command=None, kind="quick", target="", minutes=1, pid=None,
             exit_code=None, output=""):
    directory = home / "web" / "jobs" / f"{number:06d}"
    directory.mkdir(parents=True)
    started = dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=minutes)
    (directory / "job.json").write_text(json.dumps({
        "argv": [sys.executable, "-m", "factory.cli", "sync"],
        "command": command or "factory sync", "kind": kind, "target": target,
        "started_at": started.isoformat(timespec="seconds"), "pid": pid, "root": "/repo",
    }))
    (directory / "output.log").write_text(output)
    if exit_code is not None:
        ended = started + dt.timedelta(seconds=9)
        (directory / "result.json").write_text(json.dumps({
            "exit": exit_code, "ended_at": ended.isoformat(timespec="seconds"),
        }))
    return directory


def test_board_sentence_and_counts_match_factory_top(home, repo):
    contracts = [_contract(f"many-t{i:02d}") for i in range(1, 14)]
    contracts[-1] = _contract("many-t13", depends=["many-t10"])
    db = _board(home, contracts)
    statuses = ["planning", "building", "reviewing", "verifying", "pr_open", "conflict", "ci_failed",
                "changes_requested", "merged", "failed", "abandoned", "queued", "queued"]
    for index, status in enumerate(statuses, 1):
        db.update(f"many-t{index:02d}", status=status, cost_usd=index / 100,
                  pr_url=f"https://github.test/pr/{index}" if status == "pr_open" else None)
    expected = observe.render_top(db, home, width=200).splitlines()[0]
    state = board_model.load(db, home, False, dt.datetime.now(dt.timezone.utc))
    db.close()

    status, _, body = _get(App(home, repo))
    assert status == 200
    numbers = {name: int(re.search(rf"(\d+) {name}", expected).group(1))
               for name in ("running", "ready", "waiting")}
    spent = re.search(r"spent \$(\d+\.\d\d)", expected).group(1)
    assert len(state.running) == 0
    assert len(state.next) == numbers["ready"]
    assert f"<h1>{len(state.needs)} things need you.</h1>" in body
    assert f"<title>{len(state.needs)} need you · demo</title>" in body
    assert '<p class="sub">' not in body and 'aria-labelledby="h-run"' not in body
    assert f"${state.spent:.2f} today" in body
    assert '<h2 id="h-next">Next <span>1, when a slot is free</span></h2>' in body
    assert '<span class="num">1 of 13</span><span class="num cost">$0.91</span>' in body
    assert 'class="tally"' not in body
    assert "1 waiting" in body and "1 on hold" in body


def test_needs_you_lists_each_task_waiting_on_you_with_its_next_step(home, repo):
    db = _board(home, [_contract(f"needs-t{i:02d}") for i in range(1, 12)])
    db.update("needs-t01", status="building", progress="build#1 step 2/20")
    db.claim("needs-t01", _dead_pid())
    db.update("needs-t02", status="failed", note="unit tests failed\nmore detail")
    db.update("needs-t03", status="conflict", note="conflicts with main",
              pr_url="https://github.test/pr/39")
    db.update("needs-t04", status="ci_failed", note="tests failed on the PR",
              pr_url="https://github.test/pr/40")
    db.update("needs-t05", status="changes_requested", note="review asks for a test",
              pr_url="https://github.test/pr/41")
    db.update("needs-t06", status="pr_open", pr_url="https://github.test/pr/42")
    db.update("needs-t07", status="pr_open", pr_url="https://github.test/pr/43", stacked_on="needs-t10")
    db.update("needs-t08", status="building")
    db.claim("needs-t08", os.getpid())
    db.update("needs-t09", status="queued")
    db.update("needs-t10", status="merged")
    db.update("needs-t11", status="abandoned")
    state = board_model.load(db, home, False, dt.datetime.now(dt.timezone.utc))
    db.close()

    _, _, body = _get(App(home, repo))
    section = re.search(r'<section class="block" aria-label="Needs you">(.*?)</section>', body, re.S).group(1)
    ids = re.findall(r'<h3><a href="/tasks/[^"]+">([^<]+)</a>', section)
    assert ids == [need.key for need in state.needs]
    for need in state.needs:
        assert html.escape(need.reason, quote=True) in section
    for expected in (
            "stopped working", "failed", "has conflicts", "fails CI", "has a review to address"):
        assert expected in section
    assert '<a class="btn" href="https://github.test/pr/42">Open #42</a>' in section
    assert section.count("Open pull request") == 3
    assert '<details class="more" id="why-needs-t02"><summary>Show the error</summary>' in section
    for task_id in ("needs-t08", "needs-t09", "needs-t10", "needs-t11"):
        assert f'<h3><a href="/tasks/{task_id}">{task_id}</a>' not in section


def test_the_web_pages_call_the_security_role_a_security_reviewer():
    """The `security` role is called `security reviewer` on the web pages — like `review` is called
    `reviewer` — even when the run records the flow step's own name."""
    from factory.web import views
    assert views._role_word({"role": "review", "step": None}) == "reviewer"
    assert views._role_word({"role": "security", "step": "audit"}) == "security reviewer"
    assert views._role_word({"role": "security", "step": None}) == "security reviewer"


def test_running_tasks_show_their_step_activity_and_quiet_time(home, repo):
    db = _board(home, [_contract("run-t01", "Build the whole feature"), _contract("run-t02")])
    db.update("run-t01", status="building", attempts=1)
    db.claim("run-t01", os.getpid())
    run = db.start_run("run-t01", "build", 1)
    db.progress("run-t01", run, "build#1 step 14/120 · 12k in / 1k out", 14, 12000, 1000, 0.25)
    db.heartbeat("run-t01", "run(command=uv run pytest -q)")
    at = dt.datetime.now(dt.timezone.utc)
    db.update("run-t01", started_at=(at - dt.timedelta(seconds=123)).isoformat(timespec="seconds"),
              heartbeat_at=(at - dt.timedelta(seconds=8)).isoformat(timespec="seconds"))
    db.update("run-t02", status="reviewing", progress="collecting review context")
    db.claim("run-t02", os.getpid())
    db.close()

    _, _, body = _get(App(home, repo))
    running = re.search(r'<section class="block" aria-labelledby="h-run">(.*?)</section>', body, re.S).group(1)
    assert '<span title="run(command=uv run pytest -q)">Building</span>' in running
    assert '<span>14 of 120 steps</span>' in running
    assert '<progress class="meter" value="14" max="120" aria-label="14 of 120 steps"></progress>' in running
    assert "run(command=uv run pytest -q)" in running
    assert ">2m</span>" in running and "$0.25" in running
    assert 'title="Build the whole feature"' in running
    assert "<span>Reviewing</span>" in running
    assert running.count("<progress") == 1


def test_plans_show_one_square_per_task_and_finished_plans_collapse(home, repo):
    db = _board(home, [
        _contract("mix-t01"), _contract("mix-t02", depends=["mix-t01"]),
        _contract("mix-t03", depends=["mix-t02"]), _contract("mix-t04", depends=["mix-t03"]),
    ], "docs/plans/mix/mix.md")
    db.update("mix-t01", status="merged", attempts=1, cost_usd=1.0)
    db.update("mix-t02", status="ci_failed", attempts=1, cost_usd=2.0)
    db.update("mix-t03", status="failed", attempts=3, cost_usd=0.5)
    _add(db, [_contract("done-t01"), _contract("done-t02", depends=["done-t01"])], "docs/plans/done/done.md")
    db.update("done-t01", status="merged")
    db.update("done-t02", status="merged")
    db.close()

    _, _, body = _get(App(home, repo))
    assert '<details id="plan-mix">' in body
    assert '<details id="plan-mix" open>' not in body
    mix = re.search(r'<details id="plan-mix">(.*?)</summary>', body, re.S).group(1)
    strip = re.search(r'<span class="strip"[^>]*>(.*?)</span>', mix, re.S).group(1)
    assert re.findall(r'<i class="mark ([^"]+)" title="([^"]+)"></i>', strip) == [
        ("s-merged", "mix-t01: Merged"), ("s-attn", "mix-t02: CI failing"),
        ("s-failed", "mix-t03: Failed"), ("s-waiting", "mix-t04: Waiting")]
    assert 'aria-label="1 merged, 1 CI failing, 1 failed, 1 waiting"' in mix
    assert '<span class="num">1 of 4</span><span class="num cost">$3.50</span>' in mix
    assert ('<a class="btn btn-quiet go" href="/run?plan=mix" title="factory run mix">Run</a>') in mix
    assert '<a href="/plans#finished">1 finished</a>' in body
    assert 'id="finished"' not in body and 'id="plan-done"' not in body


# ------------------------------- every plan starts closed (compact-status-t03)


def test_board_starts_every_plan_closed_with_all_task_links(home, repo):
    db = _board(home, [
        _contract("live-t01", depends=["live-t03"]), _contract("live-t02", depends=["live-t01"]),
        _contract("live-t03"), _contract("live-t04", depends=["live-t02"]),
    ], "docs/plans/live/live.md")
    db.update("live-t01", status="failed", note="gates failed")
    db.update("live-t02", status="pr_open", pr_url="https://github.test/pr/3")
    db.update("live-t03", status="building")
    db.claim("live-t03", os.getpid())
    _add(db, [_contract("idle-t01"), _contract("idle-t02", depends=["idle-t01"])],
         "docs/plans/idle/idle.md")
    _add(db, [_contract("fin-t01"), _contract("fin-t02", depends=["fin-t01"])],
         "docs/plans/fin/fin.md")
    db.update("fin-t01", status="merged")
    db.update("fin-t02", status="merged")
    state = board_model.load(db, home, False, dt.datetime.now(dt.timezone.utc))
    db.close()

    _, _, body = _get(App(home, repo))
    tags = re.findall(r"<details\b[^>]*>", body)
    assert tags and not any(re.search(r"\bopen\b", tag) for tag in tags)

    plans = re.search(r'<section class="block" aria-labelledby="h-plans">(.*?)</section>',
                      body, re.S).group(1)
    heading = re.search(r'<h2 id="h-plans">(.*?)</h2>', plans, re.S).group(1)
    assert '<span>2 open</span>' in heading
    assert '<a href="/plans#finished">1 finished</a>' in heading
    plan_ids = re.findall(r'<details id="plan-([^"]+)">', plans)
    assert plan_ids == [plan.name for plan in state.plans]

    assert 'id="finished"' not in plans and 'id="plan-fin"' not in plans

    live = re.search(r'<details id="plan-live">(.*?)</details>', plans, re.S).group(1)
    assert '<b>live</b>' in live
    assert live.count('<summary class="plan">') == 1
    assert re.findall(r'<li class="task">.*?<a href="/tasks/([^"]+)">([^<]+)</a>', live, re.S) == [
        ("live-t03", "live-t03"), ("live-t01", "live-t01"),
        ("live-t02", "live-t02"), ("live-t04", "live-t04")]
    assert '<span class="goal" title="Goal for live-t03">Goal for live-t03</span>' in live
    assert 'title="live-t04: Waiting"' in live

    idle = re.search(r'<details id="plan-idle">(.*?)</details>', plans, re.S).group(1)
    assert re.findall(r'<li class="task">.*?<a href="/tasks/([^"]+)">([^<]+)</a>', idle, re.S) == [
        ("idle-t01", "idle-t01"), ("idle-t02", "idle-t02")]

    needs = re.search(r'<section class="block" aria-label="Needs you">(.*?)</section>',
                      body, re.S).group(1)
    assert re.findall(r'<h3><a href="/tasks/([^"]+)">([^<]+)</a>', needs) == [
        ("live-t01", "live-t01"), ("live-t02", "live-t02")]

    running = re.search(r'<section class="block" aria-labelledby="h-run">(.*?)</section>',
                        body, re.S).group(1)
    assert '<h2 id="h-run">Running <span>1</span></h2>' in running
    assert re.findall(r'<h3><a href="/tasks/([^"]+)">([^<]+)</a>', running) == [
        ("live-t03", "live-t03")]
    assert '<main class="wrap" data-refresh="2">' in body


def test_board_keeps_plan_actions_and_links_to_search(home, repo):
    db = _board(home, [_contract("act-t01"), _contract("act-t02", depends=["act-t01"])])
    db.update("act-t01", cost_usd=1.25)
    db.update("act-t02", cost_usd=0.5)
    _add(db, [_contract("stuck-t01"), _contract("stuck-t02", depends=["stuck-t01"])],
         "docs/plans/stuck/stuck.md")
    db.update("stuck-t01", status="pr_open", pr_url="https://github.test/pr/7")
    state = board_model.load(db, home, False, dt.datetime.now(dt.timezone.utc))
    db.close()

    _, _, body = _get(App(home, repo))
    heading = re.search(r'<h2 id="h-plans">(.*?)</h2>', body, re.S).group(1)
    assert '<span>2 open</span>' in heading
    assert "Search plans" not in body
    assert '<details id="plan-stuck" open>' not in body
    assert re.findall(r'<details id="plan-([^"]+)">', body) == [plan.name for plan in state.plans]

    demo = re.search(r'<details id="plan-demo">(.*?)</summary>', body, re.S).group(1)
    assert '<b><a href="/plans/demo">demo</a></b>' in demo
    assert 'aria-label="1 ready, 1 waiting"' in demo
    assert '<span class="num">0 of 2</span><span class="num cost">$1.75</span>' in demo
    assert '<a class="btn btn-quiet go" href="/run?plan=demo" title="factory run demo">Run</a>' in demo

    stuck = re.search(r'<details id="plan-stuck">(.*?)</summary>', body, re.S).group(1)
    assert 'aria-label="1 PR open, 1 waiting"' in stuck
    assert "<b>stuck</b>" in stuck and "Read the plan" not in stuck
    assert 'title="factory run stuck"' not in stuck
    assert body.count('href="/plans/demo"') >= 1


def test_empty_board_says_how_to_load_plans(home, repo):
    _board(home).close()
    app = App(home, repo)
    status, _, body = _get(app)
    assert status == 200
    assert '<h1>No tasks yet.</h1>' in body
    assert '<title>No tasks yet · demo</title>' in body
    assert '<p class="fine">Load your plans with factory sync.</p>' in body
    main = re.search(r'<main class="wrap"[^>]*>(.*?)</main>', body, re.S).group(1)
    form = re.search(r'<form method="post" action="/actions/sync">(.*?)</form>', main, re.S).group(1)
    assert '<button class="btn" title="factory sync">Load plans</button>' in form
    assert f'name="token" value="{app.token}"' in form
    assert main.count("Load plans") == 1
    assert "<section" not in main
    assert "Nothing needs you right now." not in body


def test_board_escapes_text_from_tasks_and_agents(home, repo):
    payload = "<script>alert(1)</script>"
    db = _board(home, [_contract("safe-t01", payload), _contract("safe-t02"), _contract("safe-t03")])
    db.update("safe-t01", status="failed", note=payload)
    db.update("safe-t02", status="building")
    db.claim("safe-t02", os.getpid())
    db.heartbeat("safe-t02", payload)
    db.update("safe-t03", status="pr_open", pr_url="javascript:alert(1)")
    db.close()

    _, _, body = _get(App(home, repo))
    assert payload not in body
    assert body.count("&lt;script&gt;alert(1)&lt;/script&gt;") >= 3
    assert 'href="javascript:' not in body
    assert "javascript:alert(1)" not in body


def test_only_get_requests_for_localhost_are_answered(home, repo):
    _board(home).close()
    app = App(home, repo)
    responses = []
    status, headers, _ = _get(app, method="POST")
    assert status == 405 and headers["Allow"] == "GET, HEAD"
    responses.append((status, headers))
    status, headers, _ = _get(app, headers={"Host": "evil.example:8765"})
    assert status == 403
    responses.append((status, headers))
    status, headers, _ = _get(app, headers={})
    assert status == 403
    responses.append((status, headers))
    for host in ("localhost:9000", "127.0.0.1:8765"):
        status, headers, _ = _get(app, headers={"hOsT": host})
        assert status == 200
        responses.append((status, headers))
    status, headers, _ = _get(app, method="HEAD")
    assert status == 200
    responses.append((status, headers))
    for path in ("/static/../db.py", "/static/fonts/OFL-dmmono.txt", "/factory.db"):
        status, headers, _ = _get(app, path)
        assert status == 404 and 'href="/"' in _
        responses.append((status, headers))

    for _, headers in responses:
        assert headers["Content-Security-Policy"] == web_server.CSP
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Referrer-Policy"] == "no-referrer"
        assert headers["Cache-Control"] == "no-store"
        assert "Access-Control-Allow-Origin" not in headers


def test_the_web_reads_the_board_read_only(home, repo, monkeypatch):
    db = _board(home, [_contract("read-t01")])
    db.close()
    path = home / "factory.db"
    before = path.read_bytes()
    captured = []
    real_open = web_server.open_db

    class Capture:
        def __init__(self, db):
            self.db = db
            self.closed = False

        def __getattr__(self, name):
            return getattr(self.db, name)

        def close(self):
            self.closed = True       # keep the actual connection open so the test can try a write

    def capture(home, readonly=False):
        db = real_open(home, readonly=readonly)
        wrapped = Capture(db)
        captured.append((wrapped, readonly))
        return wrapped

    monkeypatch.setattr(web_server, "open_db", capture)
    status, _, _ = _get(App(home, repo))
    assert status == 200 and len(captured) == 1
    request, readonly = captured[0]
    try:
        assert readonly is True and request.closed
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            request.db.update("read-t01", note="not allowed")
        assert path.read_bytes() == before
        assert hashlib.sha256(path.read_bytes()).digest() == hashlib.sha256(before).digest()
    finally:
        request.db.close()


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.references = []
        self.scripts = []
        self.mains = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        for name in ("href", "src"):
            if name in values:
                self.references.append((tag, name, values[name]))
        if tag == "script":
            self.scripts.append(values)
        if tag == "main":
            self.mains.append(values)


def test_pages_and_static_files_load_nothing_from_the_network(home, repo):
    db = _board(home, [_contract("local-t01")])
    db.update("local-t01", status="pr_open", pr_url="https://github.test/pr/9")
    db.close()
    app = App(home, repo)
    _, _, body = _get(app)
    parser = _Links()
    parser.feed(body)
    for _, _, reference in parser.references:
        assert reference.startswith("/") or reference == "https://github.test/pr/9"
    assert parser.scripts == [{"src": "/static/app.js", "defer": None}]
    assert parser.mains[0]["data-refresh"] == "2"
    for path in ("/static/app.css", "/static/app.js"):
        status, _, content = _get(app, path)
        assert status == 200
        assert "http://" not in content and "https://" not in content
    forms = re.findall(r'<form\b[^>]*action="([^"]+)"', body)
    assert forms and all(action.startswith("/actions/") for action in forms)


def test_task_page_shows_the_contract_with_what_it_waits_for_and_what_needs_it(home, repo):
    contract = """- id: page-t02
  goal: "Show the whole contract"
  spec_refs: ["docs/plans/webui.md#task-page", "docs/design/webui/task.html"]
  depends_on: ["page-t01"]
  non_goals: ["Editing the contract", "Adding action forms"]
  acceptance: ["Every contract item is visible", "Dependencies link to their pages"]
  verification: ["uv run pytest -q tests/test_web.py", "git diff --check"]
  risk: medium
"""
    db = _board(home, [
        _contract("page-t01"), contract, _contract("page-t03", depends=["page-t02"]),
    ])
    db.update("page-t01", status="ci_failed")
    db.update("page-t02", status="failed", attempts=3, cost_usd=0.42, branch="factory/page-t02",
              base_ref="factory/page-t01", base_sha="55d7f91abcdef", pr_url="https://github.test/pr/42")
    db.close()

    app = App(home, repo)
    status_code, _, body = _get(app, "/tasks/page-t02")
    assert status_code == 200
    assert "<title>Show the whole contract · demo</title>" in body
    assert '<li><a href="/">Board</a></li>' in body
    assert '<li><a href="/plans/demo#task-page-t02">demo</a></li>' in body
    assert "<li>page-t02</li>" in body
    assert '<div class="task-id"><span>page-t02</span><span class="status s-failed">' in body
    assert '<h1 class="task-goal">Show the whole contract</h1>' in body
    facts = re.search(r'<dl class="facts">(.*?)</dl>', body, re.S).group(1)
    for fact in (
            "<dt>risk</dt><dd>medium</dd>", "<dt>builds</dt><dd>3</dd>", "<dt>cost</dt><dd>$0.42</dd>",
            "<dt>branch</dt><dd>factory/page-t02</dd>",
            "<dt>built on</dt><dd>factory/page-t01 at 55d7f91</dd>",
            '<dt>pull request</dt><dd><a href="https://github.test/pr/42">pull request</a></dd>'):
        assert fact in facts

    section = re.search(r'<section class="block contract" aria-labelledby="h-contract">(.*?)</section>',
                        body, re.S).group(1)
    for heading in ("Done when", "Not part of it", "Checked with", "Waits for", "Needed by", "Reads"):
        assert f"<h3>{heading}</h3>" in section
    for text in ("Every contract item is visible", "Dependencies link to their pages",
                 "Editing the contract", "Adding action forms"):
        assert f"<li>{text}</li>" in section
    for command in ("uv run pytest -q tests/test_web.py", "git diff --check"):
        assert (f'<div class="cmd"><code>{command}</code>'
                '<button class="copy" type="button" hidden>Copy</button></div>') in section
    assert section.count('<div class="cmd">') == 2
    waits = re.search(r'<h3>Waits for</h3>\s*<ul class="deps">(.*?)</ul>', section, re.S).group(1)
    needed = re.search(r'<h3>Needed by</h3>\s*<ul class="deps">(.*?)</ul>', section, re.S).group(1)
    assert '<span class="status s-attn"><i class="mark"></i>CI failing</span>' in waits
    assert '<a class="mono" href="/tasks/page-t01">page-t01</a>' in waits
    assert '<span class="status s-waiting"><i class="mark"></i>Waiting</span>' in needed
    assert '<a class="mono" href="/tasks/page-t03">page-t03</a>' in needed
    assert '<li class="mono">docs/plans/webui.md#task-page</li>' in section
    assert '<li class="mono">docs/design/webui/task.html</li>' in section
    assert body.count("<button") == 3
    assert body.count("<form") == 1
    assert 'title="factory abandon page-t02 --note &quot;put on hold from factory web&quot;"' in body

    _, _, sparse = _get(app, "/tasks/page-t01")
    sparse_facts = re.search(r'<dl class="facts">(.*?)</dl>', sparse, re.S).group(1)
    assert "<dt>risk</dt><dd>low</dd>" in sparse_facts
    for label in ("builds", "cost", "branch", "built on", "pull request"):
        assert f"<dt>{label}</dt>" not in sparse_facts


def test_task_page_lists_runs_newest_first_with_labels_outcomes_and_reports(home, repo):
    db = _board(home, [_contract("runs-t01")])
    now = dt.datetime.now(dt.timezone.utc)

    def stamp(run_id, minutes_ago, duration=None):
        started = now - dt.timedelta(minutes=minutes_ago)
        ended = started + dt.timedelta(seconds=duration) if duration is not None else None
        db.conn.execute("UPDATE runs SET started_at=?, ended_at=? WHERE id=?",
                        (started.isoformat(timespec="seconds"),
                         ended.isoformat(timespec="seconds") if ended else None, run_id))
        db.conn.commit()
        return started.isoformat(timespec="seconds")

    plan = db.start_run("runs-t01", "plan", 0, "models/glm-5.3")
    db.progress("runs-t01", plan, "planning", 14, 211000, 3000, 0.02)
    db.finish_run(plan, "done", "the plan")
    build = db.start_run("runs-t01", "build", 3, "openrouter/kimi-k3.1-pro")
    db.progress("runs-t01", build, "building", 31, 1204113, 14020, 0.11)
    db.finish_run(build, "committed (step limit)", "built <ok>")
    review = db.start_run("runs-t01", "review", 3, "deepseek-v4-pro")
    db.progress("runs-t01", review, "reviewing", 16, 402000, 6000, 0.04)
    db.finish_run(review, "APPROVE")
    gates = db.start_run("runs-t01", "verify", 2, step="gates")
    db.finish_run(gates, "fail unit_tests", "FAIL unit_tests\nsecond line")
    live = db.start_run("runs-t01", "build", 4, "provider/live-model")
    db.progress("runs-t01", live, "build#4 step 2/20", 2, 1000, 100, 0.01)
    started = {
        plan: stamp(plan, 31, 116), build: stamp(build, 13, 220), review: stamp(review, 9, 134),
        gates: stamp(gates, 6, 62), live: stamp(live, 4),
    }
    db.close()

    _, _, body = _get(App(home, repo), "/tasks/runs-t01")
    section = re.search(r'<section class="block" aria-labelledby="h-runs">(.*?)</section>', body, re.S).group(1)
    assert "Runs <span class=\"count\">5</span> <span class=\"aside\">Newest first</span>" in section
    assert '<p class="runs-head">Each line is one agent, or one pass of the gates.</p>' in section
    assert re.findall(r'<span class="run-name">([^<]+)</span>', section) == [
        "build 4", "gates, build 2", "review, build 3", "build 3", "plan",
    ]
    assert re.findall(r'<span class="outcome([^"]*)">', section) == [
        " o-live", " o-bad", " o-good", " o-good", " o-good",
    ]
    reports = re.findall(r'<details id="run-(\d+)-report"( open)?><summary>Report</summary>', section)
    assert [int(run_id) for run_id, _ in reports] == [live, gates, review, build, plan]
    assert [int(run_id) for run_id, open_ in reports if open_] == [live]
    assert '<li class="run is-live">' in section
    assert "committed (step limit)" in section
    assert "built &lt;ok&gt;" in section and "FAIL unit_tests\nsecond line" in section
    assert ('<span title="openrouter/kimi-k3.1-pro">kimi-k3.1-pro</span>, 31 steps, '
            '1,204k in, 14k out, $0.11') in section
    assert '<span title="deepseek-v4-pro">deepseek-v4-pro</span>, 16 steps, 402k in, 6k out, $0.04' in section
    assert (f'<time datetime="{started[gates]}" title="{started[gates]}">6 minutes</time> ago, '
            "took 1m02s") in section
    assert "Read the transcript" not in body


def test_transcript_page_shows_each_step_with_its_calls_and_results(home, repo):
    db = _board(home, [_contract("trace-t01")])
    run = db.start_run("trace-t01", "build", 3, "run/model")
    prompt = "Follow the <rules> & build."
    message = "Implement <trace-t01> & test it."
    model = "openrouter:moonshotai/kimi-k3.1-pro"
    events = [
        _system(0, prompt, model),
        _human(1, message),
        _ai(1, 4.1, "I'll read the view first.", [
            ("read_file", {"path": "factory/web/views.py", "content": "SHOULD_NOT_APPEAR"}),
        ], (18000, 210), 0.004),
        _tool(6.1, "read_file", "file contents"),
        _ai(2, 10.0, "Now I'll test and inspect.", [
            ("run", {"command": "uv run pytest -q"}),
            ("read_file", {"path": "tests/test_web.py", "start": 1}),
        ], (24000, 412), 0.006),
        _tool(12.0, "run", "exit 0\n1 passed"),
        _tool(50.0, "read_file", "test source"),
        _ai(3, 53.2, "All done.", tokens=(25000, 388), cost=0.020),
    ]
    _write_transcript(db, home, "trace-t01", run, events)
    db.finish_run(run, "committed")
    db.close()

    status, _, body = _get(App(home, repo), f"/tasks/trace-t01/runs/{run}")
    assert status == 200
    assert "<title>trace-t01, build 3 · demo</title>" in body
    assert '<li><a href="/">Board</a></li>' in body
    assert '<li><a href="/plans/demo#task-trace-t01">demo</a></li>' in body
    assert '<li><a href="/tasks/trace-t01">trace-t01</a></li>' in body
    assert "<li>build 3</li>" in body
    assert '<div class="task-id"><span>build 3</span><span class="outcome o-good">committed</span></div>' in body
    assert '<h1 class="task-goal">What the builder did, step by step.</h1>' in body

    rows = observe.trace_rows(events)

    def tokens(count):
        return f"{count:,}" if count < 1000 else f"{count / 1000:,.0f}k"

    costs = [row["cost"] for row in rows if row["cost"] is not None]
    mix = Counter()
    for row in rows:
        for call in row["calls"]:
            name = call.split("(")[0]
            if name:
                mix[name] += 1
    expected_facts = [
        ("model", model),
        ("steps", str(len(rows))),
        ("tokens", f"{tokens(sum(row['ctx_in'] for row in rows))} in, "
                   f"{tokens(sum(row['out'] for row in rows))} out"),
        ("cost", f"${sum(costs):.2f}"),
        ("time", f"{observe.human_secs(sum(row['model_s'] or 0 for row in rows))} in the model, "
                 f"{observe.human_secs(sum(row['tools_s'] for row in rows))} in tools"),
        ("tools", ", ".join(f"{name} {count}" for name, count in mix.most_common())),
    ]
    facts = re.search(r'<dl class="facts">(.*?)</dl>', body, re.S).group(1)
    assert re.findall(r"<dt>([^<]+)</dt>", facts) == [name for name, _ in expected_facts]
    for name, value in expected_facts:
        assert f"<div><dt>{name}</dt><dd>{html.escape(value, quote=True)}</dd></div>" in facts
    assert expected_facts[-1] == ("tools", "read_file 2, run 1")
    assert "final answer" not in body

    assert (f'<details class="fold" id="t-system"><summary>What the agent was told '
            f'({len(prompt):,} characters)</summary><pre class="result">'
            f'{html.escape(prompt, quote=True)}</pre></details>') in body
    assert (f'<details class="fold" id="t-task"><summary>The task it was given '
            f'({len(message):,} characters)</summary><pre class="result">'
            f'{html.escape(message, quote=True)}</pre></details>') in body
    assert re.findall(r'<div class="step-n">Step (\d+)</div>', body) == ["1", "2", "3"]
    for row in rows:
        model_time = "-" if row["model_s"] is None else f"{row['model_s']:.1f}s"
        timing = f"{model_time} in the model"
        if row["tools_s"] >= 1.0:
            timing += f", {observe.human_secs(row['tools_s'])} in tools"
        step_facts = [timing, f"{tokens(row['ctx_in'])} in, {tokens(row['out'])} out"]
        if row["cost"] is not None:
            step_facts.append(f"${row['cost']:.3f}")
        assert f'<div class="step-facts">{"<br>".join(step_facts)}</div>' in body
    for text in ("I'll read the view first.", "Now I'll test and inspect.", "All done."):
        assert f'<p class="says">{html.escape(text, quote=True)}</p>' in body

    ordered = [
        "<b>read_file</b>(path=factory/web/views.py)",
        '<pre class="result">file contents</pre>',
        "<b>run</b>(command=uv run pytest -q)",
        '<pre class="result">exit 0\n1 passed</pre>',
        "<b>read_file</b>(path=tests/test_web.py, start=1)",
        '<pre class="result">test source</pre>',
    ]
    positions = [body.index(fragment) for fragment in ordered]
    assert positions == sorted(positions)
    assert "SHOULD_NOT_APPEAR" not in body
    assert '<div class="thinks">' not in body and 'class="thinks-' not in body


def test_long_results_are_folded_and_refusals_flagged(home, repo):
    db = _board(home, [_contract("fold-t01")])
    run = db.start_run("fold-t01", "build", 1)
    long = "<script>alert(1)</script>" + "x" * 2000
    long_refused = "refused: " + "y" * 2000
    boundary = "b" * 2000
    events = [
        _ai(1, 0, calls=[
            ("run", {"command": "long"}), ("run", {"command": "short"}),
            ("run", {"command": "refused"}), ("run", {"command": "long-refused"}),
            ("run", {"command": "boundary"}),
        ], cost=None),
        _tool(1, "run", long),
        _tool(2, "run", "ok"),
        _tool(3, "run", "refused: denied"),
        _tool(4, "run", long_refused),
        _tool(5, "run", boundary),
        {"type": "stopped", "at": _at(6), "reason": "step limit", "steps": 1},
    ]
    _write_transcript(db, home, "fold-t01", run, events)
    db.finish_run(run, "committed (step limit)")
    db.close()

    status, _, body = _get(App(home, repo), f"/tasks/fold-t01/runs/{run}")
    assert status == 200
    fold = re.search(r'<details class="fold" id="t-1-0">(.*?)</details>', body, re.S).group(1)
    assert f"<summary>Result, {len(long):,} characters</summary>" in fold
    assert f'<pre class="result">{html.escape(long, quote=True)}</pre>' in fold
    assert '<pre class="result">ok</pre>' in body
    assert '<pre class="result refused">refused: denied</pre>' in body
    refused_fold = re.search(r'<details class="fold" id="t-1-3">(.*?)</details>', body, re.S).group(1)
    assert f"<summary>Result, {len(long_refused):,} characters</summary>" in refused_fold
    assert f'<pre class="result refused">{html.escape(long_refused, quote=True)}</pre>' in refused_fold
    assert 'id="t-1-1"' not in body and 'id="t-1-2"' not in body
    assert f'<pre class="result">{boundary}</pre>' in body
    assert "Result, 2,000 characters" not in body
    assert 'id="t-1-4"' not in body
    assert '<p class="stopped">Stopped: step limit</p>' in body
    assert '<span class="outcome o-good">committed (step limit)</span>' in body
    assert "<script>alert(1)</script>" not in body
    assert html.escape("<script>alert(1)</script>", quote=True) in body


def test_transcript_page_shows_thoughts_above_what_the_step_said(home, repo):
    db = _board(home, [_contract("web-thoughts-t01")])
    run = db.start_run("web-thoughts-t01", "build", 1)
    thought = "Compare <script> & the result."
    events = [
        _system(0, "prompt"),
        _human(0.5, "task"),
        _ai(1, 1, "I checked.", [("read_file", {"path": "factory/web/views.py"})],
            reasoning=thought, think=152),
        _tool(2, "read_file", "source"),
        _ai(2, 3, "Done.", reasoning="No token count was reported."),
    ]
    _write_transcript(db, home, "web-thoughts-t01", run, events)
    db.finish_run(run, "committed")
    db.close()

    status, _, body = _get(App(home, repo), f"/tasks/web-thoughts-t01/runs/{run}")
    assert status == 200
    escaped = html.escape(thought, quote=True)
    assert (f'<div class="thinks"><div class="thinks-head">Thought, 152 tokens</div>'
            f'<p>{escaped}</p></div>') in body
    assert '<div class="thinks-head">Thought</div>' in body
    assert "&lt;script&gt;" in body and "&amp;" in body
    assert "<script>" not in body

    step_one = body[body.index('<div class="step-n">Step 1</div>'):
                    body.index('<div class="step-n">Step 2</div>')]
    thought_at = step_one.index('<div class="thinks">')
    assert thought_at < step_one.index('<p class="says">I checked.</p>')
    assert thought_at < step_one.index("<b>read_file</b>")


def test_long_thoughts_fold_after_their_opening(home, repo):
    db = _board(home, [_contract("thought-fold-t01")])
    run = db.start_run("thought-fold-t01", "build", 1)
    boundary = "a" * 800
    long = "x" * 300 + " " + "x" * 293 + "\n" + "y" * 251
    events = [
        _system(0, "prompt"),
        _ai(1, 1, reasoning=boundary),
        _ai(2, 2, reasoning=long, think=318),
    ]
    _write_transcript(db, home, "thought-fold-t01", run, events)
    db.finish_run(run, "committed")
    db.close()

    status, _, body = _get(App(home, repo), f"/tasks/thought-fold-t01/runs/{run}")
    assert status == 200
    assert f"<p>{boundary}</p>" in body
    assert 'id="t-1-thought"' not in body
    opening = f"<p>{'x' * 300} {'x' * 293}…</p>"
    fold = (f'<details class="fold" id="t-2-thought"><summary>The rest of the thought, 251 characters</summary>'
            f'<p>{"y" * 251}</p></details>')
    assert opening in body
    assert fold in body
    assert body.index(opening) < body.index(fold)
    assert long not in body


def test_a_step_that_thought_without_sharing_says_so(home, repo):
    db = _board(home, [_contract("hidden-thought-t01")])
    run = db.start_run("hidden-thought-t01", "build", 1)
    events = [
        _system(0, "prompt"),
        _ai(1, 1, "I can still answer.", reasoning="", think=121),
    ]
    _write_transcript(db, home, "hidden-thought-t01", run, events)
    db.finish_run(run, "committed")
    db.close()

    status, _, body = _get(App(home, repo), f"/tasks/hidden-thought-t01/runs/{run}")
    assert status == 200
    thought = ('<div class="thinks"><div class="thinks-head">Thought, 121 tokens</div>'
               '<p class="thinks-none">The model didn&#x27;t share its reasoning.</p></div>')
    says = '<p class="says">I can still answer.</p>'
    assert thought in body
    assert body.index(thought) < body.index(says)


def test_transcript_page_labels_model_time_and_thinking_tokens(home, repo):
    db = _board(home, [_contract("thought-facts-t01")])
    run = db.start_run("thought-facts-t01", "build", 1)
    events = [
        _system(0, "prompt"),
        _human(1, "task"),
        _ai(1, 4.1, "First", [("run", {"command": "fast"})], (18000, 210), 0.004,
            reasoning="First thought", think=9500),
        _tool(5.0, "run", "fast result"),
        _ai(2, 10.0, "Second", [("run", {"command": "slow"})], (24000, 412), 0.005,
            reasoning="Second thought", think=312),
        _tool(55.0, "run", "slow result"),
    ]
    _write_transcript(db, home, "thought-facts-t01", run, events)
    db.finish_run(run, "committed")
    old_run = db.start_run("thought-facts-t01", "build", 2)
    old_events = [_system(0, "prompt"), _ai(1, 2, "done")]
    _write_transcript(db, home, "thought-facts-t01", old_run, old_events)
    db.finish_run(old_run, "committed")
    db.close()

    status, _, body = _get(App(home, repo), f"/tasks/thought-facts-t01/runs/{run}")
    assert status == 200
    facts = re.search(r'<dl class="facts">(.*?)</dl>', body, re.S).group(1)
    assert '<div><dt>time</dt><dd>9s in the model, 45s in tools</dd></div>' in facts
    assert '<div><dt>tokens</dt><dd>42k in, 622 out (9,812 thinking)</dd></div>' in facts
    assert ('<div class="step-facts">4.1s in the model<br>18k in, 210 out<br>'
            '9500 thinking<br>$0.004</div>') in body
    assert ('<div class="step-facts">5.0s in the model, 45s in tools<br>24k in, 412 out<br>'
            '312 thinking<br>$0.005</div>') in body

    status, _, old_body = _get(App(home, repo), f"/tasks/thought-facts-t01/runs/{old_run}")
    assert status == 200
    assert "thinking" not in old_body
    old_facts = re.search(r'<dl class="facts">(.*?)</dl>', old_body, re.S).group(1)
    assert '<div><dt>time</dt><dd>2s in the model, 0s in tools</dd></div>' in old_facts


def test_transcript_page_refreshes_only_while_its_run_is_running(home, repo):
    db = _board(home, [_contract("live-t01")])
    run = db.start_run("live-t01", "build", 2)
    events = [_system(0, "prompt"), _ai(1, 2, "working")]
    _write_transcript(db, home, "live-t01", run, events)
    app = App(home, repo)

    status, _, body = _get(app, f"/tasks/live-t01/runs/{run}")
    assert status == 200
    assert '<main class="wrap" data-refresh="2">' in body
    assert '<span class="outcome o-live">running</span>' in body

    db.finish_run(run, "committed")
    db.close()
    status, _, body = _get(app, f"/tasks/live-t01/runs/{run}")
    assert status == 200
    assert '<main class="wrap">' in body
    assert "data-refresh" not in body
    assert '<span class="outcome o-good">committed</span>' in body


def test_a_half_written_transcript_line_is_skipped(home, repo):
    db = _board(home, [_contract("partial-t01")])
    run = db.start_run("partial-t01", "build", 1)
    result = "z" * 2001
    events = [
        _system(0, "prompt"),
        _human(0.5, "task"),
        "not an event object",
        {"at": _at(0.6)},
        _ai(1, 2, "Still working", [("run", {"command": "first"}), ("run", {"command": "second"})]),
        _tool(3, "run", result),
    ]
    path = _write_transcript(db, home, "partial-t01", run, events)
    filler = "half-written filler " * 110
    with path.open("a") as transcript:
        transcript.write('{"type": "tool", "name": "run", "content": "' + filler)
    db.close()

    status, _, body = _get(App(home, repo), f"/tasks/partial-t01/runs/{run}")
    assert status == 200
    assert '<p class="says">Still working</p>' in body
    assert "<b>run</b>(command=first)" in body and "<b>run</b>(command=second)" in body
    assert body.count('<div class="call">') == 2
    assert f'<summary>Result, {len(result):,} characters</summary>' in body
    assert result in body
    assert filler not in body
    assert body.count('id="t-1-') == 1


# -------------------------------- a task-wide thought timeline (thought-timeline-t03)


def _timeline_board(home):
    """tl-t01's five finished runs: the strict flow's tester, a build retry on a named flow step,
    a reviewer on attempt zero that shared no text, a build turn with no action to show, and a
    run whose transcript file never appeared. Plus a task whose only reply predates recorded
    thoughts, and one that has yet to record a run."""
    task = "tl-t01"
    long_thought = "The tester second thought opens the long way.\n\n" + "z" * 400
    long_reply = "Start of the tester reply.\n   with   folded\n\nspaces\n" + "y" * 190
    db = _board(home, [_contract(task), _contract("tl-silent-t01"), _contract("tl-fresh-t01")])

    tester = db.start_run(task, "test", 1, step="test")
    _write_transcript(db, home, task, tester, [
        _system(0, "SECRET-SYSTEM-PROMPT"),
        _human(1, "SECRET-TASK-MESSAGE"),
        _ai(1, "2026-12-02T09:00:03.000+00:00", "TESTER-REPLY-WITH-TOOLS",
            reasoning="The tester first thought reads the failing test.", think=152,
            calls=[("read_file", {"path": "SECRET-TOOL-ARGS"})]),
        _tool("2026-12-02T09:00:04.000+00:00", "read_file", "SECRET-TOOL-RESULT"),
        _ai(2, "2026-12-02T09:00:05.000+00:00", long_reply, reasoning=long_thought),
    ])
    db.finish_run(tester, "committed")

    builder = db.start_run(task, "build", 2, step="implement")
    _write_transcript(db, home, task, builder, [
        _ai(3, "2026-12-02T09:15:17.000+00:00", "I will fix the parser.",
            reasoning="The builder turn-three thought, first paragraph.\n\nIts second paragraph follows.",
            think=318, calls=[("read_file", {"path": "SECRET-TOOL-ARGS"}),
                              ("grep", {"pattern": "SECRET-TOOL-ARGS"})]),
        _ai(4, "2026-12-02T09:05:00.000+00:00", "Done for this turn.",   # earlier clock, later line
            reasoning="The builder turn-four thought was appended last."),
    ])
    db.finish_run(builder, "committed")

    reviewer = db.start_run(task, "review", 0, step="review")
    _write_transcript(db, home, task, reviewer, [
        _ai(1, "2026-12-02T09:20:00.000+00:00", "The reviewer reply.", reasoning="", think=121),
    ])
    db.finish_run(reviewer, "APPROVE")

    quiet = db.start_run(task, "build", 1, step="build")
    _write_transcript(db, home, task, quiet, [
        _ai(1, "2026-12-02T09:25:00.000+00:00", "",
            reasoning="The quiet run thought had no action to show."),
    ])
    db.finish_run(quiet, "committed")

    absent = db.start_run(task, "review", 2, step="review")
    db.conn.execute("UPDATE runs SET transcript=? WHERE id=?",
                    (str(home / "transcripts" / task / "absent.jsonl"), absent))
    db.conn.commit()
    db.finish_run(absent, "APPROVE")

    legacy = db.start_run("tl-silent-t01", "build", 1, step="build")
    _write_transcript(db, home, "tl-silent-t01", legacy, [
        _system(0, "prompt"),
        _ai(1, "2026-12-02T09:45:00.000+00:00", "A reply from before thoughts were recorded."),
    ])
    db.finish_run(legacy, "committed")
    db.close()
    return {"tester": tester, "builder": builder, "reviewer": reviewer, "quiet": quiet,
            "absent": absent, "reply": long_reply}


def _region(body, later, earlier=None):
    """The markup from the previous entry's thought through this one's, so one entry is asserted
    together with whatever labels the page renders beside it."""
    start = 0 if earlier is None else body.index(earlier) + len(earlier)
    return body[start:body.index(later) + len(later)]


def _filter_options(page, field):
    """One filter's (value, selected) option pairs, as the submitted URL would carry them."""
    select = re.search(rf'<select[^>]*\bname="{field}"[^>]*>(.*?)</select>', page, re.S)
    assert select, field
    options = []
    for attrs, text in re.findall(r"<option\b([^>]*)>([^<]*)</option>", select.group(1)):
        value = re.search(r'value="([^"]*)"', attrs)
        options.append((value.group(1) if value else text, "selected" in attrs))
    return options


def test_task_links_to_filterable_thought_timeline(home, repo, monkeypatch):
    ids = _timeline_board(home)
    app = App(home, repo)

    # the task page links its heading to the timeline, including before any thought is recorded
    for task_id in ("tl-t01", "tl-fresh-t01"):
        status, _, page = _get(app, f"/tasks/{task_id}")
        assert status == 200
        head = page[page.index('<div class="page-head">'):page.index('<section class="next-step"')]
        assert re.search(rf'<a[^>]*href="/tasks/{task_id}/thoughts"[^>]*>Thoughts</a>', head), task_id

    # an unknown task is a 404; a known task without recorded thoughts has an empty state
    status, _, missing = _get(app, "/tasks/tl-nope-t01/thoughts")
    assert status == 404
    assert "tl-nope-t01 isn&#x27;t on this board" in missing
    assert '<a href="/">Back to the board</a>' in missing
    for task_id in ("tl-silent-t01", "tl-fresh-t01"):
        status, _, empty = _get(app, f"/tasks/{task_id}/thoughts")
        assert status == 200, task_id
        assert re.search(r"(?i)no\s+(?:matching\s+|recorded\s+)?thoughts", empty), task_id
        assert "The tester first thought reads the failing test." not in empty

    # the timeline reads the board through one read-only connection, like every other page
    opened = []
    real_open = web_server.open_db

    def capture(home_path, readonly=False):
        opened.append(readonly)
        return real_open(home_path, readonly=readonly)

    monkeypatch.setattr(web_server, "open_db", capture)
    status, _, body = _get(app, "/tasks/tl-t01/thoughts")
    assert status == 200 and opened == [True]

    # the existing page layout, with ordinary HTML navigation only
    assert '<main class="wrap"' in body
    assert '<li><a href="/">Board</a></li>' in body
    assert '<li><a href="/tasks/tl-t01">tl-t01</a></li>' in body
    assert "<li>Thoughts</li>" in body
    title = re.search(r"<title>(.*?)</title>", body).group(1)
    assert "Thoughts" in title and "tl-t01" in title
    assert 'method="post"' not in body and "onclick" not in body

    # every entry of every run, in run ID then transcript order
    marks = ["The tester first thought reads the failing test.",
             "The tester second thought opens the long way.",
             "The builder turn-three thought, first paragraph.",
             "Its second paragraph follows.",
             "The builder turn-four thought was appended last.",
             "The reviewer reply.",
             "The quiet run thought had no action to show."]
    found = [body.index(mark) for mark in marks]
    assert found == sorted(found), "the timeline is not in run ID then transcript order"

    # the builder's entry carries the same labels as the CLI, including its run ID and clock time
    labels = _region(body, "The builder turn-four thought was appended last.",
                     earlier="The tester second thought opens the long way.")
    for pattern in (rf"\brun\W{{0,2}}{ids['builder']}\b", r"\bbuild\b",
                    r"flow\W{0,2}step\W{0,2}implement", r"attempt\W{0,2}2\b",
                    r"\b(?:turn|reply)\W{0,2}3\b"):
        assert re.search(pattern, labels, re.I), pattern
    assert "09:15:17" in labels

    # the whole saved thought shows, its paragraph break still legible
    assert "z" * 400 in body
    gap = body[body.index("opens the long way."):body.index("z" * 400)]
    assert re.search(r"\n|<br\b|</p>", gap)

    # a turn that called tools shows the tool names in their recorded order, and not its reply
    after = body[body.index("The builder turn-three thought, first paragraph."):]
    assert after.index("read_file") < after.index("grep")
    assert body.count("read_file") == 2 and body.count("grep") == 1

    # a turn with no tool calls shows a one-line reply excerpt, capped at 160 characters
    expected_excerpt = " ".join(ids["reply"].split())[:159] + "…"
    assert expected_excerpt in body
    assert "with   folded" not in body and "y" * 190 not in body

    # a reply that shared no text shows its thinking-token count, with the explanation
    review = _region(body, "The quiet run thought had no action to show.",
                     earlier="The builder turn-four thought was appended last.")
    assert re.search(r"attempt\W{0,2}0\b", review, re.I)
    assert "121" in review
    assert re.search(r"(?i)didn.{0,8}t share|did not share", review)   # the apostrophe may be escaped

    # the run whose file never arrived is identified, without losing the other runs or its path
    tail = body[body.index("The quiet run thought had no action to show."):]
    assert re.search(rf"\b{ids['absent']}\b", tail)
    assert re.search(r"(?i)unavailable|missing|absent|not found", tail)
    assert "absent.jsonl" not in body

    # prompts, call arguments, tool results and stored paths stay out of the timeline
    for secret in ("SECRET-SYSTEM-PROMPT", "SECRET-TASK-MESSAGE", "SECRET-TOOL-ARGS",
                   "SECRET-TOOL-RESULT", "TESTER-REPLY-WITH-TOOLS"):
        assert secret not in body, secret
    assert "/transcripts/" not in body and ".jsonl" not in body

    # three labeled GET filters sit above the entries, their choices from the task's run metadata
    form = re.search(r'<form method="get" action="/tasks/tl-t01/thoughts">(.*?)</form>', body, re.S)
    assert form and form.start() < body.index("The tester first thought reads the failing test.")
    assert "<button" in form.group(1)
    for field, label in (("role", "role"), ("step", "flow step"), ("attempt", "attempt")):
        marked = re.search(rf'<label[^>]*for="{field}"[^>]*>(.*?)</label>', body, re.S)
        assert marked, field
        assert label in re.sub(r"<[^>]+>", " ", marked.group(1)).lower()
    roles, steps, attempts = (_filter_options(body, name) for name in ("role", "step", "attempt"))
    assert {value for value, _ in roles} >= {"test", "build", "review"}
    assert {value for value, _ in steps} >= {"test", "implement", "review", "build"}
    assert {value for value, _ in attempts} >= {"0", "1", "2"}
    assert not [value for value, on in roles + steps + attempts if on and value]

    # the filters combine, and the URL carries them, so a bookmark or live refresh restores them
    status, _, filtered = _get(app, "/tasks/tl-t01/thoughts?role=build&step=implement&attempt=2")
    assert status == 200
    assert "The builder turn-three thought, first paragraph." in filtered
    assert "Its second paragraph follows." in filtered
    assert "The builder turn-four thought was appended last." in filtered
    for dropped in ("The tester first thought reads the failing test.",
                    "The tester second thought opens the long way.",
                    "The reviewer reply.", "The quiet run thought had no action to show."):
        assert dropped not in filtered
    for field, value in (("role", "build"), ("step", "implement"), ("attempt", "2")):
        assert [v for v, on in _filter_options(filtered, field) if on and v] == [value]
    assert re.search(r'<a[^>]*href="/tasks/tl-t01/thoughts"[^>]*>[^<]*[Cc]lear', filtered)

    # each filter works alone, and a selection with no matches explains itself
    for query, keep, drop in (
            ("role=test", "The tester first thought reads the failing test.",
             "The builder turn-three thought, first paragraph."),
            ("attempt=0", "The reviewer reply.",
             "The tester first thought reads the failing test."),
            ("role=build&attempt=0", None,
             "The builder turn-three thought, first paragraph.")):
        status, _, one = _get(app, f"/tasks/tl-t01/thoughts?{query}")
        assert status == 200
        if keep:
            assert keep in one
        else:
            assert re.search(r"(?i)no\s+(?:matching\s+|recorded\s+)?thoughts", one)
        assert drop not in one

    # the web entry point and the page route are documented
    root = Path(__file__).resolve().parents[1]
    assert re.search(r"(?i)thoughts", (root / "README.md").read_text())
    assert "/tasks/TASK/thoughts" in (root / "docs" / "reference.md").read_text()
    assert "/tasks/TASK/thoughts" in (root / "docs" / "architecture.md").read_text()


def test_thought_links_open_the_exact_turn_and_escape_text(home, repo):
    payload = "<script>alert(1)</script> & <b>bold</b>"
    db = _board(home, [_contract("tl-link-t01")])
    special = Task(id="tl think+%", goal="A quoted task id", spec_refs=(), depends_on=(), non_goals=(),
                   acceptance=("Done",), verification=("true",), risk="low", plan=PLAN)
    db.upsert_task(special)
    first = db.start_run("tl-link-t01", "build", 1, step="implement")
    second = db.start_run("tl-link-t01", "review", 0, step="review&ship")
    _write_transcript(db, home, "tl-link-t01", first, [
        _system(0, "SECRET-SYSTEM-PROMPT"),
        _human(1, "SECRET-TASK-MESSAGE"),
        _ai(1, "2026-12-02T09:00:03.000+00:00", "Run one replies first.",
            reasoning="Run one turn-one thought.",
            calls=[("read_file", {"path": "SECRET-TOOL-ARGS"})]),
        _tool("2026-12-02T09:00:04.000+00:00", "read_file", "SECRET-TOOL-RESULT"),
        _ai(2, "2026-12-02T09:00:05.000+00:00", "Run one replies second.",
            reasoning="Run one turn-two thought."),
    ])
    _write_transcript(db, home, "tl-link-t01", second, [
        _ai(1, "2026-12-02T09:30:00.000+00:00", "Run two replies first.",
            reasoning="Run two turn-one thought."),
        _ai(2, "2026-12-02T09:30:05.000+00:00", "Run two replies second.",
            reasoning="Run two turn-two thought: " + payload),
    ])
    db.finish_run(first, "committed")
    db.finish_run(second, "APPROVE")
    quoted = quote(special.id, safe="")
    quoted_run = db.start_run(special.id, "build", 1, step="build")
    _write_transcript(db, home, special.id, quoted_run, [
        _ai(1, "2026-12-02T09:40:00.000+00:00", "Quoted reply.", reasoning="The quoted task thought."),
    ])
    db.finish_run(quoted_run, "committed")
    db.close()

    app = App(home, repo)
    status, _, page = _get(app, f"/tasks/{quoted}")
    assert status == 200
    assert f'href="/tasks/{quoted}/thoughts"' in page

    status, _, body = _get(app, "/tasks/tl-link-t01/thoughts")
    assert status == 200
    found = [body.index(mark) for mark in ("Run one turn-one thought.", "Run one turn-two thought.",
                                           "Run two turn-one thought.", "Run two turn-two thought")]
    assert found == sorted(found)

    # every entry links to its own run and its own turn, with both runs replying twice
    links = set(re.findall(r'href="/tasks/tl-link-t01/runs/(\d+)#turn-(\d+)"', body))
    assert links == {(str(first), "1"), (str(first), "2"), (str(second), "1"), (str(second), "2")}

    # model text and labels are escaped, links are encoded, and stored material stays out
    escaped = html.escape(payload, quote=True)
    assert escaped in body
    assert "<script>alert(1)" not in body and "<b>bold</b>" not in body
    assert html.escape("review&ship", quote=True) in body and "review&ship" not in body
    assert "read_file" in body
    for secret in ("SECRET-SYSTEM-PROMPT", "SECRET-TASK-MESSAGE", "SECRET-TOOL-ARGS",
                   "SECRET-TOOL-RESULT"):
        assert secret not in body, secret
    assert "/transcripts/" not in body and ".jsonl" not in body

    # the link opens the matching run at the matching turn, not the other run with the same labels
    status, _, trace = _get(app, f"/tasks/tl-link-t01/runs/{second}")
    assert status == 200
    assert "Run one turn" not in trace
    assert re.findall(r'id="turn-(\d+)"', trace) == ["1", "2"]
    for turn, thought in (("1", "Run two turn-one thought."), ("2", "Run two turn-two thought")):
        opened = re.search(rf'<div class="step[^"]*"[^>]*\bid="turn-{turn}"', trace)
        assert opened, turn
        end = trace.find('<div class="step"', opened.start() + 1)
        step = trace[opened.start():end if end != -1 else len(trace)]
        assert thought in step, turn

    # a task id that needs encoding gets it, in the page link and in each entry link
    status, _, quoted_page = _get(app, f"/tasks/{quoted}/thoughts")
    assert status == 200
    assert "The quoted task thought." in quoted_page
    assert f'href="/tasks/{quoted}/runs/{quoted_run}#turn-1"' in quoted_page


def test_thought_timeline_refreshes_across_runs_and_stops(home, repo):
    db = _board(home, [_contract("tl-live-t01")])
    db.update("tl-live-t01", status="building")
    db.claim("tl-live-t01", os.getpid())
    first = db.start_run("tl-live-t01", "build", 1, step="implement")
    opening_one, rest_one = "x" * 600, "a" * 300
    path = _write_transcript(db, home, "tl-live-t01", first, [
        _system(0, "prompt"),
        _ai(1, "2026-12-02T09:00:03.000+00:00", "Building.",
            reasoning="The live builder turn-one thought."),
    ])
    db.close()
    app = App(home, repo)

    # a live task refreshes at the board's cadence, and its committed replies show at once
    status, _, body = _get(app, "/tasks/tl-live-t01/thoughts")
    assert status == 200
    assert '<main class="wrap" data-refresh="2">' in body
    assert "The live builder turn-one thought." in body

    # an active writer's last record waits for its newline, on every refresh
    with path.open("a") as transcript:
        transcript.write(json.dumps(_ai(2, "2026-12-02T09:00:05.000+00:00", "Still writing.",
                                        reasoning=opening_one + "\n" + rest_one)))
    status, _, body = _get(app, "/tasks/tl-live-t01/thoughts")
    assert '<main class="wrap" data-refresh="2">' in body
    assert opening_one not in body and rest_one not in body
    with path.open("a") as transcript:
        transcript.write("\n")

    # once the line lands, the long thought folds after its opening, under an id that names its
    # run and turn so the existing refresh code can restore the reader's expanded fold
    status, _, body = _get(app, "/tasks/tl-live-t01/thoughts")
    assert status == 200
    assert '<main class="wrap" data-refresh="2">' in body
    assert opening_one + "…" in body
    fold = re.search(rf'<details class="fold" id="t-{first}-2-thought">(.*?)</details>', body, re.S)
    assert fold and rest_one in fold.group(1)

    # the same page keeps following through an agent handoff, in run order, at the same cadence
    db = open_db(home)
    db.finish_run(first, "committed")
    db.update("tl-live-t01", status="reviewing")
    db.close()

    # between agents no run is open yet, but the live task must not stop polling
    status, _, body = _get(app, "/tasks/tl-live-t01/thoughts")
    assert status == 200
    assert '<main class="wrap" data-refresh="2">' in body

    db = open_db(home)
    second = db.start_run("tl-live-t01", "review", 1, step="review")
    opening_two, rest_two = "w" * 600, "b" * 300
    _write_transcript(db, home, "tl-live-t01", second, [
        _ai(1, "2026-12-02T09:10:00.000+00:00", "Reviewing.",
            reasoning="The reviewer turn-one thought."),
        _ai(2, "2026-12-02T09:10:05.000+00:00", "Still reviewing.",
            reasoning=opening_two + rest_two),       # no newline: still fold after a bounded opening
    ])
    db.close()
    status, _, body = _get(app, "/tasks/tl-live-t01/thoughts")
    assert status == 200
    assert '<main class="wrap" data-refresh="2">' in body
    found = [body.index(mark) for mark in ("The live builder turn-one thought.", opening_one,
                                           "The reviewer turn-one thought.", opening_two)]
    assert found == sorted(found)
    # two runs share reply number two: their folds keep separate ids and separate texts
    assert re.findall(r'<details class="fold" id="([^"]+)"', body) == [
        f"t-{first}-2-thought", f"t-{second}-2-thought"]
    for run, rest in ((first, rest_one), (second, rest_two)):
        fold = re.search(rf'<details class="fold" id="t-{run}-2-thought">(.*?)</details>', body, re.S)
        assert fold and rest in fold.group(1)

    # once the task has finished, the final entries stay and opening the page starts no timer
    db = open_db(home)
    db.finish_run(second, "APPROVE")
    db.update("tl-live-t01", status="merged")
    db.close()
    status, _, body = _get(app, "/tasks/tl-live-t01/thoughts")
    assert status == 200
    assert '<main class="wrap">' in body
    assert "data-refresh" not in body
    for mark in ("The live builder turn-one thought.", "The reviewer turn-one thought.",
                 rest_one, rest_two):
        assert mark in body

    # the refresh loop reschedules from the page it just fetched, so an open page stops polling
    _, _, script = _get(app, "/static/app.js")
    assert "replacement.dataset.refresh" in script


def test_a_run_of_another_task_or_without_a_transcript(home, repo):
    db = _board(home, [_contract("owner-t01"), _contract("owner-t02")])
    without_path = db.start_run("owner-t01", "build", 1)
    missing_file = db.start_run("owner-t01", "build", 2)
    foreign = db.start_run("owner-t02", "build", 1)
    db.conn.execute("UPDATE runs SET transcript=? WHERE id=?",
                    (str(home / "transcripts" / "owner-t01" / "missing.jsonl"), missing_file))
    db.conn.commit()
    for run in (without_path, missing_file, foreign):
        db.finish_run(run, "committed")
    db.close()
    app = App(home, repo)

    for requested in (str(foreign), "999999", "not-a-number"):
        status, _, body = _get(app, f"/tasks/owner-t01/runs/{requested}")
        assert status == 404
        message = html.escape(f"Run {requested} isn't one of owner-t01's runs", quote=True)
        assert message in body
        assert '<a href="/tasks/owner-t01">Back to owner-t01</a>' in body

    for run in (without_path, missing_file):
        status, _, body = _get(app, f"/tasks/owner-t01/runs/{run}")
        assert status == 200
        assert "No transcript was recorded for this run." in body
        assert '<a href="/tasks/owner-t01">Back to owner-t01</a>' in body
        assert '<dl class="facts">' not in body
        assert "<dt>steps</dt>" not in body

    status, _, body = _get(app, "/tasks/missing-t01/runs/1")
    assert status == 404
    assert "missing-t01 isn&#x27;t on this board" in body
    assert '<a href="/">Back to the board</a>' in body


def test_task_page_links_runs_to_their_transcripts(home, repo):
    db = _board(home, [_contract("links-t01")])
    recorded = db.start_run("links-t01", "build", 1)
    gates = db.start_run("links-t01", "verify", 1, step="gates")
    without_path = db.start_run("links-t01", "review", 1)
    _write_transcript(db, home, "links-t01", recorded, [_system(0, "prompt"), _ai(1, 1, "done")])
    db.conn.execute("UPDATE runs SET transcript=? WHERE id=?",
                    (str(home / "transcripts" / "links-t01" / "gates.jsonl"), gates))
    db.conn.commit()
    db.finish_run(recorded, "committed")
    db.finish_run(gates, "pass")
    db.finish_run(without_path, "APPROVE")
    db.close()

    status, _, body = _get(App(home, repo), "/tasks/links-t01")
    assert status == 200
    href = f"/tasks/links-t01/runs/{recorded}"
    assert re.findall(r'<a class="run-link" href="([^"]+)">Read the transcript</a>', body) == [href]
    items = re.findall(r'<li class="run">(.*?)</li>', body, re.S)
    recorded_item = next(item for item in items if f'id="run-{recorded}-report"' in item)
    gates_item = next(item for item in items if f'id="run-{gates}-report"' in item)
    without_item = next(item for item in items if f'id="run-{without_path}-report"' in item)
    assert f'<a class="run-link" href="{href}">Read the transcript</a>' in recorded_item
    assert recorded_item.index(f'id="run-{recorded}-report"') < recorded_item.index("Read the transcript")
    assert "Read the transcript" not in gates_item
    assert "Read the transcript" not in without_item


def test_task_page_next_step_follows_the_status(home, repo):
    contracts = [_contract(f"state-t{index:02d}") for index in range(1, 13)]
    contracts[7] = _contract("state-t08", depends=["state-t07"])
    db = _board(home, contracts)
    notes = {
        "state-t01": "gates failed: unit_tests\n\nFAIL first\n  second <tag>",
        "state-t02": "conflict with main\nresolve both files",
        "state-t03": "CI failed\nunit_tests: 2 failed",
        "state-t04": "changes requested\nadd the missing test",
    }
    for task_id, note in notes.items():
        status = {"state-t01": "failed", "state-t02": "conflict",
                  "state-t03": "ci_failed", "state-t04": "changes_requested"}[task_id]
        db.update(task_id, status=status, note=note)
    db.update("state-t05", status="building")
    db.claim("state-t05", _dead_pid())
    db.update("state-t06", status="building")
    db.claim("state-t06", os.getpid())
    db.update("state-t06", progress="build#2 step 14/120", activity="run(command=uv run pytest -q)")
    db.update("state-t09", status="merged", pr_url="https://github.test/pr/66")
    db.update("state-t10", status="abandoned")
    db.update("state-t11", status="pr_open", pr_url="https://github.test/pr/77")
    db.update("state-t12", status="reviewing", progress="collecting review context")
    db.claim("state-t12", os.getpid())
    db.close()

    app = App(home, repo)
    headings = {
        "state-t01": "Read why it failed, then run it again.",
        "state-t02": "Run it again to resolve the conflict with its base.",
        "state-t03": "Run it again to fix the failing checks on its pull request.",
        "state-t04": "Run it again to address the review.",
        "state-t05": "Its process is gone. Check GitHub to mark it failed.",
        "state-t06": "Running: build 2, step 14 of 120.",
        "state-t07": "Ready.",
        "state-t08": "Waits for state-t07 (queued).",
        "state-t09": "Merged.",
        "state-t10": "On hold.",
        "state-t11": "Review and merge pull request #77.",
        "state-t12": "Running: collecting review context",
    }
    panels = {}
    for task_id, heading in headings.items():
        status_code, _, body = _get(app, f"/tasks/{task_id}")
        assert status_code == 200
        assert '<main class="wrap" data-refresh="2">' in body
        panel = re.search(r'<section class="next-step" aria-labelledby="h-next">(.*?)</section>', body, re.S).group(1)
        panels[task_id] = panel
        assert f'<h2 id="h-next">{heading}</h2>' in panel
    for task_id in ("state-t01", "state-t07", "state-t08"):
        assert 'action="/actions/abandon"' in panels[task_id] and "Put on hold" in panels[task_id]
    assert 'action="/actions/requeue"' in panels["state-t10"] and "Take off hold" in panels["state-t10"]
    for task_id in ("state-t06", "state-t12"):
        assert f'href="/confirm?action=stop&amp;target={task_id}"' in panels[task_id]
    for task_id in ("state-t02", "state-t03", "state-t04"):
        link = f'<a class="btn btn-primary" href="/run?task={task_id}">Run again</a>'
        assert f'<div class="acts">{link}</div>' in panels[task_id]
        assert "<form" not in panels[task_id]
    for task_id in ("state-t05", "state-t09", "state-t11"):
        assert '<div class="acts">' not in panels[task_id] and "<form" not in panels[task_id]
    for task_id, note in notes.items():
        assert f"<pre>{html.escape(note, quote=True)}</pre>" in panels[task_id]
    assert "FAIL first\n  second &lt;tag&gt;" in panels["state-t01"]
    assert "DEAD: process" in panels["state-t05"] and "<pre>" not in panels["state-t05"]
    assert "run(command=uv run pytest -q)" in panels["state-t06"]
    assert re.search(r"quiet \d+s", panels["state-t06"])
    assert "The next run of its plan starts it." in panels["state-t07"]
    assert '<a href="https://github.test/pr/66">Open pull request</a>' in panels["state-t09"]
    assert "Plan runs skip it until you take it off hold." in panels["state-t10"]
    assert "Every gate passed. Merging is your approval." in panels["state-t11"]


def test_task_page_tails_the_task_log(home, repo):
    db = _board(home, [_contract("log-t01"), _contract("log-t02")])
    db.close()
    (home / "logs").mkdir()
    lines = [f"12:34:{index % 60:02d} [build#1] message {index:03d}" for index in range(250)]
    lines[-1] += " <unsafe>"
    (home / "logs/log-t01.log").write_text("\n".join(lines) + "\n")

    app = App(home, repo)
    _, _, body = _get(app, "/tasks/log-t01")
    log = re.search(r'<pre class="log" data-follow>(.*?)</pre>', body, re.S).group(1)
    assert log.count('<span class="t">') == 200
    assert log.count('<span class="tag">[build#1]</span>') == 200
    assert "message 049" not in log
    assert "message 050" in log and "message 249" in log
    assert log.index("message 050") < log.index("message 249")
    assert '<span class="t">12:34:50</span> <span class="tag">[build#1]</span> message 050' in log
    assert "message 249 &lt;unsafe&gt;" in log and "<unsafe>" not in log

    _, _, missing = _get(app, "/tasks/log-t02")
    assert '<pre class="log" data-follow>No log yet.</pre>' in missing


def test_unknown_task_is_a_404_that_links_back_to_the_board(home, repo):
    _board(home).close()
    status, _, body = _get(App(home, repo), "/tasks/nope-t01")
    assert status == 404
    assert "nope-t01 isn&#x27;t on this board" in body
    assert re.search(r'<a[^>]*href="/">Back to the board</a>', body)


def test_board_links_every_task_to_its_page(home, repo):
    db = _board(home, [_contract("link-t01"), _contract("link-t02"), _contract("link-t03")])
    special = Task(id="link t04+%", goal="A quoted task id", spec_refs=(), depends_on=(), non_goals=(),
                   acceptance=("Done",), verification=("true",), risk="low", plan=PLAN)
    db.upsert_task(special)
    db.update("link-t01", status="failed")
    db.update("link-t02", status="building")
    db.claim("link-t02", os.getpid())
    db.update("link-t03", status="merged")
    db.close()

    app = App(home, repo)
    _, _, body = _get(app)
    needs = re.search(r'<section class="block" aria-label="Needs you">(.*?)</section>', body, re.S).group(1)
    running = re.search(r'<section class="block" aria-labelledby="h-run">(.*?)</section>', body, re.S).group(1)
    plans = re.search(r'<section class="block" aria-labelledby="h-plans">(.*?)</section>', body, re.S).group(1)
    assert re.findall(r'<h3><a href="([^"]+)">([^<]+)</a>', needs) == [("/tasks/link-t01", "link-t01")]
    assert re.findall(r'<h3><a href="([^"]+)">([^<]+)</a>', running) == [("/tasks/link-t02", "link-t02")]
    links = {text: href for href, text in re.findall(r'<li class="task">.*?<a href="([^"]+)">([^<]+)</a>', plans, re.S)}
    quoted = quote(special.id, safe="")
    assert links == {
        "link-t01": "/tasks/link-t01", "link-t02": "/tasks/link-t02", "link-t03": "/tasks/link-t03",
        special.id: f"/tasks/{quoted}",
    }
    assert quoted == "link%20t04%2B%25"
    assert '<span class="id">' not in body
    status, _, page = _get(app, f"/tasks/{quoted}")
    assert status == 200 and '<h1 class="task-goal">A quoted task id</h1>' in page


def test_web_serves_the_board_and_its_assets_over_http(home, repo):
    _board(home, [_contract("http-t01")]).close()
    app = App(home, repo)
    httpd = make_server(app, 0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        assert httpd.server_address[0] == "127.0.0.1" and app.port == httpd.server_address[1]
        for path, content_type in (
                ("/", "text/html"), ("/static/app.css", "text/css"),
                ("/static/style.css", "text/css"),
                ("/static/app.js", "text/javascript"), ("/static/favicon.svg", "image/svg+xml"),
                ("/static/fonts/dm-mono-400.woff2", "font/woff2")):
            with urllib.request.urlopen(base + path, timeout=5) as response:
                assert response.status == 200
                assert response.headers.get_content_type() == content_type
                assert response.read()
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
    assert not thread.is_alive()


def test_http_oversized_posts_are_capped_before_the_application_reads_them(home, repo):
    app = App(home, repo)
    body_sizes = []
    handle = app.handle

    def record_body_size(method, path, headers, body):
        body_sizes.append(len(body))
        return handle(method, path, headers, body)

    app.handle = record_body_size
    httpd = make_server(app, 0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    client = socket.create_connection(httpd.server_address, timeout=5)
    try:
        client.settimeout(5)
        port = httpd.server_address[1]
        client.sendall((
            "POST /actions/sync HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{port}\r\n"
            "Content-Type: application/x-www-form-urlencoded\r\n"
            "Content-Length: 1048576\r\n"
            "Connection: keep-alive\r\n\r\n"
        ).encode() + b"x" * (web_server.MAX_FORM_BODY + 1))
        response = b""
        while chunk := client.recv(65536):
            response += chunk
        assert response.startswith(b"HTTP/1.0 413 ")
        assert body_sizes == [web_server.MAX_FORM_BODY + 1]
    finally:
        client.close()
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
    assert not thread.is_alive()


def test_web_command_falls_back_to_a_free_port_and_refuses_a_busy_explicit_one(
        home, repo, monkeypatch, capsys):
    held = socket.socket()
    try:
        held.bind(("127.0.0.1", 8765))
    except OSError as error:
        held.close()
        pytest.skip(f"the test needs to hold the default port: {error}")
    held.listen()
    opened = []
    monkeypatch.chdir(repo)
    monkeypatch.setattr(socketserver.BaseServer, "serve_forever", lambda self: None)
    monkeypatch.setattr(webbrowser, "open", lambda url: opened.append(url))
    try:
        assert main(["web"]) == 0
        output = capsys.readouterr()
        match = re.search(r"factory web: http://127\.0\.0\.1:(\d+)/ \(Ctrl-C to stop\)", output.out)
        assert match and int(match.group(1)) != 8765
        assert opened == [f"http://127.0.0.1:{match.group(1)}/"]
        assert output.err == ""

        assert main(["web", "--no-open"]) == 0
        assert len(opened) == 1
        capsys.readouterr()

        assert main(["web", "--port", "8765", "--no-open"]) == 1
        output = capsys.readouterr()
        assert output.out == ""
        assert "port 8765 is in use; pick another with --port" in output.err
        assert len(opened) == 1
    finally:
        held.close()


def test_each_action_runs_its_factory_command_as_a_job(home, repo):
    db = _board(home, [
        _contract("act-t01"), _contract("act-t02"), _contract("act-t03"), _contract("act-t04"),
    ])
    db.update("act-t01", status="failed")
    db.update("act-t02", status="abandoned")
    db.update("act-t04", status="building")
    db.claim("act-t04", os.getpid())
    db.close()
    (home / "worktrees" / "act-t03").mkdir(parents=True)
    recording = Recording()
    app = App(home, repo, launch=recording)

    posts = [
        ("sync", "", ["sync"], "factory sync", "quick", ""),
        ("status", "", ["status", "--refresh"], "factory status --refresh", "quick", ""),
        ("abandon", "act-t01", ["abandon", "act-t01", "--note", "put on hold from factory web"],
         'factory abandon act-t01 --note "put on hold from factory web"', "quick", "act-t01"),
        ("requeue", "act-t02", ["requeue", "act-t02"], "factory requeue act-t02", "quick", "act-t02"),
        ("clean", "act-t03", ["clean", "act-t03"], "factory clean act-t03", "quick", "act-t03"),
        ("stop", "act-t04", ["stop", "act-t04"], "factory stop act-t04", "stop", "act-t04"),
        ("stop", "demo", ["stop", "demo"], "factory stop demo", "stop", "demo"),
    ]
    for index, (action, target, args, command, kind, job_target) in enumerate(posts, 1):
        status, headers, _ = _post(app, action, {"target": target, "next": "/"})
        assert status == 303
        # stopping a task returns to that task's page, stopping a plan returns to the Board
        if kind == "stop" and target == "act-t04":
            expected_location = f"/tasks/act-t04?job={index:06d}"
        else:
            expected_location = f"/?job={index:06d}"
        assert headers["Location"] == expected_location
        directory = home / "web" / "jobs" / f"{index:06d}"
        record = json.loads((directory / "job.json").read_text())
        assert record["argv"] == [sys.executable, "-m", "factory.cli", *args]
        assert record["command"] == command
        assert record["kind"] == kind and record["target"] == job_target
        assert record["started_at"] and "pid" in record
        assert record["root"] == str(repo)
        assert recording.calls[index - 1] == (
            [sys.executable, "-m", "factory.web.jobs", str(directory)], repo)


def test_actions_are_refused_for_tasks_they_dont_apply_to(home, repo):
    db = _board(home, [_contract("bad-t01"), _contract("bad-t02"), _contract("bad-t03")])
    db.update("bad-t01", status="merged")
    db.update("bad-t02", status="building")
    db.claim("bad-t02", os.getpid())
    _add(db, [_contract("idle-t01")], "docs/plans/idle/idle.md")
    db.close()
    (home / "worktrees" / "bad-t02").mkdir(parents=True)
    pid_file = home / "plan-runs" / "idle.pid"
    pid_file.parent.mkdir()
    pid_file.write_text("-1")
    app = App(home, repo, launch=Recording())

    refused = [
        ("abandon", "bad-t01", "bad-t01 is merged; only a queued or failed task can be put on hold"),
        ("abandon", "bad-t02", "bad-t02 is building; only a queued or failed task can be put on hold"),
        ("requeue", "bad-t03", "bad-t03 is queued; only a task on hold can be taken off hold"),
        ("clean", "bad-t03", "bad-t03 has no worktree to remove"),
        ("clean", "bad-t02", "bad-t02 is running; stop it first"),
        ("stop", "bad-t03", "bad-t03 is queued; nothing to stop"),
        ("stop", "missing", "missing is neither a task on the board nor a plan"),
        ("stop", "idle", "nothing to stop: idle has no running plan run or task"),
    ]
    for action, target, reason in refused:
        status, _, body = _post(app, action, {"target": target})
        assert status == 409
        assert html.escape(reason, quote=True) in body
        assert 'class="nav"' in body and ">Board</a>" in body
    assert not (home / "web" / "jobs").exists()


def test_posts_without_this_servers_token_or_from_another_origin_are_refused(home, repo):
    db = _board(home, [_contract("secure-t01")])
    db.close()
    (home / "worktrees" / "secure-t01").mkdir(parents=True)
    app = App(home, repo, launch=Recording())

    assert _post(app, "sync", {"token": "wrong"})[0] == 403
    assert _post(app, "sync", {"token": None}, body=b"next=%2F")[0] == 403
    assert _post(app, "sync", headers={"Origin": "http://evil.example"})[0] == 403
    app.port = 8765
    for origin in ("http://127.0.0.1:8765", "http://localhost:8765"):
        assert _post(app, "sync", headers={"Origin": origin})[0] == 303
    assert _post(app, "sync", headers={"Sec-Fetch-Site": "cross-site"})[0] == 403
    assert _post(app, "sync", headers={"Sec-Fetch-Site": "same-origin"})[0] == 303
    assert _post(app, "sync", headers={"Content-Type": "text/plain"})[0] == 415
    assert _post(app, "sync", headers={"Content-Type": None})[0] == 415
    oversized = urlencode({"token": app.token, "padding": "x" * (17 * 1024)}).encode()
    assert _post(app, "sync", body=oversized)[0] == 413
    assert _post(app, "sync", headers={"Host": "evil.example:8765"})[0] == 403
    status, headers, _ = _get(app, method="POST")
    assert status == 405 and headers["Allow"] == "GET, HEAD"

    for path in ("/", "/tasks/secure-t01", "/confirm?action=clean&target=secure-t01"):
        _, _, body = _get(app, path)
        forms = [form for form in re.findall(r"<form\b.*?</form>", body, re.S) if 'method="post"' in form]
        assert forms
        for form in forms:
            assert f'<input type="hidden" name="token" value="{app.token}">' in form


def test_stop_and_remove_worktree_ask_for_confirmation(home, repo):
    db = _board(home, [_contract("confirm-t01"), _contract("confirm-t02"), _contract("confirm-t03")])
    db.update("confirm-t01", status="building")
    db.claim("confirm-t01", os.getpid())
    db.update("confirm-t02", status="failed")
    db.close()
    (home / "worktrees" / "confirm-t02").mkdir(parents=True)
    app = App(home, repo, launch=Recording())

    _, _, board = _get(app)
    assert '<a class="btn btn-quiet" title="factory stop confirm-t01" href="/confirm?action=stop&amp;target=confirm-t01">Stop</a>' in board
    _, _, task = _get(app, "/tasks/confirm-t02")
    assert '<a class="btn btn-quiet" title="factory clean confirm-t02" href="/confirm?action=clean&amp;target=confirm-t02">Remove worktree</a>' in task
    for body in (board, task):
        forms = re.findall(r"<form\b.*?</form>", body, re.S)
        assert not any('action="/actions/stop"' in form or 'action="/actions/clean"' in form for form in forms)

    # the confirmation page wears the new frame: a crumb, one heading, its explanation, and the
    # action beside a quiet way back (docs/design/webui/confirm.html)
    crumb, heading, button = (
        ('<p class="crumb"><a href="/tasks/confirm-t01">confirm-t01</a></p>', "Stop confirm-t01?",
         '<button class="btn btn-stop" title="factory stop confirm-t01">Stop</button>'))
    status, _, body = _get(app, "/confirm?action=stop&target=confirm-t01")
    assert status == 200 and "factory stop confirm-t01" in body
    assert crumb in body and f"<h1>{heading}</h1>" in body
    assert '<p class="sub">' in body and '<div class="acts">' in body
    assert '<a class="btn btn-quiet" href="/tasks/confirm-t01">Keep it running</a>' in body
    form = re.search(r"<form\b.*?</form>", body, re.S).group(0)
    assert 'action="/actions/stop"' in form
    assert f'name="token" value="{app.token}"' in form
    assert 'name="target" value="confirm-t01"' in form
    assert button in form

    status, _, body = _get(app, "/confirm?action=clean&target=confirm-t02")
    assert status == 200 and "factory clean confirm-t02" in body
    assert '<p class="crumb"><a href="/tasks/confirm-t02">confirm-t02</a></p>' in body
    assert "<h1>Remove confirm-t02&#x27;s worktree?</h1>" in body
    form = re.search(r"<form\b.*?</form>", body, re.S).group(0)
    assert 'action="/actions/clean"' in form
    assert f'name="token" value="{app.token}"' in form
    assert 'name="target" value="confirm-t02"' in form
    assert '<button class="btn btn-stop" title="factory clean confirm-t02">Remove worktree</button>' in form
    assert 'href="/tasks/confirm-t02"' in body

    status, _, body = _get(app, "/confirm?action=stop&target=confirm-t03")
    assert status == 200 and "confirm-t03 is queued; nothing to stop" in body
    assert "<form" not in body
    status, _, body = _get(app, "/confirm?action=clean&target=missing")
    assert status == 200 and "missing isn&#x27;t on this board" in body
    assert re.search(r'<a[^>]*href="/">Back to the board</a>', body)
    assert 'href="/tasks/missing"' not in body and "<form" not in body
    assert _get(app, "/confirm?action=nonsense&target=confirm-t03")[0] == 404


def test_quick_actions_return_to_their_page_with_a_notice(home, repo):
    db = _board(home, [_contract("quick-t01"), _contract("quick-t02")])
    db.update("quick-t01", status="failed")
    db.update("quick-t02", status="building")
    db.claim("quick-t02", os.getpid())
    db.close()
    recording = Recording(exit_code=0, output="first line\nsynced 2 tasks\n")
    app = App(home, repo, launch=recording)

    status, headers, _ = _post(app, "sync")
    assert status == 303 and headers["Location"] == "/?job=000001"
    _, _, board = _get(app, headers["Location"])
    assert '<div class="notice" role="status">' in board
    assert "Done: factory sync" in board
    assert "first line" not in board and "synced 2 tasks" not in board
    assert '<a href="/activity#job-000001">Show the command</a>' in board

    status, headers, _ = _post(app, "abandon", {"target": "quick-t01", "next": "/tasks/quick-t01"})
    assert status == 303 and headers["Location"] == "/tasks/quick-t01?job=000002"
    _, _, task = _get(app, headers["Location"])
    assert "Done: factory abandon quick-t01" in task
    assert '<a href="/activity#job-000002">View job</a>' in task

    recording.exit_code = 1
    recording.output = "sync failed\n"
    for next_ in ("https://evil.example/", "//evil.example/", "///evil.example/", "tasks/quick-t01",
                  "/\\evil.example/", "/tasks/quick-t01#fragment"):
        status, headers, _ = _post(app, "sync", {"next": next_})
        assert status == 303
        assert re.fullmatch(r"/\?job=\d{6}", headers["Location"])
    _, _, failed = _get(app, headers["Location"])
    assert '<div class="notice" role="status"><i class="mark s-failed"></i>' in failed
    assert "Failed: factory sync" in failed and "sync failed" not in failed
    assert "Show the command" in failed
    status, headers, _ = _post(app, "sync", {"next": "/?view=all"})
    assert status == 303 and re.fullmatch(r"/\?view=all&job=\d{6}", headers["Location"])

    recording.exit_code = None
    recording.pid = os.getpid()
    status, headers, _ = _post(app, "stop", {"target": "quick-t02", "next": "/tasks/quick-t02"})
    # stopping a task returns to that task's page, with the notice the stop job leaves on it
    assert status == 303 and re.fullmatch(r"/tasks/quick-t02\?job=\d{6}", headers["Location"])
    _, _, task = _get(app, headers["Location"])
    assert "Still running: factory stop quick-t02" in task
    assert '<div class="notice notice-ok" role="status">' in task
    _, _, missing = _get(app, "/?job=999999")
    assert '<div class="notice' not in missing


def _wait_for_result(home, job_id, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = jobs.get(home, job_id)
        if job is not None and job.result is not None:
            return job
        time.sleep(0.05)
    raise AssertionError(f"job {job_id} did not finish")


def test_a_job_records_its_output_and_exit_code_and_outlives_the_server(home, repo):
    _board(home).close()
    app = App(home, repo)
    status, headers, _ = _post(app, "sync")
    assert status == 303 and headers["Location"] == "/?job=000001"
    first = _wait_for_result(home, "000001")
    assert first.result["exit"] == 0 and first.result["ended_at"]
    assert isinstance(json.loads((first.directory / "job.json").read_text())["pid"], int)
    output = (first.directory / "output.log").read_text()
    assert "synced 2 tasks" in output and "ready to run:" in output

    sleeper = jobs.start(home, repo,
                         [sys.executable, "-c", "import time; time.sleep(1.5); print('slept through')"],
                         "sleep 1.5", "quick", "")
    running = jobs.get(home, sleeper)
    assert os.getpgid(running.pid) == running.pid
    finished = _wait_for_result(home, sleeper)
    assert finished.result["exit"] == 0
    assert "slept through" in (finished.directory / "output.log").read_text()
    for job in (first, finished):
        try:
            os.waitpid(job.pid, 0)
        except (ChildProcessError, ProcessLookupError):
            pass

    fresh = App(home, repo)
    status, _, body = _get(fresh, "/activity")
    assert status == 200
    assert "factory sync" in body and "sleep 1.5" in body
    assert body.index("sleep 1.5") < body.index("factory sync")


def test_activity_lists_jobs_newest_first_with_their_output(home, repo):
    """Commands you ran keeps its job anchors and lists commands newest first, each with its
    outcome and its output, in the new frame (docs/design/webui/activity.html): a block of
    attempts whose commands are folded — a done one stays folded — with the merged log gone."""
    _board(home).close()
    _job_dir(home, 1, "factory sync", minutes=120, exit_code=0)
    _job_dir(home, 2, "factory requeue wiki-t01", target="wiki-t01", minutes=18,
             exit_code=1, output="".join(f"line {index:03d}\n" for index in range(250)))
    _job_dir(home, 3, "factory status --refresh", minutes=6, pid=os.getpid())
    _job_dir(home, 4, "factory clean wiki-t01", target="wiki-t01", minutes=4, pid=_dead_pid())
    _job_dir(home, 5, "factory run demo --max-cost 5.00", kind="run", target="demo",
             minutes=2, pid=os.getpid(), output="run started\n")
    logs = home / "logs"
    logs.mkdir()
    (logs / "alpha.log").write_text("12:00:00 [build] alpha zero\n12:00:02 [build] alpha two\n")
    (logs / "beta.log").write_text("12:00:01 [review] beta one\n12:00:03 [verify] beta three\n")

    status, _, body = _get(App(home, repo), "/activity")
    assert status == 200
    assert "<title>Commands you ran · demo</title>" in body
    assert '<link rel="stylesheet" href="/static/style.css">' in body
    assert '<main class="wrap" data-refresh="2">' in body
    assert "<h1>Commands you ran.</h1>" in body
    assert re.search(r'<p class="sub">Every button here runs a command\. '
                     r"These are the last \d+, newest first\.</p>", body)
    assert '<section class="block" aria-label="Commands">' in body
    assert '<div class="attempt">' in body
    assert "Latest from every task" not in body
    for line in ("alpha zero", "alpha two", "beta one", "beta three"):
        assert line not in body

    runs = re.findall(r'<details class="run job" id="job-(\d+)"([^>]*)>(.*?)</details>',
                      body, re.S)
    # newest first, and every command stays open except a done one
    assert [job_id for job_id, _, _ in runs] == ["000005", "000004", "000003", "000002", "000001"]
    assert [attrs.strip() for _, attrs, _ in runs] == ["open", "open", "open", "open", ""]
    blocks = {job_id: block for job_id, _, block in runs}
    assert body.count('<i class="dot live"></i>') == 2
    assert body.count('<i class="dot bad"></i>') == 2
    assert body.count('<i class="dot ok"></i>') == 1

    running = blocks["000005"]
    assert '<summary><i class="dot live"></i><code>factory run demo --max-cost 5.00</code>' in running
    assert "Running" in running and "ago" in running
    assert "run started" in running
    assert "Stop this run" in running and 'title="factory stop demo"' in running
    assert 'href="/confirm?action=stop&amp;target=demo"' in running

    lost = blocks["000004"]
    assert "<code>factory clean wiki-t01</code>" in lost and "ago" in lost

    assert "<code>factory status --refresh</code>" in blocks["000003"]
    assert "Running" in blocks["000003"]

    failed = blocks["000002"]
    assert "<code>factory requeue wiki-t01</code>" in failed
    assert "Failed, exit code 1" in failed
    assert failed.count("line ") == 200
    assert "line 049" not in failed and "line 050" in failed and "line 249" in failed

    done = blocks["000001"]
    assert "<code>factory sync</code>" in done
    assert "Done in 9s" in done


def test_old_jobs_are_pruned(home, repo):
    for number in range(1, 201):
        _job_dir(home, number, f"factory sync {number}", exit_code=0)
    recording = Recording()
    job_id = jobs.start(home, repo, [sys.executable, "-m", "factory.cli", "sync"],
                        "factory sync", "quick", "", recording)
    assert job_id == "000201"
    remaining = sorted(path.name for path in (home / "web" / "jobs").iterdir())
    assert len(remaining) == 200
    assert remaining[0] == "000002" and remaining[-1] == "000201"
    assert not (home / "web" / "jobs" / "000001").exists()


def test_run_form_lists_what_will_run_and_previews_the_command(home, repo, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "x")
    db = _board(home, [
        _contract("form-t01"), _contract("form-t02"), _contract("form-t03"), _contract("form-t04"),
        _contract("form-t05", depends=["form-t04"]), _contract("form-t06", depends=["form-t05"]),
        _contract("form-t07"), _contract("form-t08"), _contract("form-t09"), _contract("form-t10"),
    ], "docs/plans/form/form.md")
    for task_id, state in (("form-t01", "ci_failed"), ("form-t02", "failed"),
                           ("form-t03", "conflict"), ("form-t04", "changes_requested"),
                           ("form-t07", "building"), ("form-t08", "merged"),
                           ("form-t09", "pr_open"), ("form-t10", "abandoned")):
        db.update(task_id, status=state)
    db.claim("form-t07", os.getpid())
    _add(db, [_contract("empty-t01"), _contract("empty-t02")], "docs/plans/empty/empty.md")
    db.update("empty-t01", status="merged")
    db.update("empty-t02", status="pr_open")
    db.close()
    (repo / "docs/plans/form").mkdir(parents=True)
    _write_plan(repo, "# Plan: Form\n\nThe form plan.\n", "docs/plans/form/form.md")
    app = App(home, repo)

    status, _, body = _get(app, "/run?plan=form")
    assert status == 200
    assert "<title>Run form · demo</title>" in body
    assert '<h1 class="lede">Run the form plan.</h1>' in body
    assert '<li><a href="/">Board</a></li>' in body
    assert '<li><a href="/plans/form">form</a></li>' in body
    assert '<h2 id="h-what">What will run <span class="count">4 now, 2 later</span></h2>' in body
    what = re.search(r'<section class="block" aria-labelledby="h-what">(.*?)</section>', body, re.S).group(1)
    rows = re.findall(r'<li class="row">(.*?)</li>', what, re.S)
    assert len(rows) == 7
    expected = {
        "form-t01": "Starts now, to fix the failing checks on its pull request.",
        "form-t02": "Starts now, with a fresh build.",
        "form-t03": "Starts now, to resolve the conflict with its base.",
        "form-t04": "Starts now, to address the review.",
        "form-t05": "Starts when form-t04 has a pull request.",
        "form-t06": "Starts when form-t05 has a pull request.",
        "form-t07": "Running already; this run leaves it alone.",
    }
    for task_id, sentence in expected.items():
        row = next(row for row in rows if f'>{task_id}</a>' in row)
        assert sentence in row
    for task_id in ("form-t08", "form-t09", "form-t10"):
        assert task_id not in what

    for field in (
            '<label for="max-cost">Cost cap per task, in USD</label>',
            '<input id="max-cost" name="max_cost" inputmode="decimal" value="5.00" required>',
            '<span class="hint">A task stops once it has spent this much.</span>',
            '<label for="parallel">Tasks at once</label>',
            '<input id="parallel" name="parallel" inputmode="numeric" value="3">',
            '<span class="hint">Independent tasks run side by side.</span>',
            '<label for="attempts">Builds per task</label>',
            '<input id="attempts" name="max_attempts" inputmode="numeric" value="3">',
            '<span class="hint">How often review or the gates may send it back.</span>',
            '<label for="flow">Agent flow</label>',
            '<select id="flow" name="flow"><option selected>default</option><option>fix</option>'
            '<option>strict</option></select>',
            '<span class="hint">From .factory/config.yaml.</span>'):
        assert field in body
    assert ('<div class="cmd" data-preview><code>factory run form --max-cost 5.00 --parallel 3 '
            '--max-attempts 3</code><button class="copy" type="button" hidden>Copy</button></div>') in body
    assert ("Agents call your model provider, which costs money: at most $5.00 for each of 6 tasks, "
            "$30.00 in all. The run keeps going if you close this page. Stop it from the board.") in body
    assert '<button class="btn btn-primary">Start run</button>' in body
    assert '<a class="btn btn-quiet" href="/">Cancel</a>' in body
    assert f'<input type="hidden" name="token" value="{app.token}">' in body
    assert '<input type="hidden" name="target" value="form">' in body
    assert '<main class="wrap">' in body and "data-refresh" not in body

    status, _, task = _get(app, "/run?task=form-t02")
    assert status == 200
    assert '<h1 class="lede">Run form-t02.</h1>' in task
    assert '<li><a href="/tasks/form-t02">form-t02</a></li>' in task
    assert '<h2 id="h-what">What will run</h2>' in task
    assert 'name="parallel"' not in task
    assert '<input type="checkbox" name="quiet" checked hidden>' in task
    assert ("factory run form-t02 --max-cost 5.00 --max-attempts 3 --quiet"
            in task)
    assert "at most $5.00 for each of 1 tasks, $5.00 in all." in task
    assert '<a class="btn btn-quiet" href="/tasks/form-t02">Cancel</a>' in task

    status, _, empty = _get(app, "/run?plan=empty")
    assert status == 200
    assert "Every task of empty is merged, on hold or has a pull request." in empty
    assert "<form" not in empty
    for path in ("/run?plan=nope", "/run?task=nope", "/run"):
        assert _get(app, path)[0] == 404


def test_a_run_needs_a_valid_cost_cap_and_limits(home, repo):
    db = _board(home, [_contract("limits-t01")], "docs/plans/limits/limits.md")
    db.update("limits-t01", status="failed")
    db.close()
    recording = Recording()
    app = App(home, repo, launch=recording)

    base = {"target": "limits-t01", "max_attempts": "3", "flow": "default"}
    status, _, body = _post(app, "run", base)
    assert status == 400 and "The cost cap is required." in body
    for cap in ("0", "-1", "abc", "1000.01"):
        status, _, body = _post(app, "run", {**base, "max_cost": cap})
        assert status == 400
        assert "Enter a number above 0 and at most 1000." in body
        assert f'value="{cap}"' in body
    for parallel in ("0", "9", "2.5", "x"):
        status, _, body = _post(app, "run", {
            "target": "limits", "max_cost": "5.00", "parallel": parallel,
            "max_attempts": "3", "flow": "default",
        })
        assert status == 400 and "Enter a whole number from 1 to 8." in body
        assert f'value="{parallel}"' in body
    for attempts in ("0", "6", "x"):
        status, _, body = _post(app, "run", {
            "target": "limits", "max_cost": "5.00", "parallel": "3",
            "max_attempts": attempts, "flow": "default",
        })
        assert status == 400 and "Enter a whole number from 1 to 5." in body
        assert f'value="{attempts}"' in body
    status, _, body = _post(app, "run", {**base, "max_cost": "5.00", "flow": "nonsense"})
    assert status == 400 and "Pick a flow from the list." in body
    status, _, body = _post(app, "run", {**base, "max_cost": "0", "max_attempts": "6"})
    assert status == 400
    assert body.count('<span class="error">') == 2
    assert '<input id="max-cost" name="max_cost" inputmode="decimal" value="0" required>' in body
    assert '<input id="attempts" name="max_attempts" inputmode="numeric" value="6">' in body
    assert recording.calls == [] and not (home / "web" / "jobs").exists()

    valid = [
        {"target": "limits-t01", "max_cost": "0.01"},
        {"target": "limits-t01", "max_cost": "1000"},
        {"target": "limits", "max_cost": "5.00", "parallel": "1"},
        {"target": "limits", "max_cost": "5.00", "parallel": "8"},
        {"target": "limits", "max_cost": "5.00", "max_attempts": "1"},
        {"target": "limits", "max_cost": "5.00", "max_attempts": "5"},
        {"target": "limits-t01", "max_cost": "5.00", "parallel": "99"},
    ]
    for fields in valid:
        status, _, _ = _post(app, "run", fields)
        assert status == 303
    assert len(recording.calls) == len(valid)


def test_starting_a_run_launches_factory_run_with_the_forms_flags(home, repo):
    db = _board(home, [_contract("go-t01")], "docs/plans/go/go.md")
    db.update("go-t01", status="failed")
    db.close()
    recording = Recording()
    app = App(home, repo, launch=recording)

    status, plan_headers, _ = _post(app, "run", {
        "target": "go", "max_cost": "5.00", "parallel": "2", "max_attempts": "3",
    })
    assert status == 303 and plan_headers["Location"] == "/activity?job=000001"
    status, _, _ = _post(app, "run", {
        "target": "go", "max_cost": "5.00", "parallel": "2", "max_attempts": "3", "flow": "strict",
    })
    assert status == 303
    status, task_headers, _ = _post(app, "run", {
        "target": "go-t01", "max_cost": "2.5", "max_attempts": "4", "flow": "strict",
    })
    assert status == 303 and task_headers["Location"] == "/activity?job=000003"

    expected = [
        ("go", "factory run go --max-cost 5.00 --parallel 2 --max-attempts 3", "Started the go plan."),
        ("go", "factory run go --max-cost 5.00 --parallel 2 --max-attempts 3 --flow strict",
         "Started the go plan."),
        ("go-t01", "factory run go-t01 --max-cost 2.5 --max-attempts 4 --flow strict --quiet",
         "Started go-t01."),
    ]
    for number, (target, command, notice) in enumerate(expected, 1):
        directory = home / "web" / "jobs" / f"{number:06d}"
        record = json.loads((directory / "job.json").read_text())
        assert record["command"] == command
        assert record["argv"] == [sys.executable, "-m", "factory.cli", *command.split()[1:]]
        assert record["kind"] == "run" and record["target"] == target
        assert record["notice"] == notice
        assert recording.calls[number - 1] == (
            [sys.executable, "-m", "factory.web.jobs", str(directory)], repo)

    _, _, activity = _get(app, plan_headers["Location"])
    assert '<div class="notice notice-ok" role="status">' in activity
    assert "Started the go plan." in activity
    assert '<a href="/activity#job-000001">View job</a>' in activity
    _, _, activity = _get(app, task_headers["Location"])
    assert "Started go-t01." in activity
    assert '<a href="/activity#job-000003">View job</a>' in activity

    for path, preview in (
            ("/run?plan=go", "factory run go --max-cost 2.5 --parallel 3 --max-attempts 3"),
            ("/run?task=go-t01", "factory run go-t01 --max-cost 2.5 --max-attempts 3 --quiet")):
        _, _, form = _get(app, path)
        assert 'value="2.5"' in form
        assert preview in form


def test_a_run_cannot_be_started_without_the_form(home, repo):
    db = _board(home, [
        _contract("gate-t01"), _contract("gate-t02"), _contract("gate-t03"), _contract("gate-t04"),
        _contract("gate-t05"), _contract("gate-t06", depends=["gate-t07"]), _contract("gate-t07"),
        _contract("gate-t08"),
    ], "docs/plans/gate/gate.md")
    for task_id, state in (("gate-t01", "failed"), ("gate-t02", "building"), ("gate-t03", "merged"),
                           ("gate-t04", "pr_open"), ("gate-t05", "abandoned"), ("gate-t08", "building")):
        db.update(task_id, status=state)
    db.claim("gate-t02", os.getpid())
    db.claim("gate-t08", _dead_pid())
    _add(db, [_contract("shut-t01")], "docs/plans/shut/shut.md")
    db.update("shut-t01", status="merged")
    db.close()
    recording = Recording()
    app = App(home, repo, launch=recording)

    assert _post(app, "run", {"target": "gate-t01"})[0] == 400
    refused = [
        ("gate-t02", "gate-t02 is building; it is already running"),
        ("gate-t08", "gate-t08 is building but its process is gone; check GitHub first, then run it again"),
        ("gate-t03", "gate-t03 is merged; nothing to run"),
        ("gate-t04", "gate-t04 has an open pull request; nothing to run"),
        ("gate-t05", "gate-t05 is on hold; take it off hold first, then run it"),
        ("gate-t06", "gate-t06 waits for gate-t07 (queued): each dependency needs a merged or an open PR"),
        ("shut", "Every task of shut is merged, on hold or has a pull request."),
        ("missing", "missing is neither a task on the board nor a plan"),
    ]
    for target, reason in refused:
        status, _, body = _post(app, "run", {"target": target, "max_cost": "5.00"})
        assert status == 409
        assert "Run refused." in body and html.escape(reason, quote=True) in body
    assert _post(app, "run", {"target": "gate-t01", "max_cost": "5.00", "token": "wrong"})[0] == 403
    assert recording.calls == [] and not (home / "web" / "jobs").exists()

    status, _, running = _get(app, "/run?task=gate-t02")
    assert status == 200
    assert "gate-t02 is building; it is already running" in running
    assert "<form" not in running


def test_missing_provider_keys_disable_start_run(home, repo, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    db = _board(home, [_contract("keys-t01")], "docs/plans/keys/keys.md")
    db.update("keys-t01", status="failed")
    db.close()
    app = App(home, repo)

    _, _, body = _get(app, "/run?plan=keys")
    assert "Set OPENROUTER_API_KEY first: the default flow's models need it." in body
    assert '<button class="btn btn-primary" disabled>Start run</button>' in body
    assert "factory run keys --max-cost 5.00 --parallel 3 --max-attempts 3" in body
    assert "at most $5.00 for each of 1 tasks, $5.00 in all." in body

    monkeypatch.setenv("OPENROUTER_API_KEY", "x")
    _, _, enabled = _get(app, "/run?plan=keys")
    assert "Set OPENROUTER_API_KEY first" not in enabled
    assert '<button class="btn btn-primary" disabled>Start run</button>' not in enabled
    assert '<button class="btn btn-primary">Start run</button>' in enabled

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    config_path = repo / ".factory/config.yaml"
    config_path.write_text(config_path.read_text() + '\nmodels: {plan: "anthropic:claude-opus-5-5"}\n')
    _, _, anthropic = _get(App(home, repo), "/run?plan=keys")
    assert "Set ANTHROPIC_API_KEY first: the default flow's models need it." in anthropic
    assert "Set OPENROUTER_API_KEY first" not in anthropic


def test_run_buttons_appear_where_a_run_would_do_something(home, repo):
    db = _board(home, [
        _contract("btn-t01"), _contract("btn-t02"), _contract("btn-t03"), _contract("btn-t04"),
        _contract("btn-t05"), _contract("btn-t06", depends=["btn-t01"]),
        _contract("btn-t07"), _contract("btn-t08"),
    ], "docs/plans/btn/btn.md")
    for task_id, state in (("btn-t01", "failed"), ("btn-t02", "conflict"), ("btn-t03", "ci_failed"),
                           ("btn-t04", "changes_requested"), ("btn-t07", "pr_open"),
                           ("btn-t08", "merged")):
        db.update(task_id, status=state)
    for number in (2, 3, 4, 7):
        db.update(f"btn-t{number:02d}", pr_url=f"https://github.test/pr/{number}")
    _add(db, [_contract("onlywait-t01", depends=["btn-t06"])], "docs/plans/onlywait/onlywait.md")
    _add(db, [_contract("onlyrun-t01"), _contract("onlyrun-t02", depends=["onlyrun-t01"])],
         "docs/plans/onlyrun/onlyrun.md")
    db.update("onlyrun-t01", status="building")
    db.claim("onlyrun-t01", os.getpid())
    _add(db, [_contract("doneplan-t01")], "docs/plans/doneplan/doneplan.md")
    db.update("doneplan-t01", status="merged")
    db.close()
    app = App(home, repo)

    _, _, board = _get(app)
    needs = re.search(r'<section class="block" aria-label="Needs you">(.*?)</section>', board, re.S).group(1)
    rows = re.findall(r'<li class="row">(.*?)</li>', needs, re.S)
    for number in (1, 2, 3, 4):
        task_id = f"btn-t{number:02d}"
        row = next(row for row in rows if f'>{task_id}</a>' in row)
        link = (f'<a class="btn" href="/run?task={task_id}" title="factory run {task_id}">'
                'Run again</a>')
        assert link in row
        following = "Put on hold" if number == 1 else "Open pull request"
        assert row.index("Run again") < row.index(following)
    pr_row = next(row for row in rows if ">btn-t07</a>" in row)
    assert "Run again" not in pr_row

    def summary(name):
        return re.search(rf'<details id="plan-{name}"[^>]*>(.*?)</summary>', board, re.S).group(1)

    assert '<a class="btn btn-quiet go" href="/run?plan=btn" title="factory run btn">Run</a>' in summary("btn")
    for name in ("onlywait", "onlyrun"):
        assert f'title="factory run {name}"' not in summary(name)
    assert 'id="plan-doneplan"' not in board

    _, _, conflict = _get(app, "/tasks/btn-t02")
    assert '<a class="btn btn-primary" href="/run?task=btn-t02">Run again</a>' in conflict
    _, _, pr_open = _get(app, "/tasks/btn-t07")
    assert "Run again" not in pr_open
    _, _, running = _get(app, "/tasks/onlyrun-t01")
    assert "Run again" not in running


# --------------------------------------------------------- plan pages (plan-pages-t02)

def _write_plan(repo, text, plan=PLAN):
    """Overwrite a plan doc in the checkout; the page reads the checkout, not the board."""
    (repo / plan).write_text(text)
    return repo / plan


def _task_row(body, task_id):
    match = re.search(rf'<li class="row" id="task-{task_id}">(.*?)</li>', body, re.S)
    assert match, f"the plan page has no row for {task_id}"
    return match.group(1)


def test_plan_page_renders_the_plan_from_the_checkout_with_its_contents(home, repo):
    db = _board(home, [_contract("demo-t01"), _contract("demo-t02", depends=["demo-t01"])])
    db.update("demo-t01", cost_usd=0.5)
    db.close()
    _write_plan(repo, f"""# Plan: Demo workstream

Intro prose.

## Execution Plan

Plan body.

### Locked Decisions

Decision detail.

## Problem

The problem.

```yaml
{_contract("demo-t01")}{_contract("demo-t02", depends=["demo-t01"])}```

After the contracts.
""")
    app = App(home, repo)
    status, _, body = _get(app, "/plans/demo")
    assert status == 200
    assert "<title>demo · demo</title>" in body
    crumbs = re.search(r'<ol class="crumbs">(.*?)</ol>', body, re.S).group(1)
    assert re.search(r'<li><a href="/">Board</a></li>\s*<li><a href="/plans">Plans</a></li>\s*<li>demo</li>',
                     crumbs)
    assert '<h1 class="lede">Demo workstream</h1>' in body
    facts = re.search(r'<dl class="facts">(.*?)</dl>', body, re.S).group(1)
    assert "<dt>tasks</dt>" in facts and "<dt>status</dt>" in facts
    assert "<dt>spent</dt>" in facts and "<dt>file</dt>" in facts
    assert ('<span class="strip" role="img" aria-label="1 ready, 1 waiting">'
            '<i class="s-ready"></i><i class="s-waiting"></i></span>') in facts
    assert "0 of 2 merged, 1 ready, 1 waiting" in facts
    assert "$0.50" in facts and "docs/plans/demo/demo.md" in facts
    acts = re.search(r'<div class="page-acts">(.*?)</div>', body, re.S).group(1)
    assert '<a class="btn" href="/run?plan=demo">Run plan</a>' in acts
    assert '<a class="btn btn-quiet" href="/#plan-demo">Show on the board</a>' in acts
    toc = re.search(r'<nav class="toc"(.*?)</nav>', body, re.S).group(1)
    assert '<a href="#execution-plan">Execution Plan</a>' in toc
    assert '<a href="#locked-decisions">Locked Decisions</a>' in toc
    assert '<a href="#problem">Problem</a>' in toc
    assert re.search(r'<li><a href="#execution-plan">Execution Plan</a>\s*<ol>\s*'
                     r'<li><a href="#locked-decisions">Locked Decisions</a></li>\s*</ol>\s*</li>', toc)
    assert re.search(r'<li><a href="#problem">Problem</a></li>', toc)
    assert '<h2 id="h-toc">Contents</h2>' in body
    assert '<div class="prose">' in body
    assert "<p>Intro prose.</p>" in body and "<p>After the contracts.</p>" in body
    assert '<h2 id="execution-plan">Execution Plan</h2>' in body
    assert '<h3 id="locked-decisions">Locked Decisions</h3>' in body
    assert "<main class=\"wrap\">" in body and "data-refresh" not in body
    assert "notice-you" not in body and "notice-bad" not in body

    # a plan without level-2 headings leaves the contents out, and a plan with no
    # task on the board offers neither Run plan nor Show on the board
    (repo / "docs/plans/flat").mkdir(parents=True)
    _write_plan(repo, "# Flat plan\n\nOnly prose, no headings.\n", "docs/plans/flat/flat.md")
    status, _, flat = _get(app, "/plans/flat")
    assert status == 200
    assert '<h1 class="lede">Flat plan</h1>' in flat
    assert "docs/plans/flat/flat.md" in flat
    assert 'class="toc"' not in flat
    assert "Run plan" not in flat and "Show on the board" not in flat
    assert "notice-you" not in flat and "notice-bad" not in flat


def test_plan_page_shows_each_contract_as_a_task_row_with_its_board_status(home, repo):
    on_board = [_contract("demo-t01", goal="Old goal"), _contract("demo-t02", depends=["demo-t01"]),
                _contract("demo-t04")]
    db = _board(home, on_board)
    db.update("demo-t04", status="pr_open", pr_url="https://github.test/pr/7",
              attempts=2, cost_usd=1.25)
    db.close()
    block_one = (_contract("demo-t01", goal="Goal from the file")
                 + _contract("demo-t02", depends=["demo-t01"]))
    block_two = _contract("demo-t03", depends=["demo-t01"]) + _contract("demo-t04")
    _write_plan(repo, f"""# Plan: Demo

Prose.

```yaml
{block_one}```

```python
print("demo")
```

```yaml
{block_two}```

```yaml
- name: not a contract
  value: no id key
```

After.
""")
    app = App(home, repo)
    status, _, body = _get(app, "/plans/demo")
    assert status == 200
    assert body.count('<ul class="rows task-cards">') == 2
    assert re.findall(r'<li class="row" id="task-([^"]+)">', body) == [
        "demo-t01", "demo-t02", "demo-t03", "demo-t04"]

    # on the board: the board's word, class and mark, the id linked, the goal from the file
    row = _task_row(body, "demo-t01")
    assert '<span class="status s-ready"><i class="mark"></i>Ready</span>' in row
    assert '<a class="id" href="/tasks/demo-t01">demo-t01</a>' in row
    assert "Goal from the file" in row and "Old goal" not in body
    assert 'class="why"' not in row
    assert '<span class="num quiet">low</span>' in row

    # a waiting task says what it waits for, as the board's readiness does, with links
    row = _task_row(body, "demo-t02")
    assert '<span class="status s-waiting"><i class="mark"></i>Waiting</span>' in row
    assert '<a class="id" href="/tasks/demo-t02">demo-t02</a>' in row
    assert 'waits for <a href="/tasks/demo-t01">demo-t01' in row
    assert "Goal for demo-t02" in row

    # not on the board: Not loaded, a plain id span, the file's goal and depends_on
    row = _task_row(body, "demo-t03")
    assert '<span class="status s-new"><i class="mark"></i>Not loaded</span>' in row
    assert '<span class="id">demo-t03</span>' in row and 'href="/tasks/demo-t03"' not in row
    assert "Goal for demo-t03" in row
    assert 'waits for <a href="/tasks/demo-t01">demo-t01' in row
    assert '<span class="num quiet">low</span>' in row
    assert not re.search(r">[^<]*build", row) and "$" not in row

    # a task with a pull request: the PR number links to the PR; the end shows builds and cost
    row = _task_row(body, "demo-t04")
    assert '<span class="status s-pr"><i class="mark"></i>PR open</span>' in row
    assert '<a href="https://github.test/pr/7">pull request #7</a>' in row
    assert ('<span class="num quiet">low</span><span class="num quiet builds">2 builds</span>'
            '<span class="num cost">$1.25</span>') in row

    # the board shows the same status words and marks for these tasks
    _, _, board = _get(app)
    for task_id, css, word in (("demo-t01", "s-ready", "Ready"),
                               ("demo-t02", "s-waiting", "Waiting"),
                               ("demo-t04", "s-pr", "PR open")):
        assert f'<i class="mark {css}" title="{task_id}: {word}"></i>' in board
        assert f'<span class="soft">{word}</span>' in board

    # the YAML as written follows the rows under a fold, escaped
    folds = re.findall(r'<details class="fold" id="contracts-\d+">(.*?)</details>', body, re.S)
    assert re.findall(r'<details class="fold" id="contracts-(\d+)"', body) == ["1", "2"]
    assert body.count("<summary>The contracts as written, 2 tasks</summary>") == 2
    assert "- id: demo-t01" in folds[0] and "- id: demo-t02" in folds[0]
    assert "&quot;Goal from the file&quot;" in folds[0]
    assert "- id: demo-t03" in folds[1] and "&quot;Goal for demo-t03&quot;" in folds[1]

    # every other fenced block stays code
    assert '<pre class="code"><code>print(&quot;demo&quot;)</code></pre>' in body
    assert '<pre class="code"><code>- name: not a contract' in body


def test_plan_page_links_task_ids_and_other_plans(home, repo):
    db = _board(home, [_contract("demo-t01"), _contract("demo-t02")])
    db.update("demo-t01", status="merged")
    db.close()
    (repo / "docs/plans/demo/other.md").write_text("# Plan: Other\n\nText.\n")
    (repo / "docs/plans/second.md").write_text("# Plan: Second workstream\n\nText.\n")
    _write_plan(repo, f"""# Plan: Demo

See demo-t01 and `demo-t02` in code, not demo-t09.

[other](other.md#part), [second](../second.md), [self](demo.md#problem),
[site](https://github.test/x), [plain](http://github.test/y), [anchor](#problem),
[next](../../NEXT.md#three), [db](factory/db.py).

## Problem

Text.

```yaml
{_contract("demo-t01")}{_contract("demo-t02")}```
""")
    status, _, body = _get(App(home, repo), "/plans/demo")
    assert status == 200
    # a task id on the board, as a word and as a whole code span, with its status class
    assert '<a class="task-ref" href="/tasks/demo-t01"><i class="s-merged"></i>demo-t01</a>' in body
    assert '<a class="task-ref" href="/tasks/demo-t02"><i class="s-ready"></i><code>demo-t02</code></a>' in body
    # an id that isn't on the board stays text
    assert "demo-t09" in body and 'href="/tasks/demo-t09"' not in body
    # a relative target that resolves to a plan doc goes to its plan page, keeping the fragment
    assert '<a href="/plans/other#part">other</a>' in body
    assert '<a href="/plans/second">second</a>' in body
    assert '<a href="/plans/demo#problem">self</a>' in body
    # https, http and fragment targets are kept
    assert '<a href="https://github.test/x">site</a>' in body
    assert '<a href="http://github.test/y">plain</a>' in body
    assert '<a href="#problem">anchor</a>' in body
    # every other target loses its link, with the target in the title
    assert '<span class="ref" title="../../NEXT.md#three">next</span>' in body
    assert '<span class="ref" title="factory/db.py">db</span>' in body
    assert 'href="../../NEXT.md' not in body and 'href="factory/db.py"' not in body


def test_plan_page_says_when_the_plan_and_the_board_disagree(home, repo):
    def drift(board, file_yaml):
        db = _board(home)
        db.conn.execute("DELETE FROM tasks")
        db.conn.commit()
        for contracts, plan in board:
            _add(db, contracts, plan)
        db.close()
        _write_plan(repo, f"# Plan: Demo\n\nText.\n\n```yaml\n{file_yaml}```\n")
        app = App(home, repo)
        return _get(app, "/plans/demo")[2]

    same = [_contract("demo-t01"), _contract("demo-t02", depends=["demo-t01"])]
    body = drift([(same, PLAN)], "".join(same))
    assert "This plan has changed" not in body and '<div class="notice' not in body
    assert 'action="/actions/sync"' not in body

    # two new, one changed, one removed: every non-zero part, in order
    body = drift([([_contract("demo-t01", goal="Old goal"), _contract("demo-t02")], PLAN)],
                 _contract("demo-t01", goal="New goal") + _contract("demo-t03")
                 + _contract("demo-t04"))
    assert ('This plan has changed since the board loaded it: '
            '2 new tasks, 1 changed, 1 removed. Load plans to bring the board up to date.') in body
    notice = re.search(r'<div class="notice notice-you".*?</div>', body, re.S).group(0)
    assert 'action="/actions/sync"' in notice and 'name="token"' in notice
    assert '<input type="hidden" name="next" value="/plans/demo">' in notice
    assert 'title="factory sync"' in notice and ">Load plans</button>" in notice

    # one new task, singular
    body = drift([([_contract("demo-t01")], PLAN)],
                 _contract("demo-t01") + _contract("demo-t03"))
    assert ('This plan has changed since the board loaded it: '
            '1 new task. Load plans to bring the board up to date.') in body

    # only a changed contract
    body = drift([([_contract("demo-t01", goal="Old goal")], PLAN)],
                 _contract("demo-t01", goal="New goal"))
    assert ('This plan has changed since the board loaded it: '
            '1 changed. Load plans to bring the board up to date.') in body

    # only a task the board still holds that the file no longer has
    body = drift([([_contract("demo-t01"), _contract("demo-t02")], PLAN)],
                 _contract("demo-t01"))
    assert ('This plan has changed since the board loaded it: '
            '1 removed. Load plans to bring the board up to date.') in body

    # a board row of another plan's file isn't this plan's removal
    body = drift([([_contract("demo-t01"), _contract("demo-t02")], PLAN),
                  ([_contract("elsewhere-t01")], "docs/plans/elsewhere/elsewhere.md")],
                 _contract("demo-t01"))
    assert ('This plan has changed since the board loaded it: '
            '1 removed. Load plans to bring the board up to date.') in body


def test_plan_page_with_contracts_the_board_cant_load(home, repo):
    broken = """- id: demo-t01
  goal: "Broken contract"
  spec_refs: []
  depends_on: []
  acceptance: ["Done"]
  verification: ["true"]
  risk: low
"""
    db = _board(home)
    db.conn.execute("DELETE FROM tasks")
    db.conn.commit()
    db.close()
    _write_plan(repo, f"""# Plan: Demo

Intro.

```yaml
{broken}```

```python
print("demo")
```

More prose.
""")
    status, _, body = _get(App(home, repo), "/plans/demo")
    assert status == 200
    assert '<div class="notice notice-bad"' in body
    assert html.escape("The board can't load this plan's contracts:", quote=True) in body
    assert html.escape("task 'demo-t01' missing=", quote=True) in body
    assert "notice-you" not in body
    # the file's contracts can't be loaded, so every block stays code
    assert '<ul class="rows task-cards">' not in body
    assert '<details class="fold"' not in body
    assert '<pre class="code"><code>- id: demo-t01' in body
    assert "&quot;Broken contract&quot;" in body
    assert '<pre class="code"><code>print(&quot;demo&quot;)</code></pre>' in body


def test_unknown_and_ambiguous_plan_names_are_404s(home, repo):
    _board(home).close()
    (repo / "docs/plans/a").mkdir(parents=True)
    (repo / "docs/plans/b").mkdir(parents=True)
    (repo / "docs/plans/a/dup.md").write_text("# Plan: Dup a\n")
    (repo / "docs/plans/b/dup.md").write_text("# Plan: Dup b\n")
    app = App(home, repo)
    assert _get(app, "/plans/demo")[0] == 200

    status, _, body = _get(app, "/plans/nope")
    assert status == 404
    assert html.escape("nope isn't a plan in this repository", quote=True) in body
    assert 'href="/plans"' in body

    status, _, body = _get(app, "/plans/dup")
    assert status == 404
    assert "docs/plans/a/dup.md" in body and "docs/plans/b/dup.md" in body

    # the name is looked up among plan stems, never read as a path
    for name in ("demo.md", "docs%2Fplans%2Fdemo%2Fdemo.md", "..%2FAGENTS.md", "AGENTS.md"):
        status, _, body = _get(app, f"/plans/{name}")
        assert status == 404
        assert '<div class="prose">' not in body
        assert '<h1 class="lede">Demo' not in body

    # the file is read as UTF-8 with invalid bytes replaced
    odd = repo / "docs/plans/odd"
    odd.mkdir(parents=True)
    (odd / "odd.md").write_bytes(b"# Plan: Odd\n\nBad \xff byte here.\n\n```yaml\n"
                                 + _contract("odd-t01").encode() + b"```\n")
    status, _, body = _get(app, "/plans/odd")
    assert status == 200
    assert '<h1 class="lede">Odd</h1>' in body
    assert "Bad \ufffd byte here." in body


class _Carried(HTMLParser):
    """Every tag and attribute the page itself carries, to prove plan text adds none."""

    def __init__(self):
        super().__init__()
        self.scripts, self.dangerous = [], []

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.scripts.append(dict(attrs).get("src"))
        self.dangerous += [name for name, _ in attrs if name.startswith("on") or name == "style"]


def test_plan_pages_escape_the_plan_text(home, repo):
    db = _board(home, [_contract("demo-t01", goal="Goal with <script>alert(1)</script> markup")])
    db.close()
    _write_plan(repo, f"""# Plan: <script>alert(1)</script> Demo

<script>alert(1)</script>

<div onmouseover="x()">hi</div>

Raw <img src=x onerror=alert(1)> image, a [bad](javascript:alert(1)) link and a [good](https://ok.test) one.

```yaml
{_contract("demo-t01", goal="Goal with <script>alert(1)</script> markup")}```

After.
""")
    app = App(home, repo)
    status, _, body = _get(app, "/plans/demo")
    assert status == 200
    assert "<script>alert" not in body
    assert html.escape("<script>alert(1)</script>", quote=True) in body
    assert html.escape('<div onmouseover="x()">hi</div>', quote=True) in body
    assert html.escape("<img src=x onerror=alert(1)>", quote=True) in body
    assert html.escape("Goal with <script>alert(1)</script> markup", quote=True) in body
    assert 'href="javascript:' not in body
    assert '<span class="ref" title="javascript:alert(1)">bad</span>' in body
    assert '<a href="https://ok.test">good</a>' in body

    for page in (body, _get(app, "/plans")[2]):
        carried = _Carried()
        carried.feed(page)
        assert carried.scripts == ["/static/app.js"]
        assert carried.dangerous == []


def test_plans_page_lists_every_plan_doc_with_its_status(home, repo):
    db = _board(home, [_contract("demo-t01"), _contract("demo-t02", depends=["demo-t01"])])
    db.update("demo-t01", status="merged", cost_usd=1.5)
    waiting = db.contract("demo-t02")
    db.upsert_task(replace(waiting, depends_on=(*waiting.depends_on, "demo-t99")))
    db.close()
    (repo / "docs/plans/alpha.md").write_text(f"# Plan: Alpha workstream\n\nText.\n")
    (repo / "docs/plans/alpha.md").write_text(
        (repo / "docs/plans/alpha.md").read_text() + "\n```yaml\n" + _contract("alpha-t01") + "```\n")
    (repo / "docs/plans/second").mkdir(parents=True)
    (repo / "docs/plans/second/second.md").write_text(f"# Plan: Second workstream\n\nText.\n")
    (repo / "docs/plans/second/second.md").write_text(
        (repo / "docs/plans/second/second.md").read_text() + "\n```yaml\n" + _contract("second-t01") + "```\n")
    (repo / "docs/plans/notes").mkdir(parents=True)
    (repo / "docs/plans/notes/empty.md").write_text("# Empty plan\n\nJust prose, no contracts.\n")
    status, _, body = _get(App(home, repo), "/plans")
    assert status == 200
    assert "<title>Plans · demo</title>" in body
    assert '<main class="wrap" data-refresh="2">' in body
    # demo has a waiting task, alpha and second have contracts but no board task, empty has none
    assert ('<h1 class="lede">' + html.escape("4 plans, 1 with work left. 2 aren't on the board yet.",
                                              quote=True) + "</h1>") in body
    heading = re.search(r'<h2 id="h-plans">(.*?)</h2>', body, re.S).group(1)
    assert 'Plans <span class="count">4</span>' in heading
    assert "docs/plans/**/*.md" in heading

    rows = dict(re.findall(r'<li id="plan-([^"]+)">(.*?)</li>', body, re.S))
    assert list(rows) == ["alpha", "demo", "empty", "second"]
    assert '<a class="plan-name" href="/plans/demo">demo</a>' in rows["demo"]
    assert ('<span class="strip" role="img" aria-label="1 merged, 1 waiting">'
            '<i class="s-merged"></i><i class="s-waiting"></i></span>') in rows["demo"]
    assert ('<span class="plan-about"><span class="plan-title">Demo</span>'
            '<span class="plan-path">docs/plans/demo/demo.md</span></span>') in rows["demo"]
    assert ('<span class="plan-end"><span class="plan-counts">1 of 2 merged, 1 waiting</span>'
            '<span class="num">$1.50</span></span>') in rows["demo"]
    for name, path, title, counts, label in (
            ("alpha", "docs/plans/alpha.md", "Alpha workstream", "Not on the board yet",
             "not on the board"),
            ("empty", "docs/plans/notes/empty.md", "Empty plan", "No task contracts",
             "no task contracts"),
            ("second", "docs/plans/second/second.md", "Second workstream", "Not on the board yet",
             "not on the board")):
        row = rows[name]
        assert f'<a class="plan-name" href="/plans/{name}">{name}</a>' in row
        assert f'<span class="strip" role="img" aria-label="{label}"></span>' in row
        assert f'<span class="plan-title">{title}</span><span class="plan-path">{path}</span>' in row
        assert f'<span class="plan-counts">{counts}</span>' in row

    # the top bar runs Load plans, returning to /plans
    form = re.search(r'<form class="inline" method="post" action="/actions/sync">.*?</form>', body,
                     re.S).group(0)
    assert '<input type="hidden" name="next" value="/plans">' in form
    assert 'title="factory sync"' in form and ">Load plans</button>" in form

    # no plan docs: the lede says so, and the config's plans globs are named
    for path in sorted((repo / "docs/plans").rglob("*.md"), reverse=True):
        path.unlink()
    status, _, body = _get(App(home, repo), "/plans")
    assert status == 200
    assert '<h1 class="lede">No plans yet.</h1>' in body
    assert "docs/plans/**/*.md" in body


def test_plan_docs_are_parsed_again_only_when_they_change(home, repo, monkeypatch):
    (repo / "docs/plans/second").mkdir(parents=True)
    (repo / "docs/plans/second/second.md").write_text(plan_text(_contract("second-t01")))
    db = _board(home, [_contract("demo-t01")])
    db.close()

    parsed = []
    real = contracts.parse_text

    def counting(text, plan=""):
        parsed.append(text)
        return real(text, plan)

    def doc_parses():
        # a plan doc's text starts with its level-1 heading; a single fenced block doesn't
        return [text for text in parsed if text.startswith("# ")]

    monkeypatch.setattr(contracts, "parse_text", counting)
    app = App(home, repo)
    assert _get(app, "/plans")[0] == 200
    assert len(doc_parses()) == 2                 # each plan doc, once
    assert _get(app, "/plans")[0] == 200
    assert len(doc_parses()) == 2                 # nothing changed: nothing parsed again
    assert _get(app, "/plans/demo")[0] == 200
    assert _get(app, "/plans/second")[0] == 200
    assert len(doc_parses()) == 2                 # a plan page uses the cache too

    path = _write_plan(repo, plan_text(_contract("demo-t01") + _contract("demo-t02", goal="A fresh goal")))
    assert _get(app, "/plans")[0] == 200
    assert len(doc_parses()) == 3                 # only the changed file
    assert [text for text in doc_parses() if "A fresh goal" in text]

    path.write_text(path.read_text())
    os.utime(path, (0, 0))                        # same size, new modification time
    assert _get(app, "/plans")[0] == 200
    assert len(doc_parses()) == 4


def test_every_page_has_plans_in_its_navigation(home, repo):
    db = _board(home, [_contract("demo-t01")])
    run_id = db.start_run("demo-t01", "build", 1)
    _write_transcript(db, home, "demo-t01", run_id, [_system(0, "go"), _ai(1, 1, "thinking")])
    db.close()
    app = App(home, repo)

    plain = '<a href="/">Board</a><a href="/plans">Plans</a><a href="/activity">Activity</a>'
    board = ('<a href="/" aria-current="page">Board</a><a href="/plans">Plans</a>'
             '<a href="/activity">Activity</a>')
    plans = ('<a href="/">Board</a><a href="/plans" aria-current="page">Plans</a>'
             '<a href="/activity">Activity</a>')
    # the pages moved to the new frame keep Board and Plans, with Commands you ran in the menu
    moved = '<nav class="nav" aria-label="Pages"><a href="/">Board</a><a href="/plans">Plans</a></nav>'
    moved_board = ('<nav class="nav" aria-label="Pages"><a href="/" aria-current="page">Board</a>'
                   '<a href="/plans">Plans</a></nav>')

    assert moved_board in _get(app)[2]
    assert moved in _get(app, "/activity")[2]
    assert plans in _get(app, "/plans")[2]
    assert plans in _get(app, "/plans/demo")[2]
    for path in ("/tasks/demo-t01", f"/tasks/demo-t01/runs/{run_id:05d}",
                 "/run?task=demo-t01"):
        assert plain in _get(app, path)[2]
    for path in ("/confirm?action=stop&target=demo-t01", "/nope"):
        assert moved in _get(app, path)[2]


def test_plan_pages_show_invalid_yaml_instead_of_failing(home, repo):
    _write_plan(repo, '# Plan: Demo\n\n```yaml\n- id: demo-t01\n  goal: "unterminated\n```\n')
    _board(home).close()
    app = App(home, repo)

    status, _, body = _get(app, "/plans/demo")
    assert status == 200
    assert '<div class="notice notice-bad" role="status">' in body
    assert "The board can&#x27;t load this plan&#x27;s contracts:" in body
    assert '<ul class="rows task-cards">' not in body
    assert '<pre class="code"><code>' in body
    assert _get(app, "/plans")[0] == 200


def test_plans_page_uses_board_readiness_and_the_mockup_structure(home, repo):
    db = _board(home, [_contract("demo-t01"), _contract("demo-t02", depends=["demo-t01"])])
    db.update("demo-t01", status="merged")
    db.close()
    app = App(home, repo)

    board = _get(app)[2]
    assert 'aria-label="1 merged, 1 ready"' in board
    assert '<span class="num">1 of 2</span>' in board
    status, _, body = _get(app, "/plans")
    assert status == 200
    row = re.search(r'<li id="plan-demo">(.*?)</li>', body, re.S).group(1)
    assert 'aria-label="1 merged, 1 ready"' in row
    assert '<i class="s-merged"></i><i class="s-ready"></i>' in row
    assert '<span class="plan-counts">1 of 2 merged, 1 ready</span>' in row
    assert '<section class="block" aria-labelledby="h-plans">' in body
    assert '<span class="aside mono">docs/plans/**/*.md</span>' in body
    assert body.count('class="live-dot"') == 1


def test_a_plan_heading_without_contracts_is_not_unloaded(home, repo):
    _write_plan(repo, "# Plan: Empty workstream\n\nJust prose.\n")
    _board(home).close()
    status, _, body = _get(App(home, repo), "/plans")

    assert status == 200
    assert '<h1 class="lede">1 plan, 0 with work left.</h1>' in body
    row = re.search(r'<li id="plan-demo">(.*?)</li>', body, re.S).group(1)
    assert '<span class="plan-counts">No task contracts</span>' in row
    assert 'aria-label="no task contracts"' in row


def test_plan_page_actions_are_inside_the_page_head(home, repo):
    db = _board(home, [_contract("demo-t01"), _contract("demo-t02", depends=["demo-t01"])])
    db.close()
    body = _get(App(home, repo), "/plans/demo")[2]

    before_actions = (body.split('<div class="page-head">', 1)[1]
                      .split('<div class="page-acts">', 1)[0])
    assert before_actions.count("<div") == before_actions.count("</div>")
    assert '</dl><div class="page-acts">' in body


def test_a_plan_deleted_during_discovery_is_skipped(home, repo, monkeypatch):
    _board(home).close()
    discover = contracts.discover_plans

    def discover_then_delete(root, config):
        paths = discover(root, config)
        paths[0].unlink()
        return paths

    monkeypatch.setattr(contracts, "discover_plans", discover_then_delete)
    status, _, body = _get(App(home, repo), "/plans")
    assert status == 200
    assert '<h1 class="lede">No plans yet.</h1>' in body


# ------------------------------------ a searchable plan list (compact-status-t02)

def _plan_doc(title, contracts=()):
    """A plan doc whose level-1 heading is its title, with its contracts in one fence."""
    return (f"# Plan: {title}\n\nProse.\n"
            + (f"\n```yaml\n{''.join(contracts)}```\n" if contracts else ""))


def _sync_doc(db, repo, plan, text):
    """Write a plan doc, then load exactly the text the checkout now holds onto the board."""
    _write_plan(repo, text, plan)
    tasks = parse_text(text, plan)
    db.sync({task.id: task for task in tasks})
    return tasks


def _plan_paths(body):
    """Every listed plan row's repository-relative path, in the order the page lists them."""
    return re.findall(r'<span class="plan-path">([^<]+)</span>', body)


def _plan_row(body, name):
    row = re.search(rf'<li id="plan-{name}">(.*?)</li>', body, re.S)
    assert row, f"the page lists no plan row for {name}"
    return row.group(1)


def _q_input(body):
    """The search field, whatever else the tag carries."""
    field = re.search(r'<input\b[^>]*\bname="q"[^>]*>', body)
    assert field, "the page has no q input"
    return field.group(0)


def _search_form(body):
    """The form that submits q as a plain GET, so a search works without JavaScript."""
    for form in re.findall(r"<form\b[^>]*>.*?</form>", body, re.S):
        if 'name="q"' in form and 'method="post"' not in form:
            return form
    raise AssertionError("the page has no JavaScript-free form that submits q")


def _clear_link(body):
    """The link that drops the query and returns to the plain /plans route."""
    return re.search(r'<a\b[^>]*href="/plans"[^>]*>\s*Clear\s*</a>', body)


def _finished_group(body):
    """/plans's one Finished group: (opening tag, inner html), or None while it's omitted."""
    opening = re.search(r'<details\b[^>]*\bclass="[^"]*\bfinished\b[^"]*"[^>]*>', body)
    if opening is None:
        return None
    depth, at, close = 1, opening.end(), None
    while depth:
        change = re.compile(r"<details\b[^>]*>|</details>").search(body, at)
        assert change, "the Finished group never closes"
        depth += -1 if change.group(0) == "</details>" else 1
        at, close = change.end(), change
    return opening.group(0), body[opening.end():close.start()]


def _page_text(body):
    """The page's wording with its tags stripped, so phrasing can be checked apart from markup."""
    return re.sub(r"<[^>]+>", " ", body)


def _group_summary(inner):
    """The Finished group's summary as text, so its wording can be checked apart from markup."""
    return re.sub(r"<[^>]+>", "", re.search(r"<summary>(.*?)</summary>", inner, re.S).group(1))


def test_plans_search_matches_metadata_and_defined_task_ids(home, repo):
    _board(home).close()
    for name in ("finder", "notes", "deep", "zed"):
        (repo / "docs/plans" / name).mkdir()
    _write_plan(repo, _plan_doc("Finder workstream",
                                [_contract("seek-t01"), _contract("seek-t02", depends=["seek-t01"])]),
                "docs/plans/finder/finder.md")
    # twin-t01 only mentions another plan's task, and only its goal says xylophone
    _write_plan(repo, _plan_doc("Twin memo",
                                [_contract("twin-t01", "Only the goal says xylophone",
                                           depends=["seek-t01"])]),
                "docs/plans/notes/twin.md")
    _write_plan(repo, _plan_doc("Twin deep", [_contract("dup-t01")]), "docs/plans/deep/twin.md")
    _write_plan(repo, _plan_doc("Zebra crossing", [_contract("zeta-t01")]), "docs/plans/zed/zed.md")
    app = App(home, repo)
    every = ["docs/plans/demo/demo.md", "docs/plans/finder/finder.md", "docs/plans/deep/twin.md",
             "docs/plans/notes/twin.md", "docs/plans/zed/zed.md"]

    # browsing keeps the ordinary list, with a search control that needs no JavaScript
    status, _, browse = _get(app, "/plans")
    assert status == 200 and _plan_paths(browse) == every
    form = _search_form(browse)
    label = re.search(r"<label\b[^>]*>(.*?)</label>", form, re.S)
    field = _q_input(form)
    assert label, "the search form has a Search plans label"
    assert "Search plans" in label.group(1)
    for_id = re.search(r'\bfor="([^"]+)"', label.group(0))
    assert ((for_id is None and field in label.group(1))
            or (for_id is not None and f'id="{for_id.group(1)}"' in field)), \
        "the Search plans label names the q input"
    assert re.search(r"[Nn]ame, title, path or task ID", form), "the hint says what matches"
    assert (re.search(r"<button\b[^>]*>\s*Search\s*</button>", form)
            or any('type="submit"' in tag and 'value="Search"' in tag
                   for tag in re.findall(r"<input\b[^>]*>", form))), "the form submits itself"
    assert not _clear_link(browse)

    # a stem match, with two docs of one name ordered by path and each rendered once
    _, _, body = _get(app, "/plans?" + urlencode({"q": "twin"}))
    assert _plan_paths(body) == ["docs/plans/deep/twin.md", "docs/plans/notes/twin.md"]
    assert "2 of 5 plans" in _page_text(body)
    assert body.count('<span class="plan-path">docs/plans/notes/twin.md</span>') == 1

    # a title match in any case, with the query's surrounding whitespace trimmed
    for query in ("Zebra", "ZEBRA", "  zebra  "):
        _, _, body = _get(app, "/plans?" + urlencode({"q": query}))
        assert _plan_paths(body) == ["docs/plans/zed/zed.md"], query
        assert "1 of 5 plans" in _page_text(body)

    # a repository-relative path match, a title's substring and a literal punctuated path
    _, _, body = _get(app, "/plans?" + urlencode({"q": "notes"}))
    assert _plan_paths(body) == ["docs/plans/notes/twin.md"]
    _, _, body = _get(app, "/plans?" + urlencode({"q": "ebra"}))
    assert _plan_paths(body) == ["docs/plans/zed/zed.md"]
    _, _, body = _get(app, "/plans?" + urlencode({"q": "docs/plans/zed/zed.md"}))
    assert _plan_paths(body) == ["docs/plans/zed/zed.md"]

    # a task id the plan defines, linked to that task's row on its plan page
    _, _, body = _get(app, "/plans?" + urlencode({"q": "demo-t02"}))
    assert _plan_paths(body) == ["docs/plans/demo/demo.md"]
    demo = _plan_row(body, "demo")
    assert re.search(r'<a\b[^>]*href="/plans/demo#task-demo-t02"[^>]*>\s*demo-t02\s*</a>', demo)
    # an id another plan only mentions doesn't pull that plan into the results
    _, _, body = _get(app, "/plans?" + urlencode({"q": "seek-t01"}))
    assert _plan_paths(body) == ["docs/plans/finder/finder.md"]
    # of several matching ids, the first in file order is the one shown
    _, _, body = _get(app, "/plans?" + urlencode({"q": "seek-t"}))
    assert _plan_paths(body) == ["docs/plans/finder/finder.md"]
    finder = _plan_row(body, "finder")
    assert re.search(r'<a\b[^>]*href="/plans/finder#task-seek-t01"[^>]*>\s*seek-t01\s*</a>', finder)
    assert "#task-seek-t02" not in finder

    # a goal's prose, a glob and a regular expression all match nothing
    for query in ("xylophone", "zed.*", "*.md"):
        _, _, body = _get(app, "/plans?" + urlencode({"q": query}))
        assert _plan_paths(body) == [], query
        assert "No matching plans" in body

    # absent or blank q keeps the ordinary list, with nothing to clear
    for query in ("", "   "):
        _, _, body = _get(app, "/plans?" + urlencode({"q": query}))
        assert _plan_paths(body) == every
        assert "No matching plans" not in body
        assert not _clear_link(body)


def test_plans_fold_only_finished_synced_documents(home, repo, monkeypatch):
    for name in ("hold", "wait", "stale", "broken", "draft", "notes"):
        (repo / "docs/plans" / name).mkdir()
    db = open_db(home)
    _sync_doc(db, repo, PLAN, (repo / PLAN).read_text())
    _sync_doc(db, repo, "docs/plans/hold/hold.md", _plan_doc("Held", [_contract("hold-t01")]))
    _sync_doc(db, repo, "docs/plans/wait/wait.md",
              _plan_doc("Waiting", [_contract("wait-t01", depends=["wait-t99"])]))
    _sync_doc(db, repo, "docs/plans/stale/stale.md",
              _plan_doc("Stale", [_contract("stale-t01", "The goal the board loaded"),
                                  _contract("stale-t02")]))
    _sync_doc(db, repo, "docs/plans/broken/broken.md",
              _plan_doc("Broken", [_contract("broken-t01")]))
    # a doc that never reached the board, and rows under a path no doc has
    _write_plan(repo, _plan_doc("Draft", [_contract("draft-t01")]), "docs/plans/draft/draft.md")
    _add(db, [_contract("shadow-t01")], "docs/plans/shadow/shadow.md")
    _write_plan(repo, _plan_doc("Shadow", [_contract("shadow-t01")]), "docs/plans/shadow.md")
    _write_plan(repo, _plan_doc("Prose only"), "docs/plans/notes/prose.md")
    db.close()
    # one finished file changes after the board loaded it, and another stops parsing at all
    _write_plan(repo, _plan_doc("Stale", [_contract("stale-t01", "A goal the board never loaded"),
                                          _contract("stale-t02")]), "docs/plans/stale/stale.md")
    _write_plan(repo, '# Plan: Broken\n\n```yaml\n- id: broken-t01\n  goal: "unterminated\n```\n',
                "docs/plans/broken/broken.md")
    app = App(home, repo)
    every = ["docs/plans/broken/broken.md", "docs/plans/demo/demo.md", "docs/plans/draft/draft.md",
             "docs/plans/hold/hold.md", "docs/plans/notes/prose.md", "docs/plans/shadow.md",
             "docs/plans/stale/stale.md", "docs/plans/wait/wait.md"]

    # while no row is merged or held, no Finished group is rendered at all
    _, _, body = _get(app, "/plans")
    assert _finished_group(body) is None
    assert _plan_paths(body) == every

    db = open_db(home)
    for task_id, status in (("demo-t01", "merged"), ("demo-t02", "merged"), ("hold-t01", "abandoned"),
                            ("stale-t01", "merged"), ("stale-t02", "merged"),
                            ("broken-t01", "merged"), ("shadow-t01", "merged")):
        db.update(task_id, status=status)
    db.close()

    # the board's rows are grouped once per request
    grouped, real_groups = [], observe.plan_groups

    def counting(db, rows):
        grouped.append(rows)
        return real_groups(db, rows)

    monkeypatch.setattr(observe, "plan_groups", counting)
    _, _, body = _get(app, "/plans")
    assert len(grouped) <= 1

    # only valid, unchanged docs whose own rows are all merged or held fold
    assert _plan_paths(body) == ["docs/plans/broken/broken.md", "docs/plans/draft/draft.md",
                                 "docs/plans/notes/prose.md", "docs/plans/shadow.md",
                                 "docs/plans/stale/stale.md", "docs/plans/wait/wait.md"]
    group = _finished_group(body)
    assert group, "the merged and held plans share one Finished group"
    opening, inner = group
    assert not re.search(r"\sopen\b", opening), "the group starts closed"
    group_id = re.search(r'\bid="([^"]*)"', opening)
    assert group_id and group_id.group(1), "the group has a stable details id"
    assert re.findall(r'<li id="plan-([^"]+)"', inner) == ["demo", "hold"]
    assert re.search(r"\b2 finished plans\b", _group_summary(inner))
    assert '<a class="plan-name" href="/plans/demo">demo</a>' in inner
    assert "docs/plans/demo/demo.md" in inner
    assert body.index(opening) > body.index('id="plan-wait"'), "the group follows the ordinary list"

    # what stays visible keeps its status, counts and why it isn't folded
    assert '<span class="plan-counts">0 of 1 merged, 1 waiting</span>' in _plan_row(body, "wait")
    assert 'aria-label="1 waiting"' in _plan_row(body, "wait")
    assert "Not on the board yet" in _plan_row(body, "draft")        # never loaded
    assert "Not on the board yet" in _plan_row(body, "shadow")       # its rows are another path's
    assert '<span class="plan-counts">2 of 2 merged</span>' in _plan_row(body, "stale")  # changed
    assert "No task contracts" in _plan_row(body, "prose")
    assert '<h2 id="h-plans">Plans <span class="count">8</span>' in body   # every doc still counts

    # the same group, with the same id, takes in a plan that finishes later
    db = open_db(home)
    db.update("wait-t01", status="merged")
    db.close()
    _, _, body = _get(app, "/plans")
    opening_again, inner_again = _finished_group(body)
    assert re.search(r'\bid="([^"]*)"', opening_again).group(1) == group_id.group(1)
    assert re.findall(r'<li id="plan-([^"]+)"', inner_again) == ["demo", "hold", "wait"]
    assert re.search(r"\b3 finished plans\b", _group_summary(inner_again))


def test_plans_search_reveals_finished_matches_and_clears(home, repo):
    db = open_db(home)
    _sync_doc(db, repo, PLAN, (repo / PLAN).read_text())
    (repo / "docs/plans/live").mkdir()
    _sync_doc(db, repo, "docs/plans/live/live.md", _plan_doc("Live", [_contract("live-t01")]))
    db.close()
    (repo / "docs/plans/draft").mkdir()
    _write_plan(repo, _plan_doc("Draft", [_contract("draft-t01")]), "docs/plans/draft/draft.md")
    db = open_db(home)
    db.update("demo-t01", status="merged", cost_usd=1.5)
    db.update("demo-t02", status="merged", cost_usd=0.5)
    db.close()
    app = App(home, repo)

    # browsing folds the finished plan behind one closed, counted group
    _, _, body = _get(app, "/plans")
    assert _plan_paths(body) == ["docs/plans/draft/draft.md", "docs/plans/live/live.md"]
    group = _finished_group(body)
    assert group, "the finished plan folds behind one Finished group"
    opening, inner = group
    assert re.findall(r'<li id="plan-([^"]+)"', inner) == ["demo"]
    assert re.search(r"\b1 finished plan\b", _group_summary(inner))
    assert not re.search(r"\sopen\b", opening)

    # a task id finds the finished plan directly, unfolded, with its counts, cost and id link
    _, _, body = _get(app, "/plans?" + urlencode({"q": "demo-t01"}))
    assert '<main class="wrap" data-refresh="2">' in body
    assert _plan_paths(body) == ["docs/plans/demo/demo.md"]
    assert "1 of 3 plans" in _page_text(body)
    assert _finished_group(body) is None, "a search reveals every match"
    demo = _plan_row(body, "demo")
    assert '<span class="plan-counts">2 of 2 merged</span>' in demo
    assert '<span class="num">$2.00</span>' in demo
    assert re.search(r'<a\b[^>]*href="/plans/demo#task-demo-t01"[^>]*>\s*demo-t01\s*</a>', demo)
    assert _clear_link(body)

    # so does the plan's name
    _, _, body = _get(app, "/plans?" + urlencode({"q": "Demo"}))
    assert _plan_paths(body) == ["docs/plans/demo/demo.md"]

    # Clear returns to the ordinary list, drafts included
    _, _, body = _get(app, "/plans")
    assert _plan_paths(body) == ["docs/plans/draft/draft.md", "docs/plans/live/live.md"]
    assert re.findall(r'<li id="plan-([^"]+)"', _finished_group(body)[1]) == ["demo"]

    # zero matches on a nonempty checkout, unlike a checkout with no plan docs at all
    _, _, body = _get(app, "/plans?" + urlencode({"q": "nothing here"}))
    assert _plan_paths(body) == []
    assert "No matching plans" in body and "0 of 3 plans" in _page_text(body)
    assert _clear_link(body)
    for path in sorted((repo / "docs/plans").rglob("*.md"), reverse=True):
        path.unlink()
    for path in ("/plans", "/plans?" + urlencode({"q": "demo"})):
        _, _, body = _get(app, path)
        assert '<h1 class="lede">No plans yet.</h1>' in body
        assert "No matching plans" not in body
        assert "docs/plans/**/*.md" in body


def test_plans_search_escapes_and_keeps_the_query(home, repo):
    _board(home).close()
    (repo / "docs/plans/amp").mkdir()
    title = 'Amp & "quoted" 50% <b>work</b>'
    _write_plan(repo, _plan_doc(title, [_contract("amp-t01")]), "docs/plans/amp/amp.md")
    query = 'Amp & "quoted" 50%'
    recording = Recording(exit_code=0, output="synced 2 tasks\n")
    app = App(home, repo, launch=recording)
    path = "/plans?" + urlencode({"q": query})

    # the query matches the title, and both come back escaped
    status, _, body = _get(app, path)
    assert status == 200
    assert _plan_paths(body) == ["docs/plans/amp/amp.md"]
    assert "1 of 2 plans" in _page_text(body)
    assert html.escape(title, quote=True) in body
    assert query not in body
    assert f'value="{html.escape(query, quote=True)}"' in _q_input(body)

    # the live refresh repeats the same GET, and the query survives it
    _, _, again = _get(app, path)
    assert _plan_paths(again) == ["docs/plans/amp/amp.md"]
    assert f'value="{html.escape(query, quote=True)}"' in again

    # markup in the query is never markup in the page
    bad = "<script>alert(1)</script>"
    _, _, body = _get(app, "/plans?" + urlencode({"q": bad}))
    assert "No matching plans" in body
    assert bad not in body
    assert html.escape(bad, quote=True) in body

    # a search starts no job; only Load plans does, and it returns to the search
    assert recording.calls == [] and not (home / "web" / "jobs").exists()
    _, _, page = _get(app, path)
    form = re.search(r'<form class="inline" method="post" action="/actions/sync">.*?</form>',
                     page, re.S).group(0)
    next_ = html.unescape(re.search(r'name="next" value="([^"]*)"', form).group(1))
    destination = urlsplit(next_)
    assert destination.path == "/plans"
    assert parse_qs(destination.query)["q"] == [query]
    status, headers, _ = _post(app, "sync", {"next": next_})
    assert status == 303
    location = urlsplit(headers["Location"])
    assert location.path == "/plans"
    assert parse_qs(location.query)["q"] == [query]
    assert len(recording.calls) == 1


# --------------------------------- links between plans and tasks (plan-pages-t03)

def test_board_plan_cards_link_to_their_plan_pages(home, repo):
    db = _board(home, [_contract("card-t01")])
    _add(db, [_contract("leaf-t01")], "docs/plans/leaf/leaf.md")
    _add(db, [_contract("gone-t01")], "docs/plans/gone/gone.md")
    db.close()
    (repo / "docs/plans/leaf").mkdir(parents=True)
    (repo / "docs/plans/leaf/leaf.md").write_text(plan_text(_contract("leaf-t01")))

    status, _, body = _get(App(home, repo))
    assert status == 200
    # a plan whose document exists links its name to the plan page
    for name in ("demo", "leaf"):
        assert f'<b><a href="/plans/{name}">{name}</a></b>' in body
    # a plan whose document no longer exists has a plain name
    gone = re.search(r'<details id="plan-gone"[^>]*>(.*?)</details>', body, re.S).group(1)
    assert "<b>gone</b>" in gone and 'href="/plans/gone"' not in gone
    assert body.count("<b><a href=\"/plans/") == 2


def test_breadcrumbs_go_to_the_tasks_row_on_its_plan_page(home, repo):
    db = _board(home, [_contract("crumb-t01")])
    run = db.start_run("crumb-t01", "build", 1)
    _write_transcript(db, home, "crumb-t01", run, [_system(0, "prompt"), _ai(1, 1, "done")])
    db.finish_run(run, "committed")
    _add(db, [_contract("lost-t01")], "docs/plans/lost/lost.md")
    lost = db.start_run("lost-t01", "build", 1)
    _write_transcript(db, home, "lost-t01", lost, [_system(0, "prompt"), _ai(1, 1, "done")])
    db.finish_run(lost, "committed")
    _add(db, [_contract("done-t01")], "docs/plans/done/done.md")
    db.update("done-t01", status="merged")
    db.close()
    app = App(home, repo)

    # the plan crumb goes to the task's row on its plan page
    crumb = '<li><a href="/plans/demo#task-crumb-t01">demo</a></li>'
    for path in ("/tasks/crumb-t01", f"/tasks/crumb-t01/runs/{run}", "/run?task=crumb-t01"):
        status, _, body = _get(app, path)
        assert status == 200
        assert crumb in body
    # a plan's run form points at the plan page itself, not a task row
    status, _, body = _get(app, "/run?plan=demo")
    assert status == 200
    assert '<li><a href="/plans/demo">demo</a></li>' in body

    # a plan file that no longer exists falls back to the board's plan card
    fallback = '<li><a href="/#plan-lost">lost</a></li>'
    for path in ("/tasks/lost-t01", f"/tasks/lost-t01/runs/{lost}",
                 "/run?task=lost-t01", "/run?plan=lost"):
        status, _, body = _get(app, path)
        assert status == 200
        assert fallback in body

    # the Back to PLAN link on an error page is unchanged
    status, _, body = _post(app, "run", {"target": "done", "max_cost": "5.00"})
    assert status == 409
    assert re.search(r'<a[^>]*href="/#plan-done">Back to done</a>', body)


def test_task_page_links_spec_refs_into_plan_pages(home, repo):
    contract = """- id: reads-t01
  goal: "Read the plan sections this task names"
  spec_refs: ["docs/plans/demo/demo.md", "docs/plans/demo/demo.md#links-between-plans-and-tasks",
              "docs/spec/greeting.md#hello", "docs/plans/webui.md#task-page"]
  depends_on: []
  non_goals: []
  acceptance: ["Done"]
  verification: ["true"]
  risk: low
"""
    _board(home, [contract]).close()

    status, _, body = _get(App(home, repo), "/tasks/reads-t01")
    assert status == 200
    reads = re.search(r"<h3>Reads</h3>(.*?)</ul>", body, re.S).group(1)
    # a spec ref naming a plan doc becomes a link into its plan page, keeping any fragment
    assert ('<li class="mono"><a href="/plans/demo">docs/plans/demo/demo.md</a></li>' in reads)
    assert ('<li class="mono"><a href="/plans/demo#links-between-plans-and-tasks">'
            'docs/plans/demo/demo.md#links-between-plans-and-tasks</a></li>' in reads)
    # every other spec ref stays text
    assert '<li class="mono">docs/spec/greeting.md#hello</li>' in reads
    assert '<li class="mono">docs/plans/webui.md#task-page</li>' in reads
    assert reads.count("<li") == 4 and reads.count("<a ") == 2


# ------------------------------------------- the worker's line (devbox-t05)

def _spent(db, task_id, amount):
    """One run of task_id that started now (today, UTC) and cost `amount`."""
    run = db.start_run(task_id, "build", 1, model="m")
    db.conn.execute("UPDATE runs SET cost_usd=? WHERE id=?", (amount, run))
    db.conn.commit()


def _worker_file(home, pid, *, state="waiting", detail="3 PRs wait for a merge: #87, #89, #93",
                 started="2026-12-01T09:05:44+00:00", updated="2026-12-01T10:10:02+00:00",
                 budget=20.0):
    """$FACTORY_HOME/worker.json, as `factory start` writes it (factory/worker.py)."""
    (home / "worker.json").write_text(json.dumps({
        "pid": pid, "started_at": started, "budget": budget, "plans": [],
        "state": state, "detail": detail, "updated_at": updated}) + "\n")


def test_the_board_shows_the_worker(home, repo):
    db = _board(home, [_contract("work-t01")])
    _spent(db, "work-t01", 1.25)
    _worker_file(home, os.getpid(),
                 detail="3 PRs wait for a merge: #87, #89, #93 <script>alert(1)</script>",
                 budget=5.0)
    line = observe.worker_line(db, home)
    assert line == (f"worker: pid {os.getpid()} since 09:05 UTC · waiting"
                    " · $1.25 of $5.00 today · 3 PRs wait for a merge: #87, #89, #93"
                    " <script>alert(1)</script>")
    db.close()

    app = App(home, repo)
    status, _, body = _get(app)
    assert status == 200
    assert not re.search(r'class="[^"]*\bworker\b[^"]*"', body)
    light = re.search(r'<span title="([^"]*)"><i class="light"></i>Worker running</span>', body)
    assert light is not None
    title = html.unescape(light.group(1))
    assert "waiting" in title
    assert "3 PRs wait for a merge: #87, #89, #93 <script>alert(1)</script>" in title
    assert "$1.25 of $5.00 today" in body
    assert "<script>alert(1)</script>" not in body

    # with no worker the header light is off, and there is no worker line
    (home / "worker.json").unlink()
    _, _, body = _get(app)
    assert '<i class="light off"></i>Worker off</span>' in body, re.search(r'<div class="lights">(.*?)</div>', body, re.S).group(1)
    assert not re.search(r'class="[^"]*\bworker\b[^"]*"', body)
    assert "worker: pid" not in body


# ------------------------------------------- telling the running agent (steer-t04)


def _say_form(body: str) -> str:
    """The task page's say form, as a slice of the page."""
    start = body.index('<form class="say"')
    return body[start:body.index("</form>", start) + len("</form>")]


def test_a_running_task_page_has_the_message_box_and_this_runs_messages(home, repo):
    db = _board(home, [_contract("say-t01"), _contract("say-t02"), _contract("say-t03")])
    app = App(home, repo)

    # a running task: an active status with a live process, and a live build run
    db.update("say-t01", status="building")
    db.claim("say-t01", os.getpid())
    # a message from an earlier claim cycle is not this run's: the claim moves on
    db.update("say-t01", started_at="2026-01-01T09:00:00+00:00")
    db.add_message("say-t01", "from the earlier claim")
    db.claim("say-t01", os.getpid())
    run = db.start_run("say-t01", "build", 1)
    db.add_message("say-t01", "the report is due friday")
    db.deliver_messages("say-t01", run, 9)
    db.add_message("say-t01", "check the failing test first")
    dropped = db.add_message("say-t01", "and answer the question")
    db.conn.execute("UPDATE messages SET dropped_at='2026-01-01T10:07:00+00:00' WHERE id=?", (dropped,))
    for text, when in (("the report is due friday", "2026-01-01T10:00:00+00:00"),
                       ("check the failing test first", "2026-01-01T10:05:00+00:00"),
                       ("and answer the question", "2026-01-01T10:07:00+00:00")):
        db.conn.execute("UPDATE messages SET sent_at=? WHERE task_id='say-t01' AND text=?", (when, text))
    db.conn.commit()

    _, _, body = _get(app, "/tasks/say-t01")
    panel = re.search(r'<section class="next-step" aria-labelledby="h-next">(.*?)</section>', body, re.S).group(1)
    # the box and this run's message list sit inside the next-step panel, after the Stop button
    stop = 'href="/confirm?action=stop&amp;target=say-t01"'
    assert panel.index(stop) < panel.index('<form class="say"') < panel.index('<ol class="messages"')

    form = _say_form(body)
    assert 'action="/actions/say"' in form and 'method="post"' in form
    assert f'<input type="hidden" name="token" value="{app.token}">' in form
    assert '<input type="hidden" name="target" value="say-t01">' in form
    assert '<input type="hidden" name="next" value="/tasks/say-t01">' in form
    # the label names the role the transcript page uses for the live run
    assert '<label for="say-say-t01">Tell the builder</label>' in form
    textarea = re.search(r"<textarea\b[^>]*>", form).group(0)
    assert 'id="say-say-t01"' in textarea and 'name="message"' in textarea
    assert 'maxlength="4000"' in textarea and "required" in textarea
    assert ">Send</button>" in form

    # the list holds this run's messages, oldest first, each with its sent time, text and fate
    start = body.index('<ol class="messages"')
    messages = body[start:body.index("</ol>", start)]
    assert messages.startswith('<ol class="messages"')
    assert 'aria-label="Your messages to this run"' in messages
    items = re.findall(r"<li>(.*?)</li>", messages, re.S)
    assert len(items) == 3
    first, second, third = items
    assert re.search(r"<time[^>]*>10:00:00</time>", first)
    assert '<span class="text">the report is due friday</span>' in first
    assert re.search(r'<span class="fate[^"]*">build 1 got it before step 9</span>', first)
    assert re.search(r"<time[^>]*>10:05:00</time>", second)
    assert '<span class="text">check the failing test first</span>' in second
    assert '<span class="fate is-waiting">waiting for the next model call</span>' in second
    assert re.search(r"<time[^>]*>10:07:00</time>", third)
    assert '<span class="text">and answer the question</span>' in third
    assert re.search(r'<span class="fate[^"]*">not delivered: the run ended first</span>', third)
    assert "from the earlier claim" not in body

    # a newer live run decides the role word; with no live run the box is addressed to the agent
    review = db.start_run("say-t01", "review", 2)
    _, _, body = _get(app, "/tasks/say-t01")
    assert '<label for="say-say-t01">Tell the reviewer</label>' in body
    db.finish_run(review, "changes requested")
    db.finish_run(run, "committed")
    _, _, body = _get(app, "/tasks/say-t01")
    assert '<label for="say-say-t01">Tell the agent</label>' in body

    # every active status with a live process has the box; with no messages the list is left out
    for state in ("planning", "building", "reviewing", "verifying"):
        db.update("say-t03", status=state)
        db.claim("say-t03", os.getpid())
        _, _, body = _get(app, "/tasks/say-t03")
        assert '<form class="say"' in body
        assert '<label for="say-say-t03">Tell the agent</label>' in body
        assert '<ol class="messages"' not in body

    # a task that isn't running has neither the box nor the list, even with a message waiting
    for state in ("queued", "failed", "merged", "abandoned"):
        db.update("say-t03", status=state)
        _, _, body = _get(app, "/tasks/say-t03")
        assert '<form class="say"' not in body and '<ol class="messages"' not in body
    db.update("say-t02", status="building")
    db.claim("say-t02", _dead_pid())
    db.add_message("say-t02", "are you still there?")
    _, _, body = _get(app, "/tasks/say-t02")
    assert '<form class="say"' not in body and '<ol class="messages"' not in body
    assert "are you still there?" not in body
    db.close()


def test_the_message_box_runs_factory_say_as_a_job(home, repo):
    db = _board(home, [_contract("send-t01")])
    db.update("send-t01", status="building")
    db.claim("send-t01", os.getpid())
    db.close()
    recording = Recording(exit_code=0, output="delivered before the next model call")
    app = App(home, repo, launch=recording)

    message = "don't panic:\nit's only a draft"
    status, headers, _ = _post(app, "say", {"target": "send-t01", "message": message,
                                            "next": "/tasks/send-t01"})
    assert status == 303
    assert headers["Location"] == "/tasks/send-t01?job=000001"
    directory = home / "web" / "jobs" / "000001"
    record = json.loads((directory / "job.json").read_text())
    # factory say runs as a quick job, the message one argument, never through a shell
    assert record["argv"] == [sys.executable, "-m", "factory.cli", "say", "send-t01", message]
    assert record["kind"] == "quick" and record["target"] == "send-t01"
    assert record["root"] == str(repo)
    # the displayed command shell-quotes the message
    assert record["command"] == f"factory say send-t01 {shlex.quote(message)}"
    assert recording.calls == [([sys.executable, "-m", "factory.web.jobs", str(directory)], repo)]
    # the redirect lands on the task page with the job's notice
    _, _, task = _get(app, "/tasks/send-t01?job=000001")
    assert '<div class="notice notice-ok" role="status">' in task
    assert '<a href="/activity#job-000001">View job</a>' in task
    assert html.escape(record["notice"] or f"Done: {record['command']}", quote=True) in task

    # a long message is clipped to 80 characters in the displayed command only
    long = "hold the release: " + "please " * 30
    status, headers, _ = _post(app, "say", {"target": "send-t01", "message": long,
                                            "next": "/tasks/send-t01"})
    assert status == 303 and headers["Location"] == "/tasks/send-t01?job=000002"
    record = json.loads((home / "web" / "jobs" / "000002" / "job.json").read_text())
    assert record["argv"][-1] == long
    assert record["command"] == f"factory say send-t01 {shlex.quote(long[:80])}"


def test_say_is_refused_for_a_task_that_isnt_running_or_a_bad_message(home, repo):
    db = _board(home, [_contract("ref-t01"), _contract("ref-t02"), _contract("ref-t03")])
    db.update("ref-t01", status="building")
    db.claim("ref-t01", os.getpid())            # running: the boundary case posts below
    db.update("ref-t02", status="building")
    db.claim("ref-t02", _dead_pid())            # an active status, but the process is gone
    db.update("ref-t03", status="queued")
    db.close()
    recording = Recording()
    app = App(home, repo, launch=recording)

    # the say action sits behind the same checks as every other action
    fields = {"target": "ref-t01", "message": "hi", "next": "/tasks/ref-t01"}
    assert _post(app, "say", {**fields, "token": "wrong"})[0] == 403
    assert _post(app, "say", fields, headers={"Origin": "http://evil.example"})[0] == 403
    assert _post(app, "say", fields, headers={"Host": "evil.example:8765"})[0] == 403
    assert _post(app, "say", fields, headers={"Content-Type": "text/plain"})[0] == 415
    oversized = urlencode({**fields, "token": app.token, "padding": "x" * (17 * 1024)}).encode()
    assert _post(app, "say", body=oversized)[0] == 413

    # a task that isn't running is refused with the reason and a way back
    for task_id in ("ref-t02", "ref-t03"):
        status, _, body = _post(app, "say", {"target": task_id, "message": "a good message",
                                             "next": f"/tasks/{task_id}"})
        assert status == 409
        assert "isn&#x27;t running" in body
        assert f'href="/tasks/{task_id}"' in body and f"Back to {task_id}" in body

    # an empty or oversized message is refused too, with the reason and a way back
    for bad in ("", "   \n\t  "):
        status, _, body = _post(app, "say", {"target": "ref-t01", "message": bad,
                                             "next": "/tasks/ref-t01"})
        assert status == 400
        assert "the message is empty" in body
        assert 'href="/tasks/ref-t01"' in body
    status, _, body = _post(app, "say", {"target": "ref-t01", "message": "x" * 4001,
                                         "next": "/tasks/ref-t01"})
    assert status == 400
    assert re.search(r"4,?001 characters", body) and "4,000" in body
    assert 'href="/tasks/ref-t01"' in body

    # the form needs both a target and a message
    assert _post(app, "say", {"target": "ref-t01"})[0] == 400
    assert _post(app, "say", {"message": "hi"})[0] == 400
    assert recording.calls == []
    assert not (home / "web" / "jobs").exists()

    # 4,000 characters after stripping is the boundary that still sends
    status, headers, _ = _post(app, "say", {"target": "ref-t01", "message": "y" * 4000,
                                            "next": "/tasks/ref-t01"})
    assert status == 303 and headers["Location"] == "/tasks/ref-t01?job=000001"
    record = json.loads((home / "web" / "jobs" / "000001" / "job.json").read_text())
    assert record["argv"][-1] == "y" * 4000 and len(record["argv"]) == 6


def test_the_transcript_shows_what_you_said_where_it_arrived(home, repo):
    db = _board(home, [_contract("said-t01")])
    run = db.start_run("said-t01", "build", 1)
    events = [
        _system(0, "prompt"),
        _human(0.5, "task"),
        {"type": "said", "at": _at(20), "text": "focus on the failing test first",
         "sent_at": "2026-01-01T04:05:06+00:00", "before_step": 1},
        _ai(1, 21, "On it.", [("read_file", {"path": "factory/web/views.py"})]),
        _tool(22, "read_file", "source"),
        {"type": "said", "at": _at(30), "text": "don't ship it yet",
         "sent_at": "2026-01-01T05:06:07+00:00", "before_step": 2},
        _ai(2, 31, "Holding.", [("run", {"command": "uv run pytest -q"})]),
        _tool(32, "run", "1 failed"),
        _ai(3, 40, "Fixed."),
    ]
    _write_transcript(db, home, "said-t01", run, events)
    db.finish_run(run, "committed")
    db.close()

    status, _, body = _get(App(home, repo), f"/tasks/said-t01/runs/{run}")
    assert status == 200
    # each said event is its own block, woven in before the step it arrived before
    assert re.findall(r'<div class="step-n">(You said|Step \d+)</div>', body) == [
        "You said", "Step 1", "You said", "Step 2", "Step 3"]

    said_blocks = re.findall(r'<div class="step said">.*?(?=<div class="step")', body, re.S)
    assert len(said_blocks) == 2
    first, second = said_blocks
    assert '<div class="step-n">You said</div>' in first
    assert re.search(r'<div class="step-facts">before step 1<br><time[^>]*>00:00:20</time></div>', first)
    assert '<p class="says">focus on the failing test first</p>' in first
    assert '<p class="said-via">Sent at 04:05:06 with factory say said-t01.</p>' in first
    assert re.search(r'<div class="step-facts">before step 2<br><time[^>]*>00:00:30</time></div>', second)
    assert '<p class="says">don&#x27;t ship it yet</p>' in second
    assert '<p class="said-via">Sent at 05:06:07 with factory say said-t01.</p>' in second


def test_messages_are_escaped_on_every_page(home, repo):
    payload = '<script>alert("pwned")</script> & <b>bold</b>'
    db = _board(home, [_contract("esc-t01")])
    db.update("esc-t01", status="building")
    db.claim("esc-t01", os.getpid())
    db.add_message("esc-t01", payload)
    run = db.start_run("esc-t01", "build", 1)
    events = [
        _system(0, "prompt"),
        _human(0.5, "task"),
        {"type": "said", "at": _at(2), "text": payload,
         "sent_at": "2026-01-01T00:01:02+00:00", "before_step": 1},
        _ai(1, 3, "Done."),
    ]
    _write_transcript(db, home, "esc-t01", run, events)
    db.finish_run(run, "committed")
    db.close()
    recording = Recording(exit_code=0, output="delivered")
    app = App(home, repo, launch=recording)
    escaped = html.escape(payload, quote=True)

    # the task page shows the message as text
    _, _, task = _get(app, "/tasks/esc-t01")
    assert escaped in task
    assert "<script>alert" not in task and "<b>bold</b>" not in task
    # so does the transcript page
    _, _, trace = _get(app, f"/tasks/esc-t01/runs/{run}")
    assert escaped in trace
    assert "<script>alert" not in trace and "<b>bold</b>" not in trace
    # and the activity page shows the say job's command, which holds the message
    status, _, _ = _post(app, "say", {"target": "esc-t01", "message": payload,
                                      "next": "/tasks/esc-t01"})
    assert status == 303
    _, _, activity = _get(app, "/activity")
    assert "&lt;script&gt;alert" in activity and "&lt;b&gt;bold" in activity
    assert "<script>alert" not in activity and "<b>bold</b>" not in activity


def test_app_js_keeps_each_textareas_text_across_a_refresh(home, repo):
    """The task page refreshes every 2 seconds, replacing its nodes: a draft in the say box
    survives that only when the refresh's snapshot records each textarea's text by its id and
    its restore writes the drafts back, including once focus has left the box."""
    _, _, js = _get(App(home, repo), "/static/app.js")
    assert "textarea[id]" in js               # every id-bearing textarea is picked up
    assert re.search(r"\.value\b", js)         # the draft's text is taken from the textarea
    assert re.search(r"\.value\s*=", js)       # ... and written back into the new page's box
