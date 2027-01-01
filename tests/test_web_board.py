"""The Board page renders the Board model in the shape of its mockups
(docs/design/webui/board.html, docs/design/webui/board-quiet.html, docs/plans/polish.md#web).

The page renders the Board from `board.load`, so these tests load the same model and compare: a
board with a stopped landing, a failed task without a pull request, a record that needs you and an
open pull request finds the entries of needs, running, landing and next in the same order. Its
heading and title say how many things need you (or Nothing needs you.), one line below says what is
running and landing, an error is one sentence with the recorded text behind Show the error, each
plan line has one mark per task with the task's id and state as its title and links to its tasks
when opened, and only open plans are listed. The counts row, the land banner, the worker line, the
Search plans link and the finished group are gone, an empty board says how to load plans, text
from tasks, agents and records is escaped, and Run again, Put on hold, Stop, Check GitHub, Run and
the pull request link stay reachable.
"""

import datetime as dt
import html
import os
import re

import pytest

from factory import board as board_model
from factory.db import open_db
from factory.web.server import App

from test_web import _add, _board, _contract, _dead_pid, _get
from test_web_land import H1, H2, LAND_CONFIG, _cache, _instance, _now, _record
from test_web_look import _worker

# The land's own stop, as board.html records it behind Show the error.
STOP_REASON = "PipelineError: git push failed: fatal: unable to write\nremote: early EOF"


@pytest.fixture
def land_repo(repo):
    """The demo repo with land: configured, as factory land needs it."""
    (repo / ".factory/config.yaml").write_text(LAND_CONFIG)
    return repo


def _state(home, land=False):
    """The Board as board.load builds it: the one model the page renders."""
    db = open_db(home)
    state = board_model.load(db, home, land, dt.datetime.now(dt.timezone.utc))
    db.close()
    return state


def _you(body):
    """The Needs you section: the page's heading says it, so the section has no heading id."""
    match = re.search(r'<section class="block" aria-label="Needs you">(.*?)</section>', body, re.S)
    assert match, "the page has no Needs you section"
    return match.group(1)


def _block(body, label):
    match = re.search(rf'<section class="block" aria-labelledby="{label}">(.*?)</section>',
                      body, re.S)
    assert match, f"the page has no {label} section"
    return match.group(1)


def _ids(section):
    """The tasks a section's rows link, in the order the page shows them."""
    return re.findall(r'<h3><a href="/tasks/[^"]+">([^<]+)</a>', section)


def _row(section, key):
    """One row's markup, from its task's link to the end of its row."""
    start = section.index(f'href="/tasks/{key}"')
    return section[start:section.index("</li>", start)]


def _pr_link(url, text="Open #"):
    """A link to the pull request: Open #N, the action the plan gives a pull request."""
    return re.compile(rf'<a[^>]*href="{re.escape(url)}"[^>]*>{re.escape(text)}')


def _need_marker(need):
    """How a need shows on the page: board-level cases by their title, tasks by their row."""
    return need.title if need.key in ("trunk", "landing") else f'href="/tasks/{need.key}"'


def _busy(home):
    """The board the acceptance test names: a stopped landing, a failed task without a pull
    request, a record that needs you and an open pull request — plus one task running and one
    ready to run."""
    pr_you, pr_landing = "https://github.test/pr/42", "https://github.test/pr/43"
    db = _board(home, [_contract(f"board-t0{n}") for n in range(1, 6)])
    db.update("board-t01", status="failed", note="unit tests failed\nmore detail")
    db.update("board-t02", status="pr_open", pr_url=pr_you, candidate_sha=H1)
    db.update("board-t03", status="pr_open", pr_url=pr_landing, candidate_sha=H2)
    db.update("board-t04", status="queued")
    db.update("board-t05", status="building")
    db.claim("board-t05", os.getpid())
    record = _record("board-t02", H1, "you", "review", pr_url=pr_you, logins="alice")
    waiting = _record("board-t03", H2, "waits", reason="CI is running (2 of 5 checks pending).")
    _cache(db, tasks=[("board-t02", record), ("board-t03", waiting)],
           instances=[("laptop", _instance("laptop", "laptop", checked=-2700,
                                           stopped_at=_now(-2700), stop_reason=STOP_REASON))])
    db.close()
    return pr_you, pr_landing, record, waiting


