"""factory land's records on factory web, whose Board now renders board.load (polish-t07).

docs/plans/polish.md#the-board-page: the records that need you sit in Needs you, one row each —
its reason as the row's why, its age from its since, its pull request linked as Open #N, and Run
again only when the record's next step names factory run. The board's own case, a red trunk, comes
first and links its failed checks. Pull requests land is holding sit under Running in a Landing
section with their reason, and the land banner is gone: the landing light carries the land, the
promotion pull request is a link in the ••• menu. Without land there is no Landing section, no
land light and no record text at all. A PR task's page still takes its next step from its record.
"""

import datetime as dt
import html
import os
import re

import pytest

from factory import board as board_model
from factory import handoff, landstate
from factory.db import open_db
from factory.web.server import App

from test_web import _board, _contract, _dead_pid, _get, _ids, _you

TRUNK = "dev"
RELEASE = "main"
LAND_CONFIG = f"trunk: {TRUNK}\nland:\n  release: {RELEASE}\n"
LAND_CONFIG = "name: demo\n" + LAND_CONFIG
TRUNK_SHA = "7d303ab39b80" + "0" * 28
H1 = "1a2b3c4d5e6f" + "0" * 28
H2 = "2b3c4d5e6f70" + "0" * 28
H3 = "3c4d5e6f7081" + "0" * 28
H4 = "4d5e6f708192" + "0" * 28


@pytest.fixture
def land_repo(repo):
    """The demo repo with land: configured, as factory land needs it."""
    (repo / ".factory/config.yaml").write_text(LAND_CONFIG)
    return repo


def _now(seconds=0):
    """A record's timestamp, as land writes them everywhere: UTC, to the second."""
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=seconds)).isoformat(
        timespec="seconds")


def _counts():
    return handoff.Counts(holds=(), fixes=0, no_verdict={}, refused=None)


def _record(task_id, head, state, code=None, pr_url=None, blocks=(), blocked_by=None,
            since=-7200, reason=None, next_step=None, **facts):
    """A Handoff as a land pass records it: describe()'s fixed words for one case, or the words
    a readiness wait carries (waits has none of its own)."""
    code = code or ("risk_high" if state == "you" else state)
    facts.setdefault("trunk", TRUNK)
    if reason is None:
        reason, described = handoff.describe(code, task_id=task_id, head=head, pr_url=pr_url, **facts)
        next_step = next_step if next_step is not None else described
    return handoff.Handoff(task_id=task_id, head=head, state=state, code=code, reason=reason,
                           next_step=next_step, link=pr_url, blocks=tuple(blocks),
                           blocked_by=blocked_by, since=_now(since), board="devbox",
                           checked_at=_now(-30), counts=_counts())


def _instance(board, host, checked=-40, poll=60, trunk_state="green", failed=(), commit="",
              promotion_url=None, promotion_tasks=0, stopped_at=None, stop_reason=None):
    """An Instance as one land process records its own state."""
    return handoff.Instance(board=board, host=host, pid=1234, watching=True, poll=poll,
                            started_at=_now(-3600), checked_at=_now(checked), stopped_at=stopped_at,
                            stop_reason=stop_reason, trunk=TRUNK, trunk_sha=TRUNK_SHA,
                            trunk_state=trunk_state, trunk_failed=tuple(failed),
                            trunk_since=None, trunk_commit=commit,
                            promotion_url=promotion_url, promotion_tasks=promotion_tasks)


def _cache(db, tasks=(), instances=(), fetched=-45):
    """Cache a fetched snapshot the way one `factory status --refresh` does."""
    landstate.cache(db, landstate.Snapshot(tasks=dict(tasks), instances=dict(instances)),
                    _now(fetched))


def _esc(text):
    """The page's own escaping, so the tests can tell it apart from the raw value."""
    return html.escape(str(text), quote=True)


def _section(body, label):
    match = re.search(rf'<section[^>]*aria-labelledby="{label}"[^>]*>(.*?)</section>',
                      body, re.S)
    assert match, f"the page has no {label} section"
    return match.group(1)


def _step_section(body):
    match = re.search(r'<section class="next-step"[^>]*>(.*?)</section>', body, re.S)
    assert match, "the task page has no next-step section"
    return match.group(1)


def _row(section, task_id):
    """One row of a section: from the task's link to the end of its list item."""
    start = section.index(f'href="/tasks/{task_id}"')
    return section[start:section.index("</li>", start)]


def _landing(body):
    """The section of pull requests land is holding, below Running."""
    match = re.search(r'<section class="block" aria-labelledby="h-landing">(.*?)</section>',
                      body, re.S)
    assert match, "the page has no Landing section"
    return match.group(1)


