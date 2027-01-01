"""factory.board.load answers, from the stored board alone, what needs you, what is running, what
is landing, what is next and how far each plan is (polish-t01).

The board model is built from the database and worker.json only — no command runs here: every test
builds the database and the shared land cache by hand, the way the loader reads them, and pins the
model's fields, the needs/running/landing lists, the step words and the three wording tables from
the plan.
"""

import dataclasses
import datetime as dt
import json
import os
import subprocess
import sys

import pytest

from factory import board, claims, handoff, landstate
from factory.contracts import parse_text
from factory.db import open_db

from conftest import plan_text

NOW = dt.datetime(2026, 12, 30, 12, 0, 0, tzinfo=dt.timezone.utc)
PLAN = "docs/plans/polish/polish.md"
TRUNK = "dev"
TRUNK_SHA = "7d303ab39b80" + "0" * 28
HEAD = "1a2b3c4d5e6f" + "0" * 28


def _at(seconds):
    """A stored timestamp: NOW shifted by the given seconds."""
    return (NOW + dt.timedelta(seconds=seconds)).isoformat(timespec="seconds")


def _real(seconds):
    """A stored timestamp relative to the real clock, for claims and today's spend."""
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=seconds)).isoformat(
        timespec="seconds")


def _moment(value):
    """A timestamp field as a datetime, whether the model keeps strings or datetimes."""
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        return value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)
    return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _task(tid, goal="Do the thing", deps=()):
    """One contract for the plan body below."""
    return (f"- id: {tid}\n"
            f"  goal: {json.dumps(goal)}\n"
            "  spec_refs: []\n"
            f"  depends_on: [{', '.join(deps)}]\n"
            "  non_goals: []\n"
            f"  acceptance: [\"{tid} is done\"]\n"
            "  verification: [\"true\"]\n"
            "  risk: low\n")


def _db(home, contracts=()):
    """A board with every contract queued, as `factory sync` would leave it."""
    db = open_db(home)
    if contracts:
        tasks = parse_text(plan_text("".join(contracts)), PLAN)
        db.sync({t.id: t for t in tasks})
    return db


def _run(db, task_id, role, outcome=None, step=None, report=None, sha=None, started=-60,
         ended=None):
    """One run row: unfinished when outcome is None, with controlled timestamps."""
    run_id = db.start_run(task_id, role, 0, step=step)
    if outcome is not None:
        db.finish_run(run_id, outcome, report, sha)
        db.conn.execute("UPDATE runs SET started_at=?, ended_at=? WHERE id=?",
                        (_at(started), _at(ended if ended is not None else started + 60), run_id))
    else:
        db.conn.execute("UPDATE runs SET started_at=? WHERE id=?", (_at(started), run_id))
    db.conn.commit()
    return db.conn.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()


def _worker(home, pid=None, detail="3 PRs wait for a merge: #87, #89, #93", budget=20.0):
    """The worker.json the board worker keeps."""
    (home / "worker.json").write_text(json.dumps({
        "pid": os.getpid() if pid is None else pid,
        "started_at": _at(-4200), "budget": budget, "plans": [],
        "state": "waiting", "detail": detail, "updated_at": _at(-90)}) + "\n")


def _dead_pid():
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait()
    return process.pid


def _claim(when=None, host="devbox-b"):
    """Another board's recorded claim, as a refresh writes it from a claim block on a draft PR."""
    when = dt.datetime.now(dt.timezone.utc) if when is None else when
    stamp = when.isoformat(timespec="seconds")
    return json.dumps({"board": "0ee33bad3f7c", "host": host, "kind": "build", "since": stamp,
                       "heartbeat": stamp, "url": "https://github.test/pr/9"}, separators=(",", ":"))


def _counts():
    return handoff.Counts(holds=(), fixes=0, no_verdict={}, refused=None)


