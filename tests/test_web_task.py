"""polish-t08: the task page follows its failed and running mockups."""
import datetime as dt
import json
import os
import re

import pytest

from factory.log import log_path
from factory.web.server import App
from test_web import (Recording, _board, _contract, _dead_pid, _get, _post,
                      open_db)
from test_web_land import H1, H2, LAND_CONFIG, _cache, _instance, _record


@pytest.fixture
def land_repo(repo):
    (repo / ".factory/config.yaml").write_text("name: demo\n" + LAND_CONFIG)
    return repo


def _section(body, class_="do"):
    match = re.search(rf'<section class="{class_}"[^>]*>(.*?)</section>', body, re.S)
    return match.group(1) if match else ""


def _live_claim(db, task_id, host="devbox"):
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    db.claim(task_id, os.getpid())
    db.update(task_id, claim=json.dumps({
        "board": "demo", "host": host, "kind": "build", "since": now, "heartbeat": now,
    }))


def test_the_heading_and_title_name_the_task_and_its_state_in_words(home, land_repo, repo):
    ids = ["dep-t00", "ready-t01", "waiting-t02", "claimed-t03", "building-t04", "testing-t05",
           "gone-t06", "failed-t07", "conflict-t08", "ci-t09", "review-t10", "pr-review-t11",
           "pr-you-t12", "pr-waits-t13", "merged-t14", "hold-t15"]
    db = _board(home, [_contract(task, depends=["dep-t00"] if task in ("waiting-t02", "claimed-t03") else [])
                       for task in ids])
    _live_claim(db, "claimed-t03")
    for task, status in (("building-t04", "building"), ("testing-t05", "building")):
        db.update(task, status=status)
        db.claim(task, os.getpid())
    db.start_run("building-t04", "build", 2)
    db.update("building-t04", progress="build#2 step 3/10")
    db.start_run("testing-t05", "test", 1)
    db.update("gone-t06", status="building")
    db.claim("gone-t06", _dead_pid())
    for task, status in (("failed-t07", "failed"), ("conflict-t08", "conflict"),
                         ("ci-t09", "ci_failed"), ("review-t10", "changes_requested"),
                         ("merged-t14", "merged"), ("hold-t15", "abandoned")):
        db.update(task, status=status)
    for task, sha, number in (("pr-review-t11", H1, 41), ("pr-you-t12", H2, 42),
                              ("pr-waits-t13", "3" * 40, 43)):
        db.update(task, status="pr_open", candidate_sha=sha,
                  pr_url=f"https://github.test/pr/{number}")
    db.close()
    records = [
        ("pr-review-t11", _record("pr-review-t11", H1, "you", "review", logins="alice",
                                  pr_url="https://github.test/pr/41")),
        ("pr-you-t12", _record("pr-you-t12", H2, "you", "risk_high",
                               pr_url="https://github.test/pr/42")),
        ("pr-waits-t13", _record("pr-waits-t13", "3" * 40, "waits", reason="CI is running.")),
    ]
    db = open_db(home)
    _cache(db, tasks=records, instances={"devbox": _instance("demo", "devbox")})
    db.close()
    app = App(home, land_repo)
    expected = {
        "ready-t01": "is ready to run", "waiting-t02": "is waiting for dep-t00",
        "claimed-t03": "is running on devbox", "building-t04": "is building",
        "testing-t05": "is writing tests", "gone-t06": "stopped working",
        "failed-t07": "failed", "conflict-t08": "has conflicts", "ci-t09": "fails CI",
        "review-t10": "has a review to address", "pr-review-t11": "needs your review",
        "pr-you-t12": "needs you", "pr-waits-t13": "is waiting to land",
        "merged-t14": "is merged", "hold-t15": "is on hold",
    }
    for task, words in expected.items():
        body = _get(app, f"/tasks/{task}")[2]
        assert f"<h1>{task} {words}.</h1>" in body
        assert f"<title>{task} {words} · demo</title>" in body

    # A pr_open task without land: has no record and is simply waiting to land.
    (repo / ".factory/config.yaml").write_text("name: demo\nplans: []\n")
    body = _get(App(home, repo), "/tasks/pr-review-t11")[2]
    assert "<h1>pr-review-t11 is waiting to land.</h1>" in body


