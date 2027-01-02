"""polish-t06: the new stylesheet and page frame on factory web's small pages.

docs/plans/polish.md#web and #moving-one-page-at-a-time move /activity, /confirm and the error
pages to the new frame, which links /static/style.css. Their header carries the project's name,
Board, Plans, a light each for the worker and — with land: configured — landing, today's spend,
and the ••• menu with Load plans, Check GitHub, Commands you ran and, when one is open, the
promotion pull request; Load plans and Check GitHub return to the page they were pressed on.
A light's words say its state, so it doesn't depend on colour. Stopping a task returns to that
task's page with a notice, and stopping a plan returns to the Board. Every page moved so far
links style.css, uses only classes it defines, and has no style attribute: the content security
policy blocks those. The Plans list, a plan page and their error pages join the moved pages here.
The transcript, thoughts and run pages keep their current markup and app.css until their own tasks
move them.
"""

import datetime as dt
import html
import json
import os
import re
from html.parser import HTMLParser

import pytest

from factory.db import open_db
from factory.web.server import App

from test_web import Recording, _board, _contract, _dead_pid, _get, _post
from test_web_land import LAND_CONFIG, _cache, _instance, _now


@pytest.fixture
def land_repo(repo):
    """The demo repo with land: configured, as the landing light and the promotion need it."""
    (repo / ".factory/config.yaml").write_text(LAND_CONFIG)
    return repo


def _iso(seconds):
    """A timestamp as the worker writes them: UTC, to the second."""
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=seconds)).isoformat(
        timespec="seconds")


def _worker(home, pid, budget=100.0):
    """The worker.json the board worker keeps, as tests/test_board.py writes it."""
    (home / "worker.json").write_text(json.dumps({
        "pid": pid, "started_at": _iso(-4200), "budget": budget, "plans": [],
        "state": "waiting", "detail": "3 PRs wait for a merge", "updated_at": _iso(-90)}) + "\n")


class _Markup(HTMLParser):
    """Every class a page uses, and how many style attributes it carries."""

    def __init__(self):
        super().__init__()
        self.classes = set()
        self.style_attributes = 0

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        for name in (values.get("class") or "").split():
            self.classes.add(name)
        if "style" in values:
            self.style_attributes += 1


def test_style_css_is_served(home, repo):
    """The plan ships style.css; polish-t06 starts serving it."""
    _board(home).close()
    status, headers, css = _get(App(home, repo), "/static/style.css")
    assert status == 200
    assert headers["Content-Type"].startswith("text/css")
    assert css.strip()        # the stylesheet itself, not a stub


def test_every_moved_page_links_style_css_and_uses_only_classes_it_defines(home, repo):
    """Every page moved to the new frame so far: Commands you ran, both confirmations and the
    error pages — /activity with a job's notice on it too. The Plans list, its search, a plan page
    and an unknown plan are included. Each links style.css instead of app.css, uses no style
    attribute, and every class it uses is defined in the stylesheet."""
    db = _board(home, [_contract("look-t01"), _contract("look-t02"), _contract("look-t03")])
    db.update("look-t01", status="building")
    db.claim("look-t01", os.getpid())
    db.update("look-t02", status="merged")
    db.update("look-t03", status="building")
    db.claim("look-t03", os.getpid())
    db.close()
    (home / "worktrees" / "look-t02").mkdir(parents=True)
    app = App(home, repo, launch=Recording(exit_code=0, output="synced 2 tasks\n"))

    responses = []
    for path, expected in (
        ("/", 200),
        ("/?job=000001", 200),
        ("/activity", 200),
        ("/plans", 200),
        ("/plans?q=look", 200),
        ("/plans/demo", 200),
        ("/plans/look-t01", 404),
        ("/confirm?action=stop&target=look-t01", 200),
        ("/confirm?action=clean&target=look-t02", 200),
        ("/nope", 404),
        ("/tasks/missing-t01", 404),
        ("/confirm?action=nonsense&target=look-t01", 404)):
        status, _, body = _get(app, path)
        assert status == expected
        responses.append(body)
    # a refused action, a wrong method and a request from another host are error pages too
    for response in (_post(app, "abandon", {"target": "look-t02"}),      # merged: 409
                     _get(app, method="POST"),                           # 405
                     _get(app, headers={"Host": "evil.example"})):       # 403
        responses.append(response[2])
    # and so is /activity with the notice a finished job leaves on it
    status, headers, _ = _post(app, "sync", {"next": "/activity"})
    assert status == 303
    status, _, body = _get(app, headers["Location"])
    assert status == 200
    responses.append(body)

    _, _, css = _get(app, "/static/style.css")
    defined = set(re.findall(r"\.([A-Za-z_][-\w]*)", css))
    for body in responses:
        assert '<link rel="stylesheet" href="/static/style.css">' in body
        assert "app.css" not in body
        parser = _Markup()
        parser.feed(body)
        assert parser.style_attributes == 0
        undefined = parser.classes - defined
        assert not undefined, f"style.css defines none of: {sorted(undefined)}"


