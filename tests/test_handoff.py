"""Handoffs: what land says when it stops for a person, in words fixed once for every reader.

`factory land` meets a dozen cases it cannot move a PR past without a person, and a few more
where it only waits. The plan fixes one sentence of why for each and, for the cases that need a
person, one sentence of what to do, so the terminal, the PR comment, `factory status` and the web
page all say the same thing (docs/plans/land-handoffs.md#design). The catalogue is the contract:
`CASES` names every code with its state, `describe` fills the catalogue's wording from facts,
and the `Handoff`, `Counts` and `Instance` records carry one land's judgement to every other
land. The module works only on the values it is given: no git, gh or database call.
"""

import datetime as dt
import json

from factory import handoff

TASK = "evals-t05"
PR = "https://github.com/PaddyMc/software-factory/pull/158"   # the catalogue's #N is its number
HEAD = "f91eafe4dfa0" + "0" * 28                              # a candidate sha, as a board stores it
SHORT = HEAD[:12]                                             # HEAD: the catalogue's 12 characters
TRUNK = "dev"
TRUNK_SHA = "7d303ab39b80" + "0" * 28                         # the trunk's head, as land fetches it
NOW = dt.datetime(2026, 12, 14, 12, 0, 0, tzinfo=dt.timezone.utc)
BLOCKED = ("evals-t06", "evals-t07", "evals-t08")             # the PRs stacked on TASK
LANDED = "HEAD is #158 (evals-t05), landed by factory land"   # the commit that turned the trunk red

# The plan's own example: the words `render` prints for the PR its background section describes.
WHY = ("It changes .github/workflows/ci.yml, and land never merges changes to .factory/, .github/ "
       f"or guidance files. The lander passed {SHORT}.")
DO = "Review #158 and merge it on GitHub, or close it."
READY = f"Ready: land reviews and merges it on its next pass while {TRUNK} is green."


def _at(seconds_before: int) -> str:
    """A record's timestamp, as land writes them everywhere else: UTC, to the second."""
    return (NOW - dt.timedelta(seconds=seconds_before)).isoformat(timespec="seconds")


def _counts(**over):
    """Counts with every field set, as a shared record holds them."""
    facts = dict(holds=(HEAD,), fixes=1, no_verdict={"b" * 40: 1},
                 refused={"head": "c" * 40, "passes": 1, "message": "Pull Request is not mergeable"})
    return handoff.Counts(**{**facts, **over})


def _handoff(**over):
    """A PR's record, as a pass writes it for the plan's example PR."""
    facts = dict(task_id=TASK, head=HEAD, state="you", code="protected_path", reason=WHY,
                 next_step=DO, link=PR, blocks=BLOCKED, blocked_by=None, since=_at(7200),
                 board="devbox-3f9c", checked_at=_at(30), counts=_counts())
    return handoff.Handoff(**{**facts, **over})


def _instance(**over):
    """A land instance's own record, as a pass writes it about itself."""
    facts = dict(board="devbox-3f9c", host="devbox", pid=1234, watching=True, poll=120,
                 started_at=_at(14400), checked_at=_at(30), stopped_at=None, stop_reason=None,
                 trunk=TRUNK, trunk_sha=TRUNK_SHA, trunk_state="green", trunk_failed=(),
                 trunk_since=None, trunk_commit="", promotion_url=None, promotion_tasks=0)
    return handoff.Instance(**{**facts, **over})


# The `you` codes stop for a person; the other codes say land waits, is fixing it, or is ready.
YOU = ("risk_high", "protected_path", "pushed", "other_base", "hold_cap", "fix_cap",
       "review", "no_verdict", "refused", "no_checks", "failed", "gone")
OTHER_STATES = {"blocked": "blocked", "fixing": "fixing", "waits": "waits", "ready": "ready"}

# Every case's words, filled from its facts: each reason and next step is the catalogue's sentence
# with the capitals substituted — #N from pr_url, HEAD as the first 12 characters of a sha, TASK as
# the task id, and the rest from the facts the acceptance criteria name. `waits` is below the table:
# its reason is readiness's own sentence, for which the contract names no fact.
_COMMON = dict(task_id=TASK, pr_url=PR, head=HEAD, trunk=TRUNK)