def test_the_panel_has_the_next_step_the_main_action_and_the_reason(home, land_repo):
    ids = ["failed-t01", "conflict-t02", "ci-t03", "changes-t04", "gone-t05", "ready-t06",
           "hold-t07", "pr-t08", "merged-t09", "dep-t10", "waiting-t11", "claimed-t12"]
    db = _board(home, [_contract(task, depends=["dep-t10"] if task in ("waiting-t11", "claimed-t12") else [])
                       for task in ids])
    db.update("failed-t01", status="failed", note="unit tests failed\nThe whole recorded reason")
    for task, status in (("conflict-t02", "conflict"), ("ci-t03", "ci_failed"),
                         ("changes-t04", "changes_requested"), ("hold-t07", "abandoned"),
                         ("merged-t09", "merged")):
        db.update(task, status=status)
    db.update("gone-t05", status="building")
    db.claim("gone-t05", _dead_pid())
    db.update("pr-t08", status="pr_open", pr_url="https://github.test/pr/48")
    _live_claim(db, "claimed-t12")
    db.close()
    app = App(home, land_repo)
    failed = _get(app, "/tasks/failed-t01")[2]
    panel = _section(failed)
    assert "Read why it failed, then run it again. A new run starts a fresh build." in panel
    assert ('<a class="btn btn-main" href="/run?task=failed-t01" '
            'title="factory run failed-t01">Run again</a>') in panel
    assert '<pre class="output">unit tests failed\nThe whole recorded reason</pre>' in panel
    for task in ("conflict-t02", "ci-t03", "changes-t04"):
        panel = _section(_get(app, f"/tasks/{task}")[2])
        assert "Run again" in panel and '<pre class="output">' not in panel
    assert 'action="/actions/status"' in _section(_get(app, "/tasks/gone-t05")[2])
    ready = _get(app, "/tasks/ready-t06")[2]
    assert '<a class="btn btn-main" href="/run?task=ready-t06" title="factory run ready-t06">Run</a>' in ready
    assert '<section class="do"' not in ready
    assert 'action="/actions/requeue"' in _section(_get(app, "/tasks/hold-t07")[2])
    pr = _section(_get(app, "/tasks/pr-t08")[2])
    assert "Every gate passed. Merging is your approval." in pr and ">Open #48</a>" in pr
    for task in ("merged-t09", "waiting-t11", "claimed-t12"):
        assert '<section class="do"' not in _get(app, f"/tasks/{task}")[2]


def test_the_menu_keeps_put_on_hold_open_pull_request_and_remove_worktree(home, land_repo):
    db = _board(home, [_contract("menu-t01"), _contract("record-t02")])
    db.update("menu-t01", status="failed", pr_url="https://github.test/pr/51")
    db.update("record-t02", status="pr_open", candidate_sha=H1,
              pr_url="https://github.test/pr/52")
    db.close()
    (home / "worktrees/menu-t01").mkdir(parents=True)
    record = _record("record-t02", H1, "you", "review", logins="alice", pr_url="https://github.test/pr/52",
                     next_step="Run `factory run record-t02` again.")
    db = open_db(home)
    _cache(db, tasks=[("record-t02", record)])
    db.close()
    app = App(home, land_repo)
    body = _get(app, "/tasks/menu-t01")[2]
    menu = re.search(r'<details class="menu" id="do-more">(.*?)</details>', body, re.S).group(1)
    assert 'action="/actions/abandon"' in menu and "Put on hold" in menu
    assert f'name="token" value="{app.token}"' in menu
    assert 'name="next" value="/tasks/menu-t01"' in menu
    assert '<a class="item" href="https://github.test/pr/51">Open pull request #51</a>' in menu
    assert "Remove worktree" in menu and "factory clean menu-t01" in menu
    record_menu = re.search(r'<details class="menu" id="do-more">(.*?)</details>',
                            _get(app, "/tasks/record-t02")[2], re.S).group(1)
    assert '<a class="item" href="/run?task=record-t02" title="factory run record-t02">Run again</a>' in record_menu