def test_the_moved_pages_wear_the_new_header_with_its_lights_and_menu(home, repo):
    db = _board(home, [_contract("frame-t01")])
    db.update("frame-t01", status="building")
    db.claim("frame-t01", os.getpid())
    db.close()
    _worker(home, os.getpid())     # the worker light and the day's budget
    app = App(home, repo)

    for path in ("/activity", "/confirm?action=stop&target=frame-t01"):
        status, _, body = _get(app, path)
        assert status == 200
        assert '<a class="brand" href="/">demo</a>' in body
        assert '<nav class="nav" aria-label="Pages"><a href="/">Board</a><a href="/plans">Plans</a></nav>' in body
        assert '<div class="lights">' in body
        assert '<i class="light"></i>Worker running' in body
        assert re.search(r'<span title="[^"]*">\$[\d.]+ of \$[\d.]+ today</span>', body)
        # the ••• menu, in place of the old header's buttons and Live dot
        assert 'class="top-end"' not in body and "live-dot" not in body
        menu = re.search(r'<details class="menu" id="menu">.*?</details>', body, re.S)
        assert menu and '<summary aria-label="More">•••</summary>' in menu.group(0)
        assert '<a class="item" href="/activity">Commands you ran</a>' in menu.group(0)
        assert "Open promotion" not in menu.group(0)
        # app.js refreshes these pages too
        assert 'src="/static/app.js"' in body


def test_load_plans_and_check_github_return_to_the_page_they_are_pressed_on(home, repo):
    db = _board(home, [_contract("menu-t01")])
    db.update("menu-t01", status="building")
    db.claim("menu-t01", os.getpid())
    db.close()
    app = App(home, repo, launch=Recording(exit_code=0, output="ok"))

    for path in ("/activity", "/confirm?action=stop&target=menu-t01"):
        _, _, body = _get(app, path)
        for action, label, command in (("sync", "Load plans", "factory sync"),
                                       ("status", "Check GitHub", "factory status --refresh")):
            form = re.search(rf'<form method="post" action="/actions/{action}">(.*?)</form>',
                             body, re.S)
            assert form, f"{path} has no {label} form"
            assert f'<button class="item" title="{command}">{label}</button>' in form.group(1)
            assert f'name="token" value="{app.token}"' in form.group(1)
            # the page they were pressed on, query and all, so the job's notice comes back to it
            next_ = re.search(r'name="next" value="([^"]*)"', form.group(1))
            assert next_ and html.unescape(next_.group(1)) == path

    status, headers, _ = _post(app, "sync", {"next": "/confirm?action=stop&target=menu-t01"})
    assert status == 303
    assert headers["Location"] == "/confirm?action=stop&target=menu-t01&job=000001"


def test_a_lights_words_say_its_state(home, repo):
    """Worker running, Worker off, Worker stopped working: the words carry the state, not the
    colour. Without land: configured there is no landing light at all."""
    _board(home).close()
    app = App(home, repo)

    _, _, body = _get(app, "/activity")
    assert '<i class="light off"></i>Worker off' in body
    assert "Landing off" not in body and "Landing on" not in body

    _worker(home, os.getpid())
    _, _, body = _get(app, "/activity")
    assert '<i class="light"></i>Worker running' in body

    _worker(home, _dead_pid())
    _, _, body = _get(app, "/activity")
    assert '<i class="light bad"></i>Worker stopped working' in body