def _pr_link(url, text="Open #"):
    """A link to the pull request: Open #N, the action the plan gives a pull request."""
    return re.compile(rf'<a[^>]*href="{re.escape(url)}"[^>]*>{re.escape(text)}')


# ----------------------------------------------------------------- Needs you, with land:

def _records_board(home):
    """A board holding one record of every kind a land pass leaves behind, with a live land on
    devbox: the records that need you, a failed task with a multi-line note, a task whose process
    is gone, and the tasks land has finished with or never judged. Returns what board.load makes
    of it, plus the records that need you."""
    pr1, pr2, pr5, pr6, pr7, pr10 = ("https://github.test/pr/42", "https://github.test/pr/43",
                                     "https://github.test/pr/46", "https://github.test/pr/47",
                                     "https://github.test/pr/48", "https://github.test/pr/50")
    db = _board(home, [_contract(task) for task in
                       ("you-t01", "run-t02", "fail-t05", "conflict-t06", "ci-t10", "fix-t11",
                        "failed-t03", "gone-t04", "block-t02", "block-t03", "stale-t07",
                        "merged-t08", "queued-t09")])
    db.update("you-t01", status="pr_open", pr_url=pr1, candidate_sha=H1)
    db.update("run-t02", status="changes_requested", pr_url=pr2, candidate_sha=H2)
    db.update("fail-t05", status="failed", pr_url=pr5, candidate_sha=H3, note="plain note")
    db.update("conflict-t06", status="conflict", pr_url=pr6, candidate_sha=H4,
              note="needs a rebase")
    db.update("ci-t10", status="ci_failed", pr_url=pr7, candidate_sha=H1,
              note="tests failed on the PR")
    db.update("fix-t11", status="pr_open", pr_url=pr10, candidate_sha=H2)
    db.update("failed-t03", status="failed", note="unit tests failed\nmore detail")
    db.update("gone-t04", status="building", progress="build#1 step 2/20")
    db.claim("gone-t04", _dead_pid())
    db.update("block-t02", status="pr_open", pr_url="https://github.test/pr/52", candidate_sha=H1)
    db.update("block-t03", status="pr_open", pr_url="https://github.test/pr/53", candidate_sha=H1)
    db.update("stale-t07", status="pr_open", pr_url="https://github.test/pr/54",
              candidate_sha="f" * 40)
    db.update("merged-t08", status="merged", pr_url="https://github.test/pr/55", candidate_sha=H2)
    db.update("queued-t09", status="queued")
    you1 = _record("you-t01", H1, "you", "protected_path", pr_url=pr1, since=-7200,
                   blocks=("block-t02", "block-t03"), path=".github/workflows/ci.yml")
    you2 = _record("run-t02", H2, "you", "review", pr_url=pr2, since=-5400, logins="alice & bob")
    you5 = _record("fail-t05", H3, "you", "failed", pr_url=pr5,
                   note="<b>unit tests</b> & lint failed")
    you6 = _record("conflict-t06", H4, "you", "refused", pr_url=pr6,
                   message="Merge commit could not be created")
    you10 = _record("ci-t10", H1, "you", "refused", pr_url=pr7,
                    message="Merge commit could not be created")
    you11 = _record("fix-t11", H2, "you", "fix_cap", pr_url=pr10, count=1, limit=2,
                    blocker="a failing test")
    _cache(db, tasks=[("you-t01", you1), ("run-t02", you2), ("fail-t05", you5),
                      ("conflict-t06", you6), ("ci-t10", you10), ("fix-t11", you11),
                      ("merged-t08", _record("merged-t08", H2, "you", "risk_high",
                                             pr_url="https://github.test/pr/55")),
                      ("stale-t07", _record("stale-t07", "e" * 40, "you", "risk_high",
                                            pr_url="https://github.test/pr/54"))],
          instances=[("devbox", _instance("devbox", "devbox"))])
    records = {"you-t01": you1, "run-t02": you2, "fail-t05": you5, "conflict-t06": you6,
               "ci-t10": you10, "fix-t11": you11}
    state = board_model.load(db, home, True, dt.datetime.now(dt.timezone.utc))
    db.close()
    return state, records