def test_a_running_task_shows_its_progress_the_box_and_this_runs_messages(home, repo):
    db = _board(home, [_contract("run-t01"), _contract("quiet-t02")])
    db.update("run-t01", status="building")
    db.claim("run-t01", os.getpid())
    db.update("run-t01", started_at="2026-01-01T09:00:00+00:00")
    db.add_message("run-t01", "from the earlier claim")
    db.claim("run-t01", os.getpid())
    run = db.start_run("run-t01", "build", 1)
    db.update("run-t01", progress="build#1 step 3/10")
    db.add_message("run-t01", "the report is due friday")
    db.deliver_messages("run-t01", run, 9)
    db.add_message("run-t01", "check the failing test first")
    dropped = db.add_message("run-t01", "and answer the question")
    db.conn.execute("UPDATE messages SET dropped_at='2026-01-01T10:07:00+00:00' WHERE id=?", (dropped,))
    for text, when in (("the report is due friday", "2026-01-01T10:00:00+00:00"),
                       ("check the failing test first", "2026-01-01T10:05:00+00:00"),
                       ("and answer the question", "2026-01-01T10:07:00+00:00")):
        db.conn.execute("UPDATE messages SET sent_at=? WHERE task_id='run-t01' AND text=?", (when, text))
    db.update("quiet-t02", status="building")
    db.claim("quiet-t02", os.getpid())
    db.start_run("quiet-t02", "build", 1)
    db.conn.commit()
    db.close()
    app = App(home, repo)
    body = _get(app, "/tasks/run-t01")[2]
    panel = _section(body)
    assert 'aria-label="Now"' in body
    assert re.search(r'<div class="stage"><span>Building</span><span>3 of 10 steps, .*?</span>'
                     r'<progress class="meter" value="3" max="10" aria-label="3 of 10 steps">', panel)
    assert '<form class="say" method="post" action="/actions/say">' in panel
    for field in ('name="token"', 'name="target" value="run-t01"',
                  'name="next" value="/tasks/run-t01"'):
        assert field in panel
    assert '<textarea id="say-run-t01" name="message" maxlength="4000" required></textarea>' in panel
    acts = re.search(r'<div class="acts">(.*?)</div>', panel, re.S).group(1)
    assert acts.index(">Send</button>") < acts.index(">Stop</a>")
    assert 'title="factory say run-t01 MESSAGE"' in acts
    assert "from the earlier claim" not in panel
    assert "The builder read it before step 9" in panel
    assert '<span class="fate waiting">Waiting for the next step</span>' in panel
    assert '<span class="fate">Not delivered: the run ended first</span>' in panel
    quiet = _section(_get(app, "/tasks/quiet-t02")[2])
    assert '<ol class="messages"' not in quiet