def _record(task_id, head, state, code=None, reason=None, next_step=None, since=-7200,
            pr_url=None, blocks=(), blocked_by=None, **facts):
    """One land record for a task, with describe's wording unless reason is given."""
    code = code or ("risk_high" if state == "you" else state)
    if reason is None:
        reason, described = handoff.describe(code, task_id=task_id, head=head, pr_url=pr_url, **facts)
        next_step = next_step if next_step is not None else described
    return handoff.Handoff(task_id=task_id, head=head, state=state, code=code, reason=reason,
                           next_step=next_step, link=pr_url, blocks=tuple(blocks),
                           blocked_by=blocked_by, since=_at(since), board="devbox",
                           checked_at=_at(-30), counts=_counts())


def _instance(name, host, checked=-40, poll=60, trunk_state="green", failed=(), commit="",
              promotion_url=None, promotion_tasks=0, stopped_at=None, stop_reason=None):
    """One land instance as the shared cache stores it."""
    return handoff.Instance(board=name, host=host, pid=1234, watching=True, poll=poll,
                           started_at=_at(-3600), checked_at=_at(checked), stopped_at=stopped_at,
                           stop_reason=stop_reason, trunk=TRUNK, trunk_sha=TRUNK_SHA,
                           trunk_state=trunk_state, trunk_failed=tuple(failed), trunk_since=None,
                           trunk_commit=commit, promotion_url=promotion_url,
                           promotion_tasks=promotion_tasks)


def _cache(db, tasks=None, instances=None):
    landstate.cache(db, landstate.Snapshot(tasks or {}, instances or {}), _at(-45))


# ---------------------------------------------------------------- the model


def test_the_board_model():
    """Board, Light, Need, Running, Landing and Plan are frozen dataclasses with the plan's fields."""
    expected = {
        board.Board: {"worker", "landing_light", "spent", "budget", "needs", "running", "landing",
                      "next", "plans", "finished"},
        board.Light: {"state", "words", "detail", "since"},
        board.Need: {"key", "state", "title", "reason", "full", "next_step", "command", "since",
                     "url", "blocks"},
        board.Running: {"id", "goal", "words", "used", "limit", "started", "quiet", "cost",
                        "activity", "where"},
        board.Landing: {"id", "url", "number", "after", "reason"},
        board.Plan: {"name", "path", "cells", "merged", "cost"},
    }
    for cls, names in expected.items():
        assert dataclasses.is_dataclass(cls)
        assert cls.__dataclass_params__.frozen
        assert {f.name for f in dataclasses.fields(cls)} == names


def test_load_reads_only_the_database_and_worker_json(home, monkeypatch):
    def _db_files():
        return [(p.name, p.read_bytes() if p.exists() else b"") for p in
                (home / "factory.db", home / "factory.db-wal")]

    db = _db(home, [_task("demo-t01")])
    db.conn.commit()
    _worker(home)
    before = _db_files()
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: calls.append(args))
    result = board.load(db, home, True, NOW)
    assert isinstance(result, board.Board)
    assert not calls                                    # no git and no gh
    assert _db_files() == before                        # and no write to the database
    assert not result.needs and not result.running and not result.landing
    assert list(result.next) == ["demo-t01"]             # queued, with no dependencies
    assert result.budget == 20.0


# ---------------------------------------------------------------- the lights


def test_the_worker_light(home):
    db = _db(home, [_task("demo-t01")])
    result = board.load(db, home, True, NOW)
    assert result.worker.state == "off"                 # no worker.json
    assert result.worker.words == "Worker off"
    assert result.budget is None

    _worker(home)                                       # a live worker runs
    result = board.load(db, home, True, NOW)
    assert result.worker.state == "on"
    assert result.worker.words == "Worker running"
    assert "3 PRs wait for a merge" in result.worker.detail
    assert result.budget == 20.0

    _worker(home, pid=_dead_pid())                      # its process is gone
    result = board.load(db, home, True, NOW)
    assert result.worker.state == "bad"
    assert result.worker.words == "Worker stopped working"


def test_the_landing_light(home):
    db = _db(home, [_task("demo-t01")])
    assert board.load(db, home, False, NOW).landing_light is None    # without land:

    result = board.load(db, home, True, NOW)
    assert result.landing_light.state == "off"
    assert result.landing_light.words == "Landing off"

    _cache(db, instances={"devbox": _instance("devbox", "devbox")})
    result = board.load(db, home, True, NOW)
    assert result.landing_light.state == "on"
    assert result.landing_light.words == "Landing on"
    assert "devbox" in result.landing_light.detail
    assert "green" in result.landing_light.detail

    _cache(db, instances={"devbox": _instance("devbox", "devbox", checked=-2700,
                                              stopped_at=_at(-2700),
                                              stop_reason="PipelineError: git worktree add failed")})
    result = board.load(db, home, True, NOW)
    assert result.landing_light.state == "bad"
    assert result.landing_light.words == "Landing stopped"