def test_needs_you_lists_each_pr_that_needs_you_with_its_reason_and_age(home, land_repo):
    """One row per record that needs you: its reason as the row's why, its age from the record's
    since, its pull request linked as Open #N — with Run again only when the next step names
    factory run. The failed and gone tasks keep their own actions, and every recorded value is
    escaped."""
    state, records = _records_board(home)

    _, _, body = _get(App(home, land_repo))
    section = _you(body)
    # the page holds what board.load holds, in its order: the records that need you, then the
    # failed and gone tasks
    assert _ids(section) == [need.key for need in state.needs]
    assert "<h1>8 things need you.</h1>" in body and "<title>8 need you · demo</title>" in body
    flat = html.unescape(section)
    for key in records:
        need = next(need for need in state.needs if need.key == key)
        row = _row(section, key)
        assert _esc(need.reason) in section              # the record's reason, escaped
        assert need.reason in flat and need.next_step in flat
        assert _pr_link(need.url).search(row)            # its pull request, as Open #N
    you2 = records["run-t02"]
    assert you2.reason not in section                    # ...never the raw value
    assert "<b>unit tests</b>" not in section
    assert re.search(r"2 hours ago", section)           # you-t01 has needed you for two hours
    assert "needs you for" not in section                # today's age wording is gone
    # Run again only when the next step names factory run
    for key in ("run-t02", "fix-t11"):
        need = next(need for need in state.needs if need.key == key)
        assert need.command in _row(section, key) and "Run again" in _row(section, key)
    assert "Run again" not in _row(section, "you-t01")   # no button its next step doesn't ask for
    # the failed and gone tasks keep their own actions
    failed = _row(section, "failed-t03")
    assert '<a class="btn" href="/run?task=failed-t03" title="factory run failed-t03">Run again</a>' in failed
    assert "Put on hold" in failed and '<summary>Show the error</summary>' in failed
    gone = _row(section, "gone-t04")
    assert "factory status --refresh" in gone and "Check GitHub" in gone


def test_board_level_cases_come_first_in_needs_you(home, land_repo):
    """The board's own case — a red trunk — comes ahead of the task rows, with its reason, what to
    do next and a link to its failed checks; a pull request land is handling is not a need."""
    pr1, pr2 = "https://github.test/pr/42", "https://github.test/pr/43"
    fmt_url, tests_url = "https://github.test/checks/11", "https://github.test/checks/12"
    commit = "HEAD is #166 (demo-t01), landed by factory land"
    db = _board(home, [_contract(task) for task in ("you-t01", "waits-t02", "queued-t03")])
    db.update("you-t01", status="pr_open", pr_url=pr1, candidate_sha=H1)
    db.update("waits-t02", status="pr_open", pr_url=pr2, candidate_sha=H2)
    db.close()
    you1 = _record("you-t01", H1, "you", "protected_path", pr_url=pr1)
    waits2 = _record("waits-t02", H2, "waits", reason="CI is running (2 of 5 checks pending).")
    red = _instance("devbox", "devbox", trunk_state="red",
                    failed=(("fmt", fmt_url), ("tests", tests_url),
                            ("evil", "javascript:alert(1)")),
                    commit=commit)
    db = open_db(home)
    _cache(db, tasks=[("you-t01", you1), ("waits-t02", waits2)], instances=[("devbox", red)])
    state = board_model.load(db, home, True, dt.datetime.now(dt.timezone.utc))
    db.close()

    _, _, body = _get(App(home, land_repo))
    section = _you(body)
    assert [need.key for need in state.needs] == ["trunk", "you-t01"]
    assert _ids(section) == ["you-t01"]
    trunk = state.needs[0]
    flat = html.unescape(section)
    assert trunk.title in flat and trunk.reason in flat and trunk.next_step in flat
    # its action links the failed checks, and only web links become links
    assert re.search(rf'<a[^>]*href="{re.escape(trunk.url)}"', section)
    assert 'href="javascript' not in body
    assert section.index(trunk.title) < section.index('href="/tasks/you-t01"')
    assert 'href="/tasks/waits-t02"' not in section   # a PR land is handling is not a need-you row
    assert "<h1>2 things need you.</h1>" in body
    assert '<i class="light"></i>Landing on' in body  # the banner is gone; the light carries the land
    assert "land-banner" not in body and "land on" not in body and "no land has shared" not in body


