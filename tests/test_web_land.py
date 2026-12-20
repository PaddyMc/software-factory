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

from factory import handoff, landstate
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


def _ids(section):
    return re.findall(r'<a class="id" href="/tasks/[^"]+">([^<]+)</a>', section)


def _pr_link(url, text="Open pull request"):
    return re.compile(rf'<a[^>]*href="{re.escape(url)}"[^>]*>{re.escape(text)}</a>')


def _banner(body):
    """What the page puts between its heading and the Needs you section."""
    return body[:body.index('id="h-you"')]


def _line(banner, label):
    """The banner's chunk from `label` to the next line's label."""
    at = banner.index(label)
    nxt = banner.find("land on ", at + 1)
    return banner[at:] if nxt < 0 else banner[at:nxt]


# ----------------------------------------------------------------- Needs you, with land:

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
    db.close()

    _, _, body = _get(App(home, land_repo))
    section = _section(body, "h-you")
    assert _ids(section) == sorted(["you-t01", "run-t02", "fail-t05", "conflict-t06", "ci-t10",
                                    "fix-t11", "failed-t03", "gone-t04"])
    for record in (you1, you2, you5, you6, you10, you11):
        assert _esc(record.reason) in section          # every record value is escaped
        assert record.next_step in section
    assert you2.reason not in section                  # ...never the raw value
    assert "<b>unit tests</b>" not in section
    assert section.count("needs you for") == 6
    assert re.search(r"needs you for 2h", section)     # you-t01 has needed you for two hours
    assert re.search(r"needs you for 1h", section)     # run-t02 for ninety minutes
    at = section.index("Blocks")
    blocks = section[at:at + 300]
    assert "block-t02" in blocks and "block-t03" in blocks
    assert section.count("Blocks") == 1
    for url in (pr1, pr2, pr5, pr6, pr7, pr10):
        assert _pr_link(url).search(section)
    assert section.count("Open pull request") == 6
    for task in ("run-t02", "fail-t05", "conflict-t06", "ci-t10", "fix-t11", "failed-t03"):
        assert f'href="/run?task={task}"' in section
    assert 'href="/run?task=you-t01"' not in section   # no button its next step doesn't ask for
    assert section.count("Run again") == 6
    assert section.count("Put on hold") == 2           # the failed rows keep their own buttons
    assert section.count("<button") == 3              # two Put on hold, one Check GitHub: no new ones
    assert "Read why it failed, then run it again." in section   # a failed task without a PR
    assert "unit tests failed" in section
    assert "Its process is gone. Check GitHub to mark it failed." in section  # a gone one
    assert '<h1 class="lede">8 tasks need you. 1 is running.</h1>' in body
    assert "<dt>need you</dt><dd>8</dd>" in body
    assert 'Needs you <span class="count">8</span>' in body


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
    db.close()

    _, _, body = _get(App(home, land_repo))
    section = _section(body, "h-you")
    assert _ids(section) == ["you-t01"]
    assert f"{TRUNK} is red at" in section and commit in section
    assert "Fix dev, or re-run the failed checks if they are flaky. Land merges nothing until dev is green." in section
    assert re.search(r"factory land on laptop stopped at.*?PipelineError: git worktree add failed",
                     section, re.S)
    assert "Start it again with `factory land --watch` on laptop." in section
    assert _pr_link(fmt_url, "fmt").search(section)
    assert _pr_link(tests_url, "tests").search(section)
    assert 'href="javascript' not in body            # only web links become links
    assert 'href="/tasks/waits-t02"' not in section   # a PR land is handling is not a need-you row
    order = ("Fix dev, or re-run the failed checks if they are flaky. Land merges nothing until dev is green.",
             "Start it again with `factory land --watch` on laptop.", you1.next_step)
    positions = [section.index(text) for text in order]
    assert positions == sorted(positions)            # the board's cases come first
    assert '<h1 class="lede">3 tasks need you.</h1>' in body
    assert "<dt>need you</dt><dd>3</dd>" in body
    assert 'Needs you <span class="count">3</span>' in body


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
    db.close()

    _, _, body = _get(App(home, land_repo))
    landing = _section(body, "h-landing")
    assert re.search(r'<h2 id="h-landing">Landing', body)
    for task in ("stack-t02", "stale-t05", "unjudged-t04", "waits-t03"):
        assert task in landing
    for task in ("run-t06", "queued-t07", "merged-t08", "failed-t09"):
        assert task not in landing
    assert len(re.findall(r'href="https://github\.test/pr/', landing)) == 4
    assert stack2.reason in landing and waits3.reason in landing
    assert re.search(r"Blocked by <a[^>]*href=\"/tasks/you-t01\"[^>]*>you-t01</a>", landing)
    assert landing.count("factory land hasn't judged this head yet") == 2
    assert body.index('id="h-run"') < body.index('id="h-landing"') < body.index('id="h-plans"')

    needs = _section(body, "h-you")
    assert you1.next_step in needs and 'href="/tasks/you-t01"' in needs
    assert you1.next_step not in landing
    assert "Read why it failed, then run it again." in needs   # a failed task without a PR stays
    assert "Read why it failed, then run it again." not in landing


def test_the_banner_shows_each_land_and_the_trunk(home, land_repo):
    """One banner line per cached instance — running with how long since its last pass, or when
    it stopped and why — plus the trunk at its short sha, the promotion PR with the number of
    landed tasks it carries, and how long ago the board fetched. Before any fetch the banner
    says no land has shared its state with this board yet."""
    db = _board(home, [_contract("queued-t01"), _contract("merged-t02")])
    db.update("merged-t02", status="merged")
    db.close()

    _, _, body = _get(App(home, land_repo))
    banner = _banner(body)
    assert "no land has shared its state with this board yet" in banner
    assert "land on" not in banner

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
    banner = _banner(body)
    assert "no land has shared its state with this board yet" not in banner
    assert body.index('<h1 class="lede">') < banner.index("land on")   # under the page heading
    assert re.search(r"land on devbox: watching, last pass \d+s ago", banner)
    laptop_line = _line(banner, "land on laptop")
    assert "stopped" in laptop_line and stopped_at[11:16] in laptop_line
    assert "PipelineError: git worktree add failed" in laptop_line
    assert "not running" in _line(banner, "land on idle")
    assert re.search(rf"{TRUNK} green at {TRUNK_SHA[:7]}", banner)
    assert re.search(rf'<a[^>]*href="{re.escape(promotion_url)}"', banner)
    assert "Promotion PR #90" in banner
    assert "carries 6 landed tasks" in banner
    assert re.search(r"fetched \d+s ago", banner)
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
    db.close()

    _, _, body = _get(App(home, repo))
    assert "no land has shared" not in body and "land on" not in body
    assert not re.search(r'<h2 id="h-landing"', body)
    assert "factory land hasn't judged this head yet" not in body
    assert "needs you for" not in body
    assert "devbox" not in body
    assert record.reason not in body and record.next_step not in body
    assert '<h1 class="lede">2 tasks need you.</h1>' in body
    assert "<dt>need you</dt><dd>2</dd>" in body
    section = _section(body, "h-you")
    assert _ids(section) == ["failed-t02", "open-t01"]
    assert "Review and merge pull request #9." in section
    assert "Read why it failed, then run it again." in section

    _, _, body = _get(App(home, repo), path="/tasks/open-t01")
    step = _step_section(body)
    assert '<h2 id="h-next">Review and merge pull request #9.</h2>' in step
    assert "Every gate passed. Merging is your approval." in step