# ---------------------------------------------------------------- needs


def test_a_crashed_land_is_one_landing_need(home):
    db = _db(home, [_task("open-t01")])
    db.update("open-t01", status="pr_open", candidate_sha=HEAD, pr_url="https://github.test/pr/242")
    _cache(db, instances={"devbox": _instance("devbox", "devbox", checked=-2700,
                                             stopped_at=_at(-2700),
                                             stop_reason="PipelineError: git worktree add failed")})
    result = board.load(db, home, True, NOW)
    # the waiting pull request folds into the same entry: one landing need, from the stop
    assert [need.key for need in result.needs] == ["landing"]
    need = result.needs[0]
    assert need.command == "factory land --watch"
    assert "PipelineError" not in need.reason     # one sentence, without the exception class
    assert "git worktree add failed" in need.reason
    assert "\n" not in need.reason
    assert need.full == "PipelineError: git worktree add failed"   # the recorded stop reason


def test_the_newest_stop_gives_the_reason_and_a_live_land_hides_it(home):
    db = _db(home)
    older = _instance("slow", "slowbox", checked=-5 * 3600, stopped_at=_at(-5 * 3600),
                      stop_reason="PipelineError: the first land crashed")
    newer = _instance("new", "newbox", checked=-2700, stopped_at=_at(-2700),
                      stop_reason="PipelineError: git worktree add failed")
    _cache(db, instances={"slow": older, "new": newer})
    result = board.load(db, home, True, NOW)
    assert [need.key for need in result.needs] == ["landing"]
    assert "git worktree add failed" in result.needs[0].reason
    assert "first land crashed" not in result.needs[0].reason

    live = _instance("live", "livebox")
    _cache(db, instances={"slow": older, "new": newer, "live": live})
    result = board.load(db, home, True, NOW)
    assert not result.needs                        # another land is landing: nothing is stuck
    assert result.landing_light.state == "on"
    assert "newbox" in result.landing_light.detail   # the stopped one is only in the light's detail


def test_the_trunk_is_first(home):
    db = _db(home, [_task("trunk-t01")])
    db.update("trunk-t01", status="failed", note="error: went wrong")
    _run(db, "trunk-t01", "build", outcome="error", started=-3660, ended=-3600)
    _cache(db, instances={"devbox": _instance("devbox", "devbox", trunk_state="red",
                                              failed=(("unit_tests", "https://github.test/checks/1"),))})
    result = board.load(db, home, True, NOW)
    keys = [need.key for need in result.needs]
    assert keys[0] == "trunk"
    assert "trunk-t01" in keys
    trunk = result.needs[0]
    assert "red at" in trunk.reason and "unit_tests" in trunk.reason
    assert "https://github.test/checks/1" in (trunk.url or "")   # failed checks keep their links


def test_failed_gone_and_conflicted_tasks_need_you(home):
    db = _db(home, [_task("failed-t01"), _task("gone-t01"), _task("conflict-t01")])
    note = "error: PipelineError: git worktree add failed\n\nThe worktree was left behind."
    db.update("failed-t01", status="failed", note=note)
    _run(db, "failed-t01", "build", outcome="error", started=-3660, ended=-3600)
    db.update("gone-t01", status="building", pid=_dead_pid(), progress="build#1 step 3/20")
    db.update("conflict-t01", status="conflict", base_ref="dev")
    _cache(db, instances={"devbox": _instance("devbox", "devbox")})   # a live land keeps landing quiet
    result = board.load(db, home, True, NOW)
    assert not result.running                      # its process is gone, not running
    needs = {need.key: need for need in result.needs}
    assert set(needs) == {"failed-t01", "gone-t01", "conflict-t01"}
    failed = needs["failed-t01"]
    assert "PipelineError" not in failed.reason
    assert "git worktree add failed" in failed.reason
    assert failed.full == note                       # the recorded note says more than its first line
    assert failed.command == "factory run failed-t01"
    assert needs["gone-t01"].reason == "Its process ended without a result"
    assert needs["gone-t01"].command == "factory status --refresh"
    assert needs["conflict-t01"].reason == "Conflicts with dev"
    assert needs["conflict-t01"].command == "factory run conflict-t01"