WORDING = [
    # the cases that stop for a person, each with the exact thing it asks of them
    ("risk_high", {},
     f"Its contract is risk: high, so land never merges it. The lander passed {SHORT}.",
     "Review #158 and merge it on GitHub, or close it."),
    ("protected_path", dict(path=".github/workflows/ci.yml"),
     ("It changes .github/workflows/ci.yml, and land never merges changes to .factory/, .github/ "
      f"or guidance files. The lander passed {SHORT}."),
     "Review #158 and merge it on GitHub, or close it."),
    ("pushed", {},
     (f"Its head {SHORT} isn't the factory's candidate: someone pushed to it, "
      "and land merges only heads it reviewed."),
     f"Merge or close #158 yourself, or `factory run {TASK} --force` to rebuild it "
     "(that replaces the pushed commits)."),
    ("other_base", dict(base="dev-tmp"),
     "It targets dev-tmp, not dev.",
     "Change #158's base to dev on GitHub, or merge it yourself."),
    ("hold_cap", dict(count=3, limit=2),
     "The lander held it 3 times (land.max_holds is 2).",
     (f"Read the last hold with `factory show {TASK} --role land --step review`, then merge "
      f"or close #158, or `factory run {TASK} --force`.")),
    ("fix_cap", dict(count=2, limit=2, blocker="a conflict with dev"),
     "Land started 2 fixes for a conflict with dev (land.max_fixes is 2), and it is still blocked.",
     (f"Fix it on factory/{TASK} by hand, run `factory run {TASK}`, or rebuild with "
      f"`factory run {TASK} --force`.")),
    ("review", dict(logins="@alice, @bob"),
     "@alice, @bob requested changes.",
     f"Run `factory run {TASK}` to address the review, or answer it on #158."),
    ("no_verdict", {},
     f"The lander gave no verdict twice at {SHORT}, so land won't review this head again.",
     (f"Read `factory show {TASK} --role land --step review`, then merge #158 yourself or "
      f"`factory run {TASK} --force` for a new head.")),
    ("refused", dict(message="Pull Request is not mergeable"),
     f"GitHub refused to merge {SHORT} twice: Pull Request is not mergeable",
     ("Check #158 and dev's branch protection on GitHub, and merge it yourself once GitHub "
      "allows it.")),
    ("no_checks", dict(minutes=12),
     f"No CI checks have appeared on {SHORT} in 12 minutes, and land.require_checks is on.",
     "Make CI run on pull requests into dev, or re-run CI on #158."),
    ("failed", dict(note="the build failed at the gates"),
     "Its last factory run failed: the build failed at the gates",
     f"Read `factory show {TASK}`, then run `factory run {TASK}`."),
    ("gone", dict(pid=4242),
     "Its factory run (pid 4242) is gone.",
     f"Run `factory status --refresh`, then `factory run {TASK}`."),
    # the cases land answers itself, or that follow from another PR: why, and nothing for you to do
    ("blocked", dict(blocker=TASK),
     f"Stacked on {TASK}, which needs you.",
     None),
    ("fixing", dict(blocker="a conflict with dev", count=1, limit=2),
     "Land is fixing a conflict with dev (fix 1 of 2).",
     None),
    ("ready", {},
     READY,
     None),
]