def test_the_board_renders_board_load_in_the_same_order(home, land_repo):
    pr_you, pr_landing, record, waiting = _busy(home)
    state = _state(home, land=True)
    assert [need.key for need in state.needs] == ["landing", "board-t02", "board-t01"]
    assert [run.id for run in state.running] == ["board-t05"]
    assert [item.id for item in state.landing] == ["board-t03"]
    assert list(state.next) == ["board-t04"]

    status, _, body = _get(App(home, land_repo))
    assert status == 200
    # Needs you: the stopped landing first, then the record that needs you and the failed task,
    # each in board.load's order
    you = _you(body)
    markers = [_need_marker(need) for need in state.needs]
    assert [you.index(marker) for marker in markers] == \
        sorted(you.index(marker) for marker in markers)
    assert _ids(you) == ["board-t02", "board-t01"]
    you_row, failed = _row(you, "board-t02"), _row(you, "board-t01")
    assert record.reason in html.unescape(you_row) and _pr_link(pr_you).search(you_row)
    assert "Unit tests failed" in failed
    # the landing's stop is a need of its own, with its reason in the open
    assert "Landing stopped" in you and state.needs[0].reason in html.unescape(you)
    running = _block(body, "h-run")
    assert _ids(running) == [run.id for run in state.running]
    assert "Goal for board-t05" in running
    land = _block(body, "h-landing")
    assert _ids(land) == [item.id for item in state.landing]
    assert waiting.reason in html.unescape(_row(land, "board-t03"))
    assert _pr_link(pr_landing, "Open").search(_row(land, "board-t03"))
    # ready tasks are the next to run, as chips in board.load's order
    nxt = _block(body, "h-next")
    assert re.findall(r'<a href="/tasks/([^"]+)">', nxt) == list(state.next)


def test_the_heading_and_title_count_what_needs_you_and_the_line_below_running(home, land_repo):
    _busy(home)
    assert len(_state(home, land=True).needs) == 3

    status, _, body = _get(App(home, land_repo))
    assert status == 200
    # the heading and the browser title say how many things need you, and one line below says
    # what is running and landing
    assert "<h1>3 things need you.</h1>" in body
    assert "<title>3 need you · demo</title>" in body
    assert '<p class="sub">1 task is running and 1 pull request is waiting to land.</p>' in body


def test_a_quiet_board_says_nothing_needs_you(home, repo):
    db = _board(home, [_contract("quiet-t01"), _contract("quiet-t02")])
    db.update("quiet-t01", status="building")
    db.claim("quiet-t01", os.getpid())
    db.close()

    status, _, body = _get(App(home, repo))
    assert status == 200
    assert "<h1>Nothing needs you.</h1>" in body
    assert "<title>Nothing needs you · demo</title>" in body
    assert '<p class="sub">1 task is running.</p>' in body
    # nothing needs you: the page's heading says it, so the section is left out
    assert 'aria-label="Needs you"' not in body


def test_an_error_shows_one_sentence_with_the_recorded_text_behind_show_the_error(home, land_repo):
    note = "unit tests failed\nmore detail on the failure"
    db = _board(home, [_contract("err-t01"), _contract("err-t02")])
    db.update("err-t01", status="failed", note=note)
    db.update("err-t02", status="failed", note="just this")
    db.close()
    reason, full = board_model.sentence(note)
    assert reason == "Unit tests failed" and full == note
    short_reason, short_full = board_model.sentence("just this")
    assert short_reason == "Just this" and short_full == ""
    db = open_db(home)
    _cache(db, instances=[("laptop", _instance("laptop", "laptop", checked=-2700,
                                                stopped_at=_now(-2700), stop_reason=STOP_REASON))])
    db.close()

    state = _state(home, land=True)
    assert [need.key for need in state.needs] == ["landing", "err-t01", "err-t02"]
    _, _, body = _get(App(home, land_repo))
    you = _you(body)
    # a need that says more keeps its one sentence in the open and its recorded text behind
    # Show the error, the landing's stop included
    row = _row(you, "err-t01")
    assert reason in html.unescape(row)
    assert '<summary>Show the error</summary>' in row
    assert html.escape(full, quote=True) in row
    assert row.count('<pre class="output">') == 1
    assert "Landing stopped" in you
    assert html.escape(STOP_REASON, quote=True) in you
    # the stopped land's command stays on the row, as the mockup records it
    assert '<span class="cmd"><code>factory land --watch</code>' in you
    # a need that says only one sentence keeps it in the open, with nothing behind it
    short = _row(you, "err-t02")
    assert short_reason in html.unescape(short)
    assert "Show the error" not in short