def test_needs_order_and_task_ages_come_from_the_last_run(home):
    db = _db(home, [_task("order-a-t01"), _task("order-b-t01"), _task("order-c-t01")])
    _cache(db, instances={"devbox": _instance("devbox", "devbox", checked=-2700,
                                             stopped_at=_at(-2700),
                                             stop_reason="PipelineError: land crashed")})
    db.update("order-a-t01", status="failed", note="error: went wrong")
    _run(db, "order-a-t01", "build", outcome="error", started=-10 * 3600 - 60, ended=-10 * 3600)
    _run(db, "order-a-t01", "build", outcome="error", started=-6 * 3600 - 60, ended=-6 * 3600)
    for tid in ("order-b-t01", "order-c-t01"):
        db.update(tid, status="failed", note="error: went wrong")
        _run(db, tid, "build", outcome="error", started=-1260, ended=-1200)
    # a refresh touches updated_at long after the runs ended: waiting starts at the last run's end
    db.conn.execute("UPDATE tasks SET updated_at=? WHERE id LIKE 'order-%'", (_at(-60),))
    db.conn.commit()
    result = board.load(db, home, True, NOW)
    assert [need.key for need in result.needs] == ["landing", "order-a-t01", "order-b-t01",
                                                  "order-c-t01"]
    assert _moment(result.needs[1].since) == _moment(_at(-6 * 3600))   # not tasks.updated_at


def test_pull_requests_split_between_needs_and_landing(home):
    db = _db(home, [_task("needs-t01"), _task("fixing-t01"), _task("waits-t01"),
                   _task("stale-t01"), _task("ci-t01")])
    db.update("needs-t01", status="pr_open", candidate_sha=HEAD, pr_url="https://github.test/pr/242")
    db.update("fixing-t01", status="pr_open", candidate_sha=HEAD, pr_url="https://github.test/pr/243")
    db.update("waits-t01", status="pr_open", candidate_sha=HEAD, pr_url="https://github.test/pr/244",
              stacked_on="fixing-t01")
    db.update("stale-t01", status="pr_open", candidate_sha="9" * 40, pr_url="https://github.test/pr/245")
    db.update("ci-t01", status="ci_failed", candidate_sha=HEAD, pr_url="https://github.test/pr/246")
    you = _record("needs-t01", HEAD, "you", code="review", pr_url="https://github.test/pr/242",
                  since=-2 * 3600, logins="pat", blocks=("stacked-t09",))
    fixing = _record("fixing-t01", HEAD, "fixing", pr_url="https://github.test/pr/243",
                     since=-3600, blocker="needs-t01", count=1, limit=3)
    waits = _record("waits-t01", HEAD, "waits", pr_url="https://github.test/pr/244", since=-1800,
                    reason="behind dev (land replays it)", blocked_by="fixing-t01")
    stale = _record("stale-t01", HEAD, "you", code="review", pr_url="https://github.test/pr/245",
                    since=-300, logins="pat")
    ci_fixing = _record("ci-t01", HEAD, "fixing", pr_url="https://github.test/pr/246",
                        since=-2400, blocker="the trunk", count=2, limit=3)
    _cache(db, tasks={"needs-t01": you, "fixing-t01": fixing, "waits-t01": waits,
                      "stale-t01": stale, "ci-t01": ci_fixing},
           instances={"devbox": _instance("devbox", "devbox")})
    result = board.load(db, home, True, NOW)
    needs = {need.key: need for need in result.needs}
    assert set(needs) == {"needs-t01"}              # state you needs you; a stale record does not
    need = needs["needs-t01"]
    assert need.reason == you.reason
    assert need.next_step == you.next_step
    assert need.url == "https://github.test/pr/242"
    assert tuple(need.blocks) == ("stacked-t09",)
    assert _moment(need.since) == _moment(you.since)
    landing = {entry.id: entry for entry in result.landing}
    assert set(landing) == {"fixing-t01", "waits-t01", "ci-t01"}   # land is fixing or waiting on
    assert "needs-t01" not in landing and "stale-t01" not in landing
    assert landing["fixing-t01"].url == "https://github.test/pr/243"
    assert str(landing["fixing-t01"].number).lstrip("#") == "243"
    assert landing["fixing-t01"].after is None
    assert landing["fixing-t01"].reason == fixing.reason
    assert landing["waits-t01"].after == "fixing-t01"      # the task it lands after
    assert landing["waits-t01"].reason == waits.reason