def test_runs_are_grouped_by_build_newest_first_in_the_order_they_ran(home, repo, tmp_path):
    db = _board(home, [_contract("builds-t01")])
    now = dt.datetime.now(dt.timezone.utc)

    def run(role, attempt, minutes, outcome=None, step="", report="", model="acme/model-x"):
        run_id = db.start_run("builds-t01", role, attempt, model=model, step=step or None)
        started = (now - dt.timedelta(minutes=minutes)).isoformat()
        ended = None if outcome is None else (now - dt.timedelta(minutes=minutes) + dt.timedelta(seconds=192)).isoformat()
        report = report or ("Recorded report" if outcome is not None else "")
        db.conn.execute("UPDATE runs SET started_at=?, ended_at=?, outcome=?, report=?, cost_usd=? WHERE id=?",
                        (started, ended, outcome, report, 0.12, run_id))
        db.conn.commit()
        return run_id

    plan = run("plan", 0, 40, "pass")
    build1 = run("build", 1, 39, "committed")
    tests = run("test", 1, 38, "committed")
    review = run("review", 1, 37, "pass")
    opened = run("pr", 1, 36, "opened", report="https://github.test/pr/61")
    land = run("land", 2, 15, "pass", step="gates")
    build2 = run("build", 2, 14, "committed (step limit)")
    gates = run("verify", 2, 13, "fail", step="gates",
                report="| unit_tests | FAILED | tests/test_example.py |\n")
    live = run("build", 3, 0, None)
    transcript = tmp_path / "build2.jsonl"
    transcript.write_text("{}\n")
    db.conn.execute("UPDATE runs SET transcript=? WHERE id=?", (str(transcript), build2))
    db.conn.commit()
    db.close()
    body = _get(App(home, repo), "/tasks/builds-t01")[2]
    headings = re.findall(r'<div class="attempt"><h3>(.*?)</h3>', body)
    assert headings[0] == "Build 3, now"
    assert headings[1].startswith("Build 2, ") and headings[2].startswith("Build 1, ")
    assert len(headings) == 3
    attempts = re.findall(r'<div class="attempt">(.*?)(?=<div class="attempt">|</section>)', body, re.S)
    ids = [[int(value) for value in re.findall(r'<details class="run" id="run-(\d+)"', group)]
           for group in attempts]
    assert ids == [[], [land, build2, gates], [plan, build1, tests, review, opened]]
    assert body.index('<i class="dot live"></i><b>Build</b>') < body.index("Committed, at its step limit")
    assert body.index("Committed, at its step limit") < body.index("Unit tests failed")
    assert body.index("Unit tests failed") < body.index("Opened #61")
    assert "Wrote the tests" in body and "Committed, at its step limit" in body
    assert "Unit tests failed" in body
    assert '<span class="soft model" title="acme/model-x">model-x</span>' in body
    assert '<span class="num">3m</span>' in body and '<span class="num cost">$0.12</span>' in body
    assert f'<a href="/tasks/builds-t01/runs/{build2}">Read the transcript</a>' in body
    assert '<pre class="output">| unit_tests | FAILED | tests/test_example.py |' in body
    assert '<div class="run"><div class="line"><i class="dot live"></i><b>Build</b>' in body
    assert f'id="run-{live}"' not in body


def test_only_the_newest_failed_run_starts_open(home, repo):
    db = _board(home, [_contract("open-t01")])
    old = db.start_run("open-t01", "build", 1)
    db.finish_run(old, "fail", "old report")
    new = db.start_run("open-t01", "build", 2)
    db.finish_run(new, "fail", "new report")
    live = db.start_run("open-t01", "build", 3, model="acme/live")
    db.conn.execute("UPDATE runs SET report='live report' WHERE id=?", (live,))
    db.conn.commit()
    db.close()
    body = _get(App(home, repo), "/tasks/open-t01")[2]
    assert len(re.findall(r'<details class="run"[^>]* open>', body)) == 1
    assert f'<details class="run" id="run-{new}" open>' in body
    assert f'<details class="run" id="run-{old}">' in body
    assert f'<details class="run" id="run-{live}">' in body