def test_prs_land_is_handling_are_listed_under_landing(home, land_repo):
    """Open pull requests whose record isn't `you` sit below Running under Landing, each with its
    record's reason and its pull request as Open #N; a blocked one says what it is stacked on.
    Pull requests land hasn't judged are not in the section, and a PR that needs you is a
    need-you row instead."""
    pr1, pr2, pr3, pr4, pr5 = ("https://github.test/pr/51", "https://github.test/pr/52",
                               "https://github.test/pr/53", "https://github.test/pr/54",
                               "https://github.test/pr/56")
    db = _board(home, [_contract(task) for task in
                       ("you-t01", "stack-t02", "waits-t03", "unjudged-t04", "stale-t05",
                        "run-t06", "queued-t07", "merged-t08", "failed-t09")])
    db.update("you-t01", status="pr_open", pr_url=pr1, candidate_sha=H1)
    db.update("stack-t02", status="pr_open", pr_url=pr2, candidate_sha=H2)
    db.update("waits-t03", status="pr_open", pr_url=pr3, candidate_sha=H3)
    db.update("unjudged-t04", status="pr_open", pr_url=pr4, candidate_sha=H1)
    db.update("stale-t05", status="pr_open", pr_url=pr5, candidate_sha="f" * 40)
    db.update("run-t06", status="building", progress="build#1 step 2/20")
    db.claim("run-t06", os.getpid())
    db.update("merged-t08", status="merged", pr_url="https://github.test/pr/58", candidate_sha=H2)
    db.update("failed-t09", status="failed", note="unit tests failed")
    db.close()
    you1 = _record("you-t01", H1, "you", "risk_high", pr_url=pr1)
    stack2 = _record("stack-t02", H2, "blocked", "blocked", pr_url=pr2, blocked_by="you-t01",
                     blocker="you-t01")
    waits3 = _record("waits-t03", H3, "waits", reason="CI is running (2 of 5 checks pending).")
    stale5 = _record("stale-t05", "e" * 40, "you", "risk_high", pr_url=pr5)
    db = open_db(home)
    _cache(db, tasks=[("you-t01", you1), ("stack-t02", stack2), ("waits-t03", waits3),
                      ("stale-t05", stale5)],
           instances=[("devbox", _instance("devbox", "devbox"))])
    state = board_model.load(db, home, True, dt.datetime.now(dt.timezone.utc))
    db.close()

    _, _, body = _get(App(home, land_repo))
    landing = _landing(body)
    assert '<h2 id="h-landing">Landing <span>2</span></h2>' in body
    assert '<h2 id="h-run">Running <span>1</span></h2>' in body
    assert _ids(landing) == [item.id for item in state.landing]
    for item in state.landing:
        row = _row(landing, item.id)
        assert item.reason in html.unescape(row)
        assert _pr_link(item.url).search(row)
    # pull requests land hasn't judged, with no record or one for another head, are left out
    assert 'href="/tasks/unjudged-t04"' not in landing and 'href="/tasks/stale-t05"' not in landing
    assert "factory land hasn't judged this head yet" not in body
    assert body.index('id="h-run"') < body.index('id="h-landing"') < body.index('id="h-plans"')

    needs = _you(body)
    assert _ids(needs) == [need.key for need in state.needs]
    assert you1.next_step in html.unescape(needs) and 'href="/tasks/you-t01"' in needs
    assert stack2.reason not in needs          # a PR land is handling is not a need-you row
    assert "factory run failed-t09" in _row(needs, "failed-t09")   # a failed task keeps its action


def test_the_land_banner_is_gone_from_the_board(home, land_repo):
    """The banner is gone, before any fetch and after one: no instance lines, no trunk line, no
    promotion line, no fetched line. The landing light says the land is on, and the promotion pull
    request is a link in the ••• menu."""
    db = _board(home, [_contract("queued-t01"), _contract("merged-t02")])
    db.update("merged-t02", status="merged")
    db.close()

    _, _, body = _get(App(home, land_repo))
    assert "no land has shared" not in body and "land on" not in body
    for gone in ("land-banner", "land-instance", "land-trunk", "land-promotion", "land-fetched"):
        assert gone not in body

    promotion_url = "https://github.test/pr/90"
    devbox = _instance("devbox", "devbox", promotion_url=promotion_url, promotion_tasks=6)
    idle = _instance("idle", "idle", checked=-2 * 3600, promotion_url="javascript:alert(2)",
                     promotion_tasks=1)
    db = open_db(home)
    _cache(db, instances=[("devbox", devbox), ("idle", idle)])
    db.close()

    _, _, body = _get(App(home, land_repo))
    assert "land on" not in body and "land-banner" not in body and "fetched" not in body
    assert '<i class="light"></i>Landing on' in body
    assert f'<a class="item" href="{promotion_url}">Open promotion #90</a>' in body
    assert "carries 6 landed tasks" not in body
    assert 'href="javascript' not in body       # only web links become links