# The board-level cases, which are about the repository rather than one PR: HEAD here is the
# trunk's head and TIME the instance's own record of when it stopped.
BOARD_WORDING = [
    ("trunk_red", dict(head=TRUNK_SHA, trunk_sha=TRUNK_SHA, checks="factory / tests",
                       trunk_failed=(("factory / tests", "https://github.test/checks/1"),),
                       commit=LANDED, trunk_commit=LANDED),
     f"{TRUNK} is red at {TRUNK_SHA[:12]}: factory / tests failed. {LANDED}",
     (f"Fix {TRUNK}, or re-run the failed checks if they are flaky. "
      f"Land merges nothing until {TRUNK} is green.")),
    ("trunk_no_checks", dict(head=TRUNK_SHA, trunk_sha=TRUNK_SHA, minutes=12),
     f"{TRUNK}'s head {TRUNK_SHA[:12]} has had no checks for 12 minutes.",
     f"Make CI run on pushes to {TRUNK}."),
    ("land_stopped", dict(host="devbox", stopped_at="2026-12-14T08:59:02",
                         stop_reason="PipelineError: git worktree add"),
     "factory land on devbox stopped at 2026-12-14T08:59:02: PipelineError: git worktree add",
     "Start it again with `factory land --watch` on devbox."),
    ("land_not_running", dict(count=4),
     "No factory land is running, and 4 factory PRs are open.",
     "Start `factory land --watch`."),
]


def test_every_case_says_why_and_what_you_do():
    """The catalogue names every case and its state, and each `you` and board case says what you do."""
    assert set(handoff.CASES) == set(YOU) | set(OTHER_STATES)
    for code in YOU:
        assert handoff.CASES[code] == "you", code
    for code, state in OTHER_STATES.items():
        assert handoff.CASES[code] == state, code
    assert list(handoff.BOARD_CASES) == ["trunk_red", "trunk_no_checks", "land_stopped",
                                         "land_not_running"]

    for code, facts, why, do in [*WORDING, *BOARD_WORDING]:
        assert handoff.describe(code, **{**_COMMON, **facts}) == (why, do), code

    # `waits` shows readiness's own reason as its sentence; the contract fixes its wording no
    # further and names no fact for it, so the same sentence goes in under every name it might take
    waiting = "CI is running (2 of 5 checks pending)"
    why, do = handoff.describe("waits", task_id=TASK, pr_url=PR, head=HEAD, trunk=TRUNK,
                               reason=waiting, note=waiting, message=waiting, why=waiting)
    assert waiting in why and do is None

    # a case with no PR to name still says what to do, with the command the catalogue gives it
    why, do = handoff.describe("pushed", task_id=TASK, head=HEAD)
    assert why == (f"Its head {SHORT} isn't the factory's candidate: someone pushed to it, "
                   "and land merges only heads it reviewed.")
    assert isinstance(do, str) and f"factory run {TASK} --force" in do


def test_records_round_trip_and_ignore_unknown_keys():
    """`to_json` and `from_json` reproduce each record exactly, and skip keys they don't know."""
    counts = handoff.Counts(holds=(HEAD, "a" * 40), fixes=2, no_verdict={"b" * 40: 2},
                            refused={"head": "c" * 40, "passes": 2, "message": "not mergeable"})
    bare = handoff.Counts(holds=(), fixes=0, no_verdict={}, refused=None)
    record = _handoff(counts=counts, blocked_by="evals-t04")
    quiet = _handoff(state="ready", code="ready", reason=READY, next_step=None, blocks=(),
                     blocked_by=None, counts=bare)
    instance = _instance(trunk_failed=(("factory / tests", "https://github.test/checks/1"),),
                         stopped_at=_at(300), stop_reason="stopped",
                         promotion_url="https://github.com/PaddyMc/software-factory/pull/190",
                         promotion_tasks=6)

    for original in (counts, bare, record, quiet, instance):
        text = handoff.to_json(original)
        assert isinstance(text, str) and json.loads(text)
        assert handoff.from_json(text) == original

    # an older land reads a newer record: keys it has never heard of are left alone
    for original in (counts, record, instance):
        data = json.loads(handoff.to_json(original))
        data["a_newer_land_writes"] = "a value this land doesn't know"
        assert handoff.from_json(json.dumps(data)) == original

    # the same tolerance reaches the counts a newer record carries inside a handoff
    data = json.loads(handoff.to_json(record))
    if isinstance(data.get("counts"), dict):
        data["counts"]["a_newer_land_counts"] = 7
        assert handoff.from_json(json.dumps(data)) == record