def test_without_land_every_open_pull_request_needs_you(home):
    db = _db(home, [_task("merge-t01"), _task("merge-t02")])
    db.update("merge-t01", status="pr_open", candidate_sha=HEAD, pr_url="https://github.test/pr/242")
    db.update("merge-t02", status="pr_open", candidate_sha=HEAD, pr_url="https://github.test/pr/243",
              stacked_on="merge-t01")
    _cache(db, tasks={"merge-t02": _record("merge-t02", HEAD, "fixing",
                                          pr_url="https://github.test/pr/243",
                                          since=-3600, blocker="the trunk", count=1, limit=3)})
    result = board.load(db, home, False, NOW)
    assert result.landing_light is None
    assert not result.landing
    needs = {need.key: need for need in result.needs}
    assert set(needs) == {"merge-t01", "merge-t02"}     # merging is yours, record or no record
    assert "review" in needs["merge-t01"].next_step.lower()
    assert "merge" in needs["merge-t01"].next_step.lower()
    assert "merge-t01" in needs["merge-t02"].next_step   # after the task it is stacked on


# ---------------------------------------------------------------- running


def test_running_follows_the_step_it_is_on(home):
    db = _db(home, [_task("step-t01", goal="Write the board"),
                   _task("step-t02", goal="Run the gates"),
                   _task("step-t03", goal="Review the code")])
    db.update("step-t01", status="building", pid=os.getpid(),
              progress="test#1 step 2/20 · 5k in / 1k out · $0.012",
              activity="[test#1] → run(command=uv run pytest -q tests/test_board.py)",
              heartbeat_at=_at(-90), started_at=_at(-420), cost_usd=0.30)
    _run(db, "step-t01", "test", step="test", started=-420)
    db.update("step-t02", status="verifying", pid=os.getpid(), progress="gates#1 verifying")
    _run(db, "step-t02", "verify", step="gates", started=-300)
    db.update("step-t03", status="reviewing", pid=os.getpid(), progress="review#1 thinking")
    result = board.load(db, home, True, NOW)
    running = {r.id: r for r in result.running}
    assert set(running) == {"step-t01", "step-t02", "step-t03"}
    first = running["step-t01"]
    assert first.words == "Writing tests"          # the step it is on, although the status is building
    assert first.used == 2 and isinstance(first.used, int)
    assert first.limit == 20 and isinstance(first.limit, int)
    assert first.activity == "Running uv run pytest -q tests/test_board.py"
    assert first.goal == "Write the board"
    assert first.cost == pytest.approx(0.30)
    assert _moment(first.started) == _moment(_at(-420))
    assert first.quiet == 90
    assert first.where is None
    second = running["step-t02"]
    assert second.words == "Running the gates"
    assert second.used is None and second.limit is None
    assert running["step-t03"].words == "Reviewing"     # no unfinished run: the status gives the words


@pytest.mark.parametrize("role,step,expected", [
    ("plan", "plan", "Planning"),
    ("test", "test", "Writing tests"),
    ("build", "build", "Building"),
    ("resolve", "fixer", "Fixing"),
    ("build", "fix", "Fixing"),
    ("resolve", "resolve", "Resolving conflicts"),
    ("review", "review", "Reviewing"),
    ("verify", "gates", "Running the gates"),
    ("build", "security", "Checking security"),
    ("verify", "verify", "Verifying"),
    ("pr", "pr", "Opening the pull request"),
    ("review", "fix-review", "Reviewing the fix"),
    ("build", "ci-fix", "Ci fix"),
    ("land", None, "Reviewing to land"),
])
def test_a_running_task_s_words_follow_the_step_table(home, role, step, expected):
    db = _db(home, [_task("step-t01")])
    db.update("step-t01", status="building", pid=os.getpid())
    _run(db, "step-t01", role, step=step, started=-60)
    result = board.load(db, home, True, NOW)
    assert result.running[0].words == expected