def test_plan_lines_carry_one_mark_per_task_and_link_to_their_tasks_when_opened(home, repo):
    db = _board(home, [_contract("marks-t01"), _contract("marks-t02"), _contract("marks-t03"),
                       _contract("marks-t04")])
    for task_id in ("marks-t01", "marks-t02", "marks-t03", "marks-t04"):
        db.update(task_id, plan="docs/plans/marks/marks.md")
    _add(db, [_contract("done-t01"), _contract("done-t02")], plan="docs/plans/demo/done.md")
    db.update("marks-t01", status="merged", cost_usd=1.0)
    db.update("marks-t02", status="failed", cost_usd=2.0)
    db.update("marks-t03", status="pr_open", pr_url="https://github.test/pr/45", cost_usd=0.5)
    db.update("marks-t04", status="queued")
    db.update("done-t01", status="merged", cost_usd=0.25)
    db.update("done-t02", status="merged", cost_usd=0.25)
    db.close()

    _, _, body = _get(App(home, repo))
    # only open plans are listed, with a link to the finished ones on Plans
    plans = _block(body, "h-plans")
    assert re.search(r'<h2 id="h-plans">Plans <span>1 open</span>'
                     r'<a href="/plans#finished">1 finished</a></h2>', body)
    assert plans.count("<details id=") == 1 and 'id="plan-marks"' in plans
    assert '<details class="finished"' not in body and ' id="finished"' not in body
    summary = re.search(r'<details id="plan-marks">(.*?)</summary>', body, re.S).group(1)
    assert "<b>marks</b>" in summary
    # one mark per task, with the task's id and state as its title
    assert re.findall(r'<i class="(s-[^"]+)" title="(marks-t\d+): ([^"]+)"', summary) == [
        ("s-merged", "marks-t01", "Merged"), ("s-failed", "marks-t02", "Failed"),
        ("s-pr", "marks-t03", "PR open"), ("s-ready", "marks-t04", "Ready")]
    assert '<span class="strip" role="img" aria-label="1 merged, 1 PR open, 1 failed, 1 ready">' \
        in summary
    assert '<span class="num">1 of 4</span>' in summary
    # the plan links to its tasks when opened, with their goal and cost
    details = re.search(r'<details id="plan-marks">(.*?)</details>', body, re.S).group(1)
    assert re.findall(r'<a href="/tasks/(marks-t\d+)">', details) == [
        "marks-t01", "marks-t02", "marks-t03", "marks-t04"]
    assert ('<li class="task"><i class="mark s-merged"></i>'
            '<a href="/tasks/marks-t01">marks-t01</a>') in details
    assert '<span class="goal" title="Goal for marks-t01">Goal for marks-t01</span>' in details
    assert '<span class="num cost">$1.00</span>' in details
    # a plan a run would start keeps its Run button; its own page is no longer linked from here
    assert re.search(r'<a class="btn btn-quiet go"[^>]*href="/run\?plan=marks">Run</a>', summary)
    assert "factory run marks" in summary
    assert "Read the plan" not in body and "Run plan" not in body