def test_carry_keeps_since_and_never_lowers_a_count():
    """`carry` folds an older record into a newer one: the clock keeps for the same case, counts don't fall."""
    old = _handoff(since=_at(3600), code="protected_path",
                   counts=_counts(holds=("a" * 40, HEAD), fixes=1, no_verdict={"b" * 40: 2},
                                  refused={"head": HEAD, "passes": 1, "message": "first refusal"}))
    fresh = _handoff(since=_at(0), reason="new words this pass", checked_at=_at(0),
                     counts=_counts(holds=(HEAD, "c" * 40), fixes=2,
                                    no_verdict={"b" * 40: 1, "d" * 40: 1},
                                    refused={"head": HEAD, "passes": 2, "message": "second refusal"}))

    # a record's first write carries nothing forward
    assert handoff.carry(None, fresh) == fresh

    # the same task, head and code keep the older record's clock; everything else is the new pass's
    kept = handoff.carry(old, fresh)
    assert kept.since == old.since
    assert (kept.code, kept.reason, kept.checked_at) == ("protected_path", "new words this pass", _at(0))
    assert sorted(kept.counts.holds) == sorted(("a" * 40, HEAD, "c" * 40))
    assert len(kept.counts.holds) == 3                      # a head held by both lands counts once
    assert kept.counts.fixes == 2
    assert kept.counts.no_verdict == {"b" * 40: 2, "d" * 40: 1}
    assert kept.counts.refused["passes"] == 2 and kept.counts.refused["head"] == HEAD

    # another case, head or task starts its own clock — and its counts still carry everything
    for changed in (dict(code="no_checks"), dict(head="e" * 40), dict(task_id="evals-t06")):
        moved = _handoff(since=_at(0), **changed)
        carried = handoff.carry(old, moved)
        assert carried.since == moved.since, changed
        assert sorted(carried.counts.holds) == sorted(("a" * 40, HEAD)), changed

    # among the `waits`, only the wait for a first check has its own clock: it starts and ends with that wait
    running = _handoff(since=_at(3600), code="waits", reason="CI running (1 of 2 checks pending).")
    pending = _handoff(since=_at(0), code="waits", reason="CI running (2 of 2 checks pending).")
    missing = _handoff(since=_at(0), code="waits", reason=handoff.WAITING_FOR_CHECKS)
    assert handoff.carry(running, pending).since == running.since
    assert handoff.carry(running, missing).since == missing.since
    assert handoff.carry(running, handoff.carry(running, missing)).since == missing.since   # carried twice: the same
    earlier = _handoff(since=_at(300), code="waits", reason=handoff.WAITING_FOR_CHECKS)
    assert handoff.carry(earlier, missing).since == earlier.since

    # whatever the new pass saw, an older land's count is never lowered
    behind = handoff.carry(_handoff(counts=_counts(fixes=3)), _handoff(counts=_counts(fixes=1)))
    assert behind.counts.fixes == 3
    refusals = handoff.carry(_handoff(counts=_counts(refused={"head": HEAD, "passes": 2,
                                                             "message": "refused twice"})),
                             _handoff(counts=_counts(refused={"head": HEAD, "passes": 1,
                                                             "message": "refused once"})))
    assert refusals.counts.refused["passes"] == 2
    first = handoff.carry(_handoff(counts=_counts(refused=None)),
                          _handoff(counts=_counts(refused={"head": HEAD, "passes": 1,
                                                           "message": "refused"})))
    assert first.counts.refused == {"head": HEAD, "passes": 1, "message": "refused"}