def test_a_live_claim_runs_elsewhere_and_a_silent_one_counts_for_next(home):
    db = _db(home, [_task("claimed-t01"), _task("silent-t01"), _task("ready-t01"),
                   _task("blocked-t01", deps=["ready-t01"])])
    db.update("claimed-t01", claim=_claim())                       # another board's live claim
    db.update("silent-t01", claim=_claim(dt.datetime.now(dt.timezone.utc)
                                        - dt.timedelta(seconds=claims.TTL + 60)))
    result = board.load(db, home, True, dt.datetime.now(dt.timezone.utc))
    running = {r.id: r for r in result.running}
    assert set(running) == {"claimed-t01"}
    assert running["claimed-t01"].where == "devbox-b"
    assert result.next == ["silent-t01", "ready-t01"]    # a run takes a silent claim over, in plan order
    assert "claimed-t01" not in result.next              # and cannot start a claimed task
    assert "blocked-t01" not in result.next              # nor one whose dependency is unmet


def test_todays_spend_and_the_workers_budget(home, monkeypatch):
    """Keep the run ten minutes earlier in the same UTC day, even just after midnight."""
    real_datetime = dt.datetime
    midday = real_datetime.now(dt.timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)

    class Today(real_datetime):
        @classmethod
        def now(cls, tz=None):
            return midday.astimezone(tz) if tz is not None else midday.replace(tzinfo=None)

    monkeypatch.setattr(dt, "datetime", Today)
    db = _db(home, [_task("spend-t01")])
    run_id = db.start_run("spend-t01", "build", 0)
    db.finish_run(run_id, "committed", "", HEAD)
    db.conn.execute("UPDATE runs SET started_at=?, ended_at=?, cost_usd=? WHERE id=?",
                    (_real(-600), _real(-540), 1.25, run_id))
    db.conn.commit()
    _worker(home, budget=20.0)
    result = board.load(db, home, True, dt.datetime.now(dt.timezone.utc))
    assert result.spent == pytest.approx(1.25)
    assert result.budget == 20.0


# ---------------------------------------------------------------- wording: sentence


@pytest.mark.parametrize("text,reason,full", [
    ("PipelineError: git worktree add failed", "git worktree add failed", ""),
    ("error: the pull request is gone", "The pull request is gone", ""),
    ("Waiting on the worker:", "Waiting on the worker", ""),
    ("", "No reason was recorded.", ""),
    ("unit tests failed\nand the log says more", "Unit tests failed",
     "unit tests failed\nand the log says more"),
    ("gates failed: unit_tests: 3 tests failed\n\n### unit_tests\n3 tests failed",
     "Gates failed: unit_tests: 3 tests failed",
     "gates failed: unit_tests: 3 tests failed\n\n### unit_tests\n3 tests failed"),
])
def test_sentence_gives_one_reason_and_keeps_the_rest(text, reason, full):
    assert board.sentence(text) == (reason, full)


@pytest.mark.parametrize("text,reason", [
    ("cargo test failed", "Cargo test failed"),
    ("git fetch failed", "git fetch failed"),
    ("gh pr view failed", "gh pr view failed"),
    ("factory run failed", "factory run failed"),
    ("uv run pytest failed", "uv run pytest failed"),
    ("src/file.rs has conflicts", "src/file.rs has conflicts"),
    ("some_var broke", "some_var broke"),
    ("v1.2 broke", "v1.2 broke"),
])
def test_sentence_keeps_program_names_as_they_are(text, reason):
    assert board.sentence(text) == (reason, "")


def test_sentence_names_the_program_that_failed():
    text = "git push -q origin HEAD:refs/heads/dev: fatal: Unable to read current user"
    assert board.sentence(text) == ("git push failed: Unable to read current user", text)