def test_the_contract_waits_for_needed_by_and_log_are_folded_with_a_summary(home, land_repo):
    contract = """- id: folds-t01
  goal: "Fold the reference"
  spec_refs: ["docs/plans/polish.md#the-task-page", "docs/design/webui/task.html"]
  depends_on: ["done-t01"]
  non_goals: ["Other pages"]
  acceptance: ["Read `factory show x` & stay <safe>", "Two", "Three"]
  verification: ["uv run pytest -q tests/test_web_task.py", "git diff --check"]
  risk: medium
"""
    db = _board(home, [_contract("done-t01"), contract,
                       _contract("needed-t02", depends=["folds-t01"])])
    db.update("done-t01", status="merged")
    db.update("folds-t01", status="pr_open", candidate_sha=H1,
              pr_url="https://github.test/pr/71")
    db.close()
    record = _record("folds-t01", H1, "you", "review", logins="alice", pr_url="https://github.test/pr/71",
                     next_step="Read `factory show x` before merging.", reason="Reason <unsafe>")
    db = open_db(home)
    _cache(db, tasks=[("folds-t01", record)])
    db.close()
    log = log_path(home, "folds-t01")
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("\n".join(f"line {number}" for number in range(205)))
    (land_repo / "docs/plans").mkdir(parents=True, exist_ok=True)
    (land_repo / "docs/plans/polish.md").write_text("# Polish\n")
    body = _get(App(home, land_repo), "/tasks/folds-t01")[2]
    folds = {id_: summary for id_, _, summary in re.findall(
        r'<details class="fold" id="([^"]+)"><summary><b>(.*?)</b>'
        r'<span class="soft">(.*?)</span></summary>', body, re.S)}
    assert set(folds) == {"contract", "waits-for", "needed-by", "log"}
    assert folds["contract"] == "3 conditions, 1 exclusion, 2 checks"
    assert folds["waits-for"] == "done-t01, merged"
    assert folds["needed-by"] == "needed-t02, ready"
    assert folds["log"].startswith("last line ") and folds["log"].endswith(" ago")
    assert '<a href="/plans/polish#the-task-page">docs/plans/polish.md#the-task-page</a>' in body
    assert '<li><code>uv run pytest -q tests/test_web_task.py</code></li>' in body
    assert 'Read <code>factory show x</code> &amp; stay &lt;safe&gt;' in body
    assert 'Read <code>factory show x</code> before merging.' in body
    assert 'Reason &lt;unsafe&gt;' in body
    assert 'style=' not in body and 'class="mono"' not in body
    assert "line 0\n" not in body and "line 204" in body


def test_each_fold_has_an_id_so_app_js_keeps_its_open_state(home, repo):
    db = _board(home, [_contract("ids-t01")])
    run = db.start_run("ids-t01", "build", 1)
    db.finish_run(run, "fail", "report")
    db.close()
    app = App(home, repo)
    body = _get(app, "/tasks/ids-t01")[2]
    assert re.findall(r'<details class="fold" id="([^"]+)"', body) == [
        "contract", "waits-for", "needed-by", "log",
    ]
    assert f'<details class="run" id="run-{run}" open>' in body
    assert "details[id]" in _get(app, "/static/app.js")[2]


def test_the_task_page_wears_the_new_frame_and_notice(home, repo):
    db = _board(home, [_contract("frame-t01")])
    db.update("frame-t01", status="failed")
    db.close()
    app = App(home, repo, launch=Recording(exit_code=0, output="synced\n"))
    path = "/tasks/frame-t01?from=menu"
    status, headers, _ = _post(app, "sync", {"next": path})
    assert status == 303
    body = _get(app, headers["Location"])[2]
    assert '<link rel="stylesheet" href="/static/style.css">' in body
    assert 'app.css' not in body and '<header class="top">' in body
    assert '<main class="wrap" data-refresh="2">' in body
    main = body.split('<main class="wrap" data-refresh="2">', 1)[1]
    assert main.index('<div class="notice"') < main.index('<div class="head">')
    assert "Show the command" in main
    # The Location adds ?job; both header actions return to that exact path and query.
    return_path = headers["Location"].replace("&", "&amp;")
    assert f'name="next" value="{return_path}"' in body
    assert body.count(f'name="next" value="{return_path}"') == 2