def test_board_cases_follow_the_running_instances():
    """`running` judges each instance's last pass, and `board_cases` reads only the running ones."""
    assert handoff.running(_instance(), NOW)                       # a pass 30s ago, poll 120s
    assert handoff.running(_instance(poll=300, checked_at=_at(800)), NOW)   # 3 x poll covers it
    assert handoff.running(_instance(poll=60, checked_at=_at(500)), NOW)    # ... never under 600s
    assert not handoff.running(_instance(poll=60, checked_at=_at(700)), NOW)
    assert not handoff.running(_instance(checked_at=_at(4000)), NOW)         # silent for 3 polls
    assert not handoff.running(_instance(stop_reason="stopped", stopped_at=_at(60),
                                         checked_at=_at(60)), NOW)           # it isn't running

    red = _instance(trunk_state="red",
                    trunk_failed=(("factory / tests", "https://github.test/checks/1"),),
                    trunk_commit=LANDED)
    older_red = _instance(board="board-old", host="laptop", started_at=_at(20000),
                          checked_at=_at(300), trunk_state="red",
                          trunk_failed=(("factory / tests", "https://github.test/checks/1"),),
                          trunk_commit=LANDED)
    newer_green = _instance(board="board-new", started_at=_at(14400), checked_at=_at(30))

    # the newest running instance speaks for the trunk, whichever land made the newer pass
    assert handoff.board_cases([older_red, red], 3, NOW) == [
        ("trunk_red", f"{TRUNK} is red at {TRUNK_SHA[:12]}: factory / tests failed. {LANDED}",
         f"Fix {TRUNK}, or re-run the failed checks if they are flaky. "
         f"Land merges nothing until {TRUNK} is green.")]
    assert handoff.board_cases([older_red, newer_green], 3, NOW) == []

    # a trunk without checks needs you only once ten minutes have passed
    assert handoff.board_cases([_instance(trunk_state="none", trunk_since=_at(720))], 2, NOW) == [
        ("trunk_no_checks", f"{TRUNK}'s head {TRUNK_SHA[:12]} has had no checks for 12 minutes.",
         f"Make CI run on pushes to {TRUNK}.")]
    assert handoff.board_cases([_instance(trunk_state="none", trunk_since=_at(600))], 2, NOW) == [
        ("trunk_no_checks", f"{TRUNK}'s head {TRUNK_SHA[:12]} has had no checks for 10 minutes.",
         f"Make CI run on pushes to {TRUNK}.")]
    assert handoff.board_cases([_instance(trunk_state="none", trunk_since=_at(180))], 2, NOW) == []
    assert handoff.board_cases([_instance(trunk_state="running")], 0, NOW) == []

    # every land that stopped on an error in the last day is named, even while another land runs
    crashed = _instance(board="board-crashed", host="laptop", watching=False, checked_at=_at(7200),
                        stopped_at=_at(7200),
                        stop_reason="PipelineError: git worktree add already exists")
    assert handoff.board_cases([crashed], 0, NOW) == [
        ("land_stopped",
         f"factory land on laptop stopped at {_at(7200)}: PipelineError: git worktree add already exists",
         "Start it again with `factory land --watch` on laptop.")]
    cases = handoff.board_cases([crashed, _instance(board="board-live", checked_at=_at(30))], 2, NOW)
    assert [case[0] for case in cases] == ["land_stopped"]
    two = handoff.board_cases([crashed,
                               _instance(board="board-old-crash", host="devbox", checked_at=_at(3600),
                                        stopped_at=_at(3600), stop_reason="OSError: no space left")],
                              0, NOW)
    assert [case[0] for case in two] == ["land_stopped", "land_stopped"]
    assert {case[1] for case in two} == {
        f"factory land on laptop stopped at {_at(7200)}: PipelineError: git worktree add already exists",
        f"factory land on devbox stopped at {_at(3600)}: OSError: no space left"}

    # a clean stop asks for no one, and a crash a day old is history
    stopped = _instance(stop_reason="stopped", stopped_at=_at(60), checked_at=_at(60))
    assert handoff.board_cases([stopped], 0, NOW) == []
    assert handoff.board_cases([_instance(stop_reason="OSError: no space left", stopped_at=_at(25 * 3600),
                                          checked_at=_at(25 * 3600))], 0, NOW) == []

    # with no land running and factory PRs open, starting one is the next step
    assert handoff.board_cases([], 4, NOW) == [
        ("land_not_running", "No factory land is running, and 4 factory PRs are open.",
         "Start `factory land --watch`.")]
    assert handoff.board_cases([], 0, NOW) == []
    assert handoff.board_cases([_instance()], 4, NOW) == []
    for not_running in (stopped, _instance(board="board-silent", checked_at=_at(4000)),
                        _instance(trunk_state="red", checked_at=_at(4000),
                                 trunk_failed=(("factory / tests", "https://github.test/checks/1"),),
                                 trunk_commit=LANDED)):
        # a stopped, stale or crashed-out land counts as none, and a stale instance speaks for no trunk
        assert handoff.board_cases([not_running], 2, NOW) == [
            ("land_not_running", "No factory land is running, and 2 factory PRs are open.",
             "Start `factory land --watch`.")]

    # the board cases come in the catalogue's order
    assert [case[0] for case in handoff.board_cases([crashed, red], 3, NOW)] == \
        ["trunk_red", "land_stopped"]
    assert [case[0] for case in handoff.board_cases([crashed], 2, NOW)] == \
        ["land_stopped", "land_not_running"]


