"""The board and task pages once `land:` is configured: they read land's shared records
(docs/plans/land-handoffs.md#design).

With `land:` in .factory/config.yaml the page stops telling you to merge every open pull request
yourself. Needs you keeps what only a person can move — the board-level cases over the cached
instances first, then one row per task whose record in `landstate.current` is `you`, each with its
reason, next step, how long it has needed you, Blocks and the PR link — and the rows of tasks that
are failed or gone without an open PR stay as they are today. Every other open pull request moves
under a new Landing section, and a banner under the heading shows each land instance, the trunk,
the promotion PR and how fresh the cache is. Without `land:` the page is exactly as it is today,
even when the board's cache already holds records. The boards are built like tests/test_web.py's
boards, with their snapshots cached through `landstate.cache`.
"""

import datetime as dt
import html
import os
import re

import pytest

from factory import board as board_model, handoff, landstate
from factory.db import open_db
from factory.web.server import App

from test_web import _board, _contract, _dead_pid, _get

TRUNK = "dev"
RELEASE = "main"
LAND_CONFIG = f"trunk: {TRUNK}\nland:\n  release: {RELEASE}\n"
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


def _pr_link(url, text="Open pull request"):
    return re.compile(rf'<a[^>]*href="{re.escape(url)}"[^>]*>{re.escape(text)}</a>')


def test_needs_you_lists_the_prs_that_need_you_with_next_step_and_blocks(home, land_repo):
    """One row per task whose record is `you`: its next step and reason, how long it has needed
    you, Blocks with the blocked task ids and the PR link — with today's buttons for its status
    plus Run again when the next step names factory run. Tasks that are failed or gone without an
    open PR keep today's rows."""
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
    state = board_model.load(db, home, True, dt.datetime.now(dt.timezone.utc))
    db.close()

    _, _, body = _get(App(home, land_repo))
    section = re.search(r'<section class="block" aria-label="Needs you">(.*?)</section>', body, re.S).group(1)
    rows = re.findall(r'<li class="row">(.*?)</li>', section, re.S)
    assert len(rows) == len(state.needs)
    for row, need in zip(rows, state.needs):
        label = need.key if need.key not in ("landing", "trunk") else need.title
        assert label in re.search(r'<h3>(.*?)</h3>', row, re.S).group(1)
        assert _esc(need.reason) in row
        if need.since:
            assert f'<time datetime="{_esc(need.since)}" title="{_esc(need.since)}">' in row
            from factory.db import seconds_since
            from factory.web.views import _relative
            assert f'>{_relative(seconds_since(need.since))} ago</time>' in row
        if need.command.startswith("factory run "):
            assert "Run again" in row
        if need.key in (record.task_id for record in (you1, you2, you5, you6, you10, you11)):
            assert _pr_link(need.url, f"Open #{need.url.rsplit('/', 1)[-1]}").search(row)
    assert you2.reason not in section
    assert "<b>unit tests</b>" not in section
    assert 'Blocks <a href="/tasks/block-t02">block-t02</a>, <a href="/tasks/block-t03">block-t03</a>' in section
    assert section.count("Blocks") == 1
    assert section.count("Run again") == sum(need.command.startswith("factory run ") for need in state.needs)
    assert section.count("Put on hold") == 2
    assert '<details class="menu" id="do-fail-t05">' in section
    assert 'action="/actions/abandon"' in section and 'name="target" value="fail-t05"' in section
    failed_reason = next(need.reason for need in state.needs if need.key == "failed-t03")
    assert failed_reason in section and "Show the error" in section
    assert "Its process ended without a result" in section
    assert f'<h1>{len(state.needs)} things need you.</h1>' in body
    assert '<p class="sub">' not in body


def test_board_level_cases_come_first_in_needs_you(home, land_repo):
    """The board's own cases — a red trunk, a land that stopped — come ahead of the task rows,
    each with its reason and next step, and a red trunk links each of its failed checks."""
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
    laptop = _instance("laptop", "laptop", checked=-3 * 3600 + 30, stopped_at=_now(-3 * 3600),
                       stop_reason="PipelineError: git worktree add failed")
    db = open_db(home)
    _cache(db, tasks=[("you-t01", you1), ("waits-t02", waits2)],
           instances=[("devbox", red), ("laptop", laptop)])
    state = board_model.load(db, home, True, dt.datetime.now(dt.timezone.utc))
    db.close()

    _, _, body = _get(App(home, land_repo))
    section = re.search(r'<section class="block" aria-label="Needs you">(.*?)</section>', body, re.S).group(1)
    assert [need.key for need in state.needs] == ["trunk", "you-t01"]
    assert section.index("The trunk is red") < section.index("you-t01")
    assert state.needs[0].reason in section
    assert _pr_link(fmt_url, "Failed check").search(section)
    assert f'href="{tests_url}"' not in section
    assert 'href="javascript' not in body
    assert 'href="/tasks/waits-t02"' not in section
    light = re.search(r'<span title="([^"]*)"><i class="light(?: bad| off)?"></i>Landing [^<]+</span>', body)
    assert light and "laptop: stopped" in html.unescape(light.group(1))
    assert "PipelineError: git worktree add failed" in html.unescape(light.group(1))
    assert f'<h1>{len(state.needs)} things need you.</h1>' in body

    # With no live instance, the stopped landing becomes the first Board need.
    db = open_db(home)
    _cache(db, tasks=[("you-t01", you1), ("waits-t02", waits2)], instances=[("laptop", laptop)])
    state = board_model.load(db, home, True, dt.datetime.now(dt.timezone.utc))
    db.close()
    _, _, body = _get(App(home, land_repo))
    section = re.search(r'<section class="block" aria-label="Needs you">(.*?)</section>', body, re.S).group(1)
    assert [need.key for need in state.needs] == ["landing", "you-t01"]
    assert section.index("Landing stopped") < section.index("you-t01")
    assert "PipelineError" not in re.search(r'<p class="why">(.*?)</p>', section, re.S).group(1)
    assert 'id="why-landing"' in section and "factory land --watch" in section