def test_a_pr_tasks_page_takes_its_next_step_from_its_record(home, land_repo):
    """A PR task's page shows its record's reason in the next-step section — for a `you` record
    the heading is the record's next step — with Blocks linked to their tasks and the PR; without
    a current record it falls back to today's next step."""
    pr1, pr2, pr3 = "https://github.test/pr/42", "https://github.test/pr/43", "https://github.test/pr/44"
    db = _board(home, [_contract(task) for task in
                       ("you-t01", "waits-t02", "plain-t03", "stale-t04", "stack-t05")])
    db.update("you-t01", status="changes_requested", pr_url=pr1, candidate_sha=H1)
    db.update("waits-t02", status="pr_open", pr_url=pr2, candidate_sha=H2)
    db.update("plain-t03", status="pr_open", pr_url=pr3, candidate_sha=H3)
    db.update("stale-t04", status="pr_open", pr_url="https://github.test/pr/45",
              candidate_sha="f" * 40)
    db.update("stack-t05", status="pr_open", pr_url="https://github.test/pr/46", candidate_sha=H4)
    db.close()
    you1 = _record("you-t01", H1, "you", "review", pr_url=pr1, logins="alice",
                   blocks=("stack-t05",))
    waits2 = _record("waits-t02", H2, "waits", reason="CI is running (2 of 5 checks pending).")
    stale4 = _record("stale-t04", "e" * 40, "you", "risk_high", pr_url="https://github.test/pr/45")
    db = open_db(home)
    _cache(db, tasks=[("you-t01", you1), ("waits-t02", waits2), ("stale-t04", stale4)])
    db.close()

    _, _, body = _get(App(home, land_repo), path="/tasks/you-t01")
    step = _step_section(body)
    assert f'<h2 id="h-next">{you1.next_step}</h2>' in step
    assert you1.reason in step
    assert "Blocks" in step
    assert re.search(r'href="/tasks/stack-t05"[^>]*>stack-t05</a>', step)
    assert re.search(rf'<a[^>]*href="{re.escape(pr1)}"', step)

    _, _, body = _get(App(home, land_repo), path="/tasks/waits-t02")
    step = _step_section(body)
    assert '<h2 id="h-next">Review and merge pull request #43.</h2>' in step
    assert waits2.reason in step

    _, _, body = _get(App(home, land_repo), path="/tasks/plain-t03")
    step = _step_section(body)
    assert '<h2 id="h-next">Review and merge pull request #44.</h2>' in step
    assert "Every gate passed. Merging is your approval." in step

    _, _, body = _get(App(home, land_repo), path="/tasks/stale-t04")
    step = _step_section(body)
    assert '<h2 id="h-next">Review and merge pull request #45.</h2>' in step
    assert stale4.reason not in body


def test_a_board_without_land_leaves_the_landing_and_the_records_out(home, repo):
    """Without land: the page is the new board — no Landing section, no land light, no record text
    — even when the board's cache already holds records. A PR that needs you still gets its row,
    with today's wording and the pull request as its action."""
    db = _board(home, [_contract("open-t01"), _contract("failed-t02")])
    db.update("open-t01", status="pr_open", pr_url="https://github.test/pr/9", candidate_sha=H1)
    db.update("failed-t02", status="failed", note="unit tests failed")
    db.close()
    record = _record("open-t01", H1, "you", "protected_path", pr_url="https://github.test/pr/9",
                     path=".github/workflows/ci.yml")
    db = open_db(home)
    _cache(db, tasks=[("open-t01", record)], instances=[("devbox", _instance("devbox", "devbox"))])
    state = board_model.load(db, home, False, dt.datetime.now(dt.timezone.utc))
    db.close()

    _, _, body = _get(App(home, repo))
    assert "no land has shared" not in body and "land on" not in body and "devbox" not in body
    assert not re.search(r'<h2 id="h-landing"', body)
    assert "factory land hasn't judged this head yet" not in body
    assert "Landing off" not in body and "Landing on" not in body   # no land light at all
    assert record.reason not in body and record.next_step not in body
    assert "needs you for" not in body
    assert "<h1>2 things need you.</h1>" in body and "<title>2 need you · demo</title>" in body
    section = _you(body)
    assert _ids(section) == [need.key for need in state.needs]      # == ["failed-t02", "open-t01"]
    assert "Every gate passed. Merging is your approval." in section
    assert "Review and merge pull request #9." in section
    assert _pr_link("https://github.test/pr/9").search(section)
    failed = _row(section, "failed-t02")
    assert "Unit tests failed" in failed and "Run again" in failed and "Put on hold" in failed

    _, _, body = _get(App(home, repo), path="/tasks/open-t01")
    step = _step_section(body)
    assert '<h2 id="h-next">Review and merge pull request #9.</h2>' in step
    assert "Every gate passed. Merging is your approval." in step