def test_the_counts_row_banner_worker_line_search_link_and_finished_group_are_gone(home, land_repo):
    db = _board(home, [_contract("gone-t01"), _contract("gone-t02", depends=["gone-t01"]),
                       _contract("halt-t01")])
    _add(db, [_contract("away-t01"), _contract("away-t02")], plan="docs/plans/demo/away.md")
    db.update("gone-t01", status="pr_open", pr_url="https://github.test/pr/46", candidate_sha=H1)
    db.update("halt-t01", status="failed")
    db.update("away-t01", status="merged")
    db.update("away-t02", status="merged")
    _cache(db, tasks=[("gone-t01", _record("gone-t01", H1, "waits",
                                            reason="CI is running (3 of 5 checks pending)."))],
           instances=[("laptop", _instance("laptop", "laptop", checked=-2700,
                                           stopped_at=_now(-2700), stop_reason=STOP_REASON))])
    db.close()
    _worker(home, os.getpid())

    state = _state(home, land=True)
    assert [need.key for need in state.needs] == ["landing", "halt-t01"]
    _, _, body = _get(App(home, land_repo))
    # the counts row is gone: the heading and the lights carry the numbers
    assert "<dt>" not in body and "<dd>" not in body
    assert "<h1>2 things need you.</h1>" in body
    # the land banner is gone: the landing light and the needs carry the lands
    for gone in ("land-banner", "land-instance", "land-trunk", "land-promotion", "land-fetched",
                 "land-empty", "no land has shared"):
        assert gone not in body
    assert "land on " not in body
    # the worker line is gone: the worker light carries it
    assert not re.search(r'class="[^"]*worker', body)
    assert '<i class="light"></i>Worker running' in body
    # the Search plans link is gone, and so is the finished group
    assert "Search plans" not in body
    assert 'id="plan-away"' not in body and "One square per task" not in body
    # what is left is what board.load says: the stopped landing, and the open pull request landing
    you = _you(body)
    assert _ids(you) == ["halt-t01"]
    assert "Landing stopped" in you and '<i class="light bad"></i>Landing stopped' in body
    assert _ids(_block(body, "h-landing")) == ["gone-t01"]


def test_an_empty_board_says_how_to_load_plans(home, repo):
    _board(home).close()

    status, _, body = _get(App(home, repo))
    assert status == 200
    assert "<h1>No tasks yet.</h1>" in body
    # the page has one button, Load plans, in the page itself and not only the frame's menu
    button = '<button class="btn" title="factory sync">Load plans</button>'
    assert body.index(button) > body.index('<main class="wrap"')
    # nothing to show: the sections the model leaves empty are left out
    assert 'aria-label="Needs you"' not in body
    assert 'id="h-plans"' not in body


def test_every_action_stays_reachable_from_the_board(home, repo):
    pr = "https://github.test/pr/47"
    db = _board(home, [_contract("act-t01"), _contract("act-t02"), _contract("act-t03"),
                       _contract("act-t04"), _contract("act-t05")])
    db.update("act-t01", status="failed")
    db.update("act-t02", status="building")
    db.claim("act-t02", os.getpid())
    db.update("act-t03", status="building", attempts=1)
    db.claim("act-t03", _dead_pid())
    db.update("act-t04", status="queued")
    db.update("act-t05", status="pr_open", pr_url=pr)
    db.close()

    status, _, body = _get(App(home, repo))
    assert status == 200
    you = _you(body)
    # Run again, on the failed task; Put on hold, on the failed task only
    assert re.search(r'<a class="btn"[^>]*href="/run\?task=act-t01"[^>]*>Run again</a>', you)
    assert "factory run act-t01" in you
    assert "factory abandon act-t01" in you and "Put on hold" in you
    assert "factory abandon act-t05" not in you
    # Stop, on the running task
    assert re.search(r'<a[^>]*href="/confirm\?action=stop&amp;target=act-t02"[^>]*>Stop</a>',
                     _block(body, "h-run"))
    # Check GitHub, on the task whose process is gone
    assert "factory status --refresh" in you and "Check GitHub" in you
    # Run, on the plan a run would start
    assert re.search(r'<a class="btn btn-quiet go"[^>]*href="/run\?plan=demo">Run</a>',
                     _block(body, "h-plans"))
    # and the pull request link
    assert _pr_link(pr).search(you)
    # the frame's menu keeps the quick actions the old header carried
    for label, command in (("Load plans", "factory sync"),
                           ("Check GitHub", "factory status --refresh")):
        assert f'<button class="item" title="{command}">{label}</button>' in body
    assert '<a class="item" href="/activity">Commands you ran</a>' in body