def test_prs_land_is_handling_are_listed_under_landing(home, land_repo):
    """Open PRs whose record isn't `you` move below Running under a Landing section, each with
    its record's reason and its PR link; a blocked one reads Blocked by, linked to that task; and
    a PR land hasn't judged — with no record, or with one for another head — says so."""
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
    landing = _section(body, "h-landing")
    ids = re.findall(r'<h3><a href="/tasks/[^"]+">([^<]+)</a></h3>', landing)
    assert ids == [entry.id for entry in state.landing] == ["stack-t02", "waits-t03"]
    for task in ("run-t06", "queued-t07", "merged-t08", "failed-t09", "unjudged-t04", "stale-t05"):
        assert f'<h3><a href="/tasks/{task}">' not in landing
    assert len(re.findall(r'href="https://github\.test/pr/', landing)) == 2
    assert "Lands after you-t01." in landing and waits3.reason in landing
    assert "factory land hasn't judged this head yet" not in landing
    assert body.index('id="h-run"') < body.index('id="h-landing"') < body.index('id="h-next"') < body.index('id="h-plans"')
    needs = re.search(r'<section class="block" aria-label="Needs you">(.*?)</section>', body, re.S).group(1)
    assert you1.reason in needs and 'href="/tasks/you-t01"' in needs
    assert you1.reason not in landing
    failed_reason = next(need.reason for need in state.needs if need.key == "failed-t09")
    assert failed_reason in needs and failed_reason not in landing


def test_the_banner_shows_each_land_and_the_trunk(home, land_repo):
    """One banner line per cached instance — running with how long since its last pass, or when
    it stopped and why — plus the trunk at its short sha, the promotion PR with the number of
    landed tasks it carries, and how long ago the board fetched. Before any fetch the banner
    says no land has shared its state with this board yet."""
    db = _board(home, [_contract("queued-t01"), _contract("merged-t02")])
    db.update("merged-t02", status="merged")
    state = board_model.load(db, home, True, dt.datetime.now(dt.timezone.utc))
    db.close()

    _, _, body = _get(App(home, land_repo))
    assert "land-banner" not in body
    assert '<i class="light off"></i>Landing off</span>' in body

    promotion_url = "https://github.test/pr/90"
    stopped_at = _now(-3 * 3600)
    devbox = _instance("devbox", "devbox", promotion_url=promotion_url, promotion_tasks=6)
    laptop = _instance("laptop", "laptop", checked=-3 * 3600 + 30, stopped_at=stopped_at,
                       stop_reason="PipelineError: git worktree add failed")
    idle = _instance("idle", "idle", checked=-2 * 3600, promotion_url="javascript:alert(2)",
                     promotion_tasks=1)
    db = open_db(home)
    _cache(db, instances=[("devbox", devbox), ("laptop", laptop), ("idle", idle)])
    db.close()

    _, _, body = _get(App(home, land_repo))
    assert "land-banner" not in body
    light = re.search(r'<span title="([^"]*)"><i class="light(?: bad| off)?"></i>Landing [^<]+</span>', body)
    assert light is not None
    detail = html.unescape(light.group(1))
    assert "devbox: watching, last pass" in detail
    assert "laptop: stopped" in detail and "PipelineError: git worktree add failed" in detail
    assert "idle: not running" in detail
    assert f"{TRUNK} green" in detail
    assert 'href="javascript' not in body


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


def test_a_board_without_land_is_unchanged(home, repo):
    """Without land: the page is exactly today's — no banner, no Landing section, no record
    text — even when the board's cache already holds records."""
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
    assert "land-banner" not in body and 'id="h-landing"' not in body
    assert record.reason not in body and record.next_step not in body
    section = re.search(r'<section class="block" aria-label="Needs you">(.*?)</section>', body, re.S).group(1)
    ids = re.findall(r'<h3><a href="/tasks/[^"]+">([^<]+)</a>', section)
    assert ids == [need.key for need in state.needs] == ["failed-t02", "open-t01"]
    assert next(need.reason for need in state.needs if need.key == "failed-t02") in section
    assert "Every gate passed. Merging is your approval." in section
    assert '<a class="btn" href="https://github.test/pr/9">Open #9</a>' in section