def test_sentence_cuts_a_long_reason_at_a_word():
    text = " ".join(["Boards"] * 40)
    reason, full = board.sentence(text)
    assert reason.endswith("…")
    assert len(reason) <= 201
    cut = reason[:-1].rstrip()
    assert text.startswith(cut)
    assert text[len(cut):len(cut) + 1] == " "     # the cut lands on a word
    assert full == text


# ---------------------------------------------------------------- wording: activity


@pytest.mark.parametrize("text,words", [
    ("→ read_file(path=src/greet.txt)", "Reading src/greet.txt"),
    ("→ list_dir(path=tests)", "Listing tests"),
    ("→ grep(pattern=board)", "Searching for board"),
    ("→ git_diff(base=dev)", "Reading the diff"),
    ("→ write_file(path=src/main.rs)", "Editing src/main.rs"),
    ("→ edit_file(path=src/main.rs, old=x, new=y)", "Editing src/main.rs"),
    ("→ run(command=cargo test -p demo-node)", "Running cargo test -p demo-node"),
])
def test_activity_names_what_the_model_is_doing(text, words):
    assert board.activity(text) == words


def test_activity_reads_results_and_skips_stage_lines():
    assert board.activity("← read_file: 12 lines of a log") == "Thinking"
    assert not board.activity("[stage] building (build #1)")


def test_activity_names_another_tool_by_its_name():
    assert board.activity("→ todo_write(x=1)").lower().replace("_", " ") == "todo write"


# ---------------------------------------------------------------- wording: outcome


@pytest.mark.parametrize("role,step,outcome,report,sha,expected", [
    ("test", None, "committed", "", None, "Wrote the tests"),
    ("build", None, "committed", "", None, "Committed"),
    ("resolve", None, "committed", "", None, "Committed"),
    ("build", None, "no-changes", "", None, "Changed nothing"),
    ("test", None, "not-red", "", None, "The tests already passed"),
    ("test", None, "fixture-check-failed", "", None, "A fixture check failed"),
    ("test", None, "out-of-scope", "", None, "Wrote outside the tests"),
    ("test", None, "corrected", "", None, "Corrected the tests"),
    ("test", None, "kept", "", None, "Kept the tests"),
    ("build", None, "unfinished", "", None, "Ran out of steps"),
    ("build", None, "stopped", "", None, "Stopped"),
    ("review", None, "APPROVE", "", None, "Approved"),
    ("review", None, "APPROVE (step limit)", "", None, "Approved, at its step limit"),
    ("review", None, "CHANGES", "", None, "Asked for changes"),
    ("verify", None, "pass", "", None, "Passed"),
    ("verify", None, "report", "The tests passed at step 12.", None, "Wrote the summary"),
    ("pr", None, "opened", "https://github.test/pr/242", "1a2b3c", "Opened #242"),
    ("land", None, "merge", "", None, "Cleared to land"),
    ("land", None, "hold", "", None, "Held"),
    ("build", None, "merge-conflicts", "", None, "Merge conflicts"),
])
def test_outcome_gives_the_run_s_words(home, role, step, outcome, report, sha, expected):
    db = _db(home, [_task("word-t01")])
    run = _run(db, "word-t01", role, outcome=outcome, step=step, report=report, sha=sha)
    assert board.outcome(run) == expected


def test_outcome_names_the_first_failed_gate(home):
    db = _db(home, [_task("word-t01")])
    report = ("| Gate | Result | Detail |\n|---|---|---|\n"
              "| verification | PASS | commands=3 tests=5 |\n"
              "| unit_tests | FAIL | 3 tests failed |\n"
              "| e2e_tests | FAIL | no tests to run |")
    run = _run(db, "word-t01", "verify", outcome="fail", step="gates", report=report)
    words = board.outcome(run)
    assert words.lower().replace("_", " ").startswith("unit tests")
    assert words.endswith("failed")
    assert "e2e" not in words.lower()


def test_outcome_reads_the_reason_from_an_error_report(home):
    db = _db(home, [_task("word-t01")])
    run = _run(db, "word-t01", "build", outcome="error",
               report="PipelineError: git worktree add failed")
    words = board.outcome(run)
    assert "PipelineError" not in words
    assert "git worktree add failed" in words