def test_the_landing_light_says_its_state_and_the_menu_opens_the_promotion(home, land_repo):
    db = _board(home, [_contract("light-t01")])
    db.close()
    app = App(home, land_repo)

    _, _, body = _get(app, "/activity")
    assert '<i class="light off"></i>Landing off' in body
    assert "Open promotion" not in body

    db = open_db(home)
    _cache(db, instances={"devbox": _instance("devbox", "devbox")})
    db.close()
    _, _, body = _get(app, "/activity")
    assert '<i class="light"></i>Landing on' in body
    assert "Open promotion" not in body          # no promotion pull request is open

    db = open_db(home)
    _cache(db, instances={"devbox": _instance("devbox", "devbox", checked=-2700,
                                              stopped_at=_now(-2700),
                                              stop_reason="PipelineError: git worktree add failed")})
    db.close()
    _, _, body = _get(app, "/activity")
    assert '<i class="light bad"></i>Landing stopped' in body

    db = open_db(home)
    _cache(db, instances={"devbox": _instance("devbox", "devbox",
                                              promotion_url="https://github.test/pr/138",
                                              promotion_tasks=1)})
    db.close()
    _, _, body = _get(app, "/activity")
    assert ('<a class="item" href="https://github.test/pr/138">Open promotion #138</a>'
            in body)


def test_stopping_a_task_returns_to_its_page_and_stopping_a_plan_to_the_board(home, repo):
    db = _board(home, [_contract("halt-t01")])
    db.update("halt-t01", status="building")
    db.claim("halt-t01", os.getpid())
    db.close()
    app = App(home, repo, launch=Recording(pid=os.getpid()))

    status, headers, _ = _post(app, "stop", {"target": "halt-t01"})
    assert status == 303
    assert re.fullmatch(r"/tasks/halt-t01\?job=\d{6}", headers["Location"])
    _, _, task = _get(app, headers["Location"])
    assert '<div class="notice' in task
    assert "factory stop halt-t01" in task

    status, headers, _ = _post(app, "stop", {"target": "demo"})
    assert status == 303
    assert re.fullmatch(r"/\?job=\d{6}", headers["Location"])


def test_a_notice_on_a_moved_page_shows_the_command(home, repo):
    """A notice comes first in main: what happened in words, then "Show the command", which
    links to the job's entry in Commands you ran."""
    _board(home, [_contract("note-t01")]).close()
    app = App(home, repo, launch=Recording(exit_code=0, output="first\nsynced 1 task\n"))

    status, headers, _ = _post(app, "sync", {"next": "/activity"})
    assert status == 303 and headers["Location"] == "/activity?job=000001"
    _, _, body = _get(app, headers["Location"])
    # the notice comes first in main, ahead of the page's head
    assert re.search(r'<main class="wrap"[^>]*>\s*<div class="notice" role="status">', body)
    notice = re.search(r'<div class="notice" role="status">(.*?)</div>', body, re.S)
    assert notice
    assert '<i class="mark' in notice.group(1)     # a mark that says what came of it
    assert "<span>" in notice.group(1)              # ... and its words
    assert '<a href="/activity#job-000001">Show the command</a>' in notice.group(1)


def test_app_js_refreshes_the_lights_and_the_title_and_shuts_the_menu(home, repo):
    """app.js serves both frames: on each refresh it also replaces the header's lights and the
    document's title from the fetched page, and an open ••• menu closes on Escape or a click
    outside it."""
    _, _, js = _get(App(home, repo), "/static/app.js")
    assert ".live-dot" in js            # the old frame's dot is still kept up to date
    assert ".lights" in js               # ... and the new frame's lights are replaced on refresh
    assert re.search(r"document\.title\s*=", js)   # the title comes from the fetched page
    assert "keydown" in js and "Escape" in js      # an open menu closes on Escape
    assert re.search(r'addEventListener\("(click|pointerdown|mousedown)"', js)  # ... or a click outside
    assert "details[id]" in js           # menus and folds with an id keep their open state