def test_stack_above_lists_every_pr_stacked_on_a_task():
    """`stack_above` follows every stacked_on chain that reaches the task, in sorted order."""
    prs = {"demo-t01": None, "demo-t02": "demo-t01",
           "evals-t05": None, "evals-t06": "evals-t05", "evals-t07": "evals-t06",
           "evals-t08": "evals-t05", "devbox-t11": "evals-t06",
           "devbox-t10": None, "lone": "merged-t01"}     # a stack may name a task with no open PR
    assert handoff.stack_above(prs, "evals-t05") == ["devbox-t11", "evals-t06", "evals-t07",
                                                     "evals-t08"]
    assert handoff.stack_above(prs, "evals-t06") == ["devbox-t11", "evals-t07"]
    assert handoff.stack_above(prs, "evals-t07") == []
    assert handoff.stack_above(prs, "demo-t01") == ["demo-t02"]
    assert handoff.stack_above(prs, "merged-t01") == ["lone"]
    assert handoff.stack_above(prs, "no-such-task") == []


def test_the_block_and_the_comment_name_why_do_and_blocks():
    """The terminal block and the PR comment lead with why and do, and name what they block."""
    record = _handoff(blocks=BLOCKED)

    # the plan's block: the first line, then why, do and blocks indented beneath it
    lines = handoff.render(record, PR)
    assert isinstance(lines, list)
    assert lines[0] == f"NEEDS YOU {TASK} {PR}"
    assert lines[1] == f"    why:    {WHY}"
    assert lines[2] == f"    do:     {DO}"
    assert lines[3] == f"    blocks: {', '.join(BLOCKED)}"
    assert len(lines) == 4

    # a PR with nothing stacked on it has no blocks line
    assert handoff.render(_handoff(blocks=()), PR) == \
        [f"NEEDS YOU {TASK} {PR}", f"    why:    {WHY}", f"    do:     {DO}"]

    # the comment starts with the record itself, hidden, and follows with the same why and do
    body = handoff.comment_body(record, PR)
    lines = body.splitlines()
    assert lines[0].startswith("<!-- factory-land ") and lines[0].endswith(" -->")
    assert handoff.from_json(lines[0][len("<!-- factory-land "):-len(" -->")]) == record
    rest = lines[1:]
    assert any("factory land: needs you" in line for line in rest)
    assert not any("no longer needs you" in line for line in rest)
    assert any(WHY in line for line in rest)
    assert any(DO in line for line in rest)
    for blocked in BLOCKED:
        assert any(blocked in line for line in rest), blocked

    # a PR that stopped needing you keeps its comment, under the other heading
    landed = _handoff(state="ready", code="ready", reason=READY, next_step=None, blocks=(),
                      blocked_by=None)
    lines = handoff.comment_body(landed, PR).splitlines()
    assert lines[0].startswith("<!-- factory-land ") and lines[0].endswith(" -->")
    assert handoff.from_json(lines[0][len("<!-- factory-land "):-len(" -->")]) == landed
    assert any("factory land: no longer needs you" in line for line in lines[1:])
    assert any(READY in line for line in lines[1:])
