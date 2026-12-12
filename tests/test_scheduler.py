"""One plan, one run, one PR per task: the plan scheduler."""

import datetime as dt
import io
import json
import os
import re

import pytest

from factory import claims, scheduler
from factory.contracts import parse_text
from factory.db import open_db
from conftest import TASK, plan_text
from test_spec_chapters_01_02 import chapter_02_acceptance

THREE = TASK + """- id: demo-t03
  goal: "An independent third thing"
  spec_refs: []
  depends_on: []
  non_goals: []
  acceptance: ["Third thing done"]
  verification: ["true"]
  risk: low
"""
IDS = ["demo-t01", "demo-t02", "demo-t03"]


class FakeProc:
    """A child run that finishes after `ticks` polls and leaves `status` (and cost) in the db."""
    def __init__(self, db, tid, status, ticks, cost):
        self.db, self.tid, self.status, self.ticks, self.cost = db, tid, status, ticks, cost
        self.returncode = None
        self.stderr = None
        db.update(tid, status="building")

    def poll(self):
        self.ticks -= 1
        if self.ticks > 0:
            return None
        pr = self.status == "pr_open"
        self.db.update(self.tid, status=self.status, cost_usd=self.cost, candidate_sha=f"sha-{self.tid}" if pr else None,
                       pr_url=f"https://github.test/{self.tid}" if pr else None)
        self.returncode = 0
        return 0


@pytest.fixture
def db(tmp_path):
    d = open_db(tmp_path)
    d.sync({t.id: t for t in parse_text(plan_text(THREE), "docs/plans/demo/demo.md")})
    return d


def _run(db, plan, outcomes=None, ticks=2, cost=0.5, max_loops=60, on_loop=lambda n: None):
    launched, peak = [], [0]
    loops = [0]

    def launch(tid, args):
        launched.append((tid, args))
        return FakeProc(db, tid, (outcomes or {}).get(tid, "pr_open"), ticks, cost)

    def sleep(_):
        loops[0] += 1
        on_loop(loops[0])
        peak[0] = max(peak[0], sum(1 for r in db.tasks() if r["status"] == "building"))
        if loops[0] > max_loops:
            raise KeyboardInterrupt

    results = scheduler.run(db, plan, launch, clock=lambda: loops[0] * 10.0, sleep=sleep)
    return results, launched, peak[0]


def test_one_run_gives_a_pr_per_task_with_dependents_stacked(db, capsys):
    results, launched, peak = _run(db, scheduler.Plan(name="demo", tasks=IDS, parallel=1))
    assert [t for t, _ in launched] == ["demo-t01", "demo-t02", "demo-t03"]   # t02 starts on t01's open PR
    assert peak == 1
    assert results == {t: "pr_open" for t in IDS}
    out = capsys.readouterr().out
    assert "start  demo-t02" in out and "stacked on demo-t01" in out and "https://github.test/demo-t03" in out
    summary = scheduler.summary(db, scheduler.Plan(name="demo", tasks=IDS))
    assert summary.splitlines()[0] == "plan demo  ◆◆◆  0/3 merged · 3 PR open · $1.50"
    assert summary.index("https://github.test/demo-t01\n") < summary.index("https://github.test/demo-t02\n")


def test_independent_tasks_run_in_parallel(db):
    _, launched, peak = _run(db, scheduler.Plan(name="demo", tasks=IDS, parallel=3))
    assert [t for t, _ in launched][:2] == ["demo-t01", "demo-t03"] and peak == 2


def test_a_failure_blocks_only_its_dependents(db):
    results, launched, _ = _run(db, scheduler.Plan(name="demo", tasks=IDS, parallel=2), outcomes={"demo-t01": "failed"})
    assert results == {"demo-t01": "failed", "demo-t03": "pr_open"}
    summary = scheduler.summary(db, scheduler.Plan(name="demo", tasks=IDS))
    assert "demo-t02" in summary and "waits for demo-t01 (failed)" in summary
    chapter_02_acceptance()   # factory-spec-t01: docs/spec/02-spec.txt meets its acceptance criteria


def test_rerun_keeps_prs_and_holds_and_retries_failures_once(db):
    db.update("demo-t03", status="pr_open", candidate_sha="x", pr_url="u")
    db.update("demo-t02", status="abandoned", note="hold")
    db.update("demo-t01", status="failed", note="earlier run")
    results, launched, _ = _run(db, scheduler.Plan(name="demo", tasks=IDS), outcomes={"demo-t01": "failed"})
    assert [t for t, _ in launched] == ["demo-t01"] and results == {"demo-t01": "failed"}   # not looped


def test_manual_tasks_are_reported_not_run(db):
    plan = scheduler.Plan(name="demo", tasks=IDS, manual={"demo-t03": "no e2e path; run it by hand"})
    _, launched, _ = _run(db, plan)
    assert "demo-t03" not in [t for t, _ in launched]
    assert "manual: no e2e path; run it by hand" in scheduler.summary(db, plan)


def test_dependents_wait_for_a_dependency_running_elsewhere(db):
    db.update("demo-t01", status="building")
    db.claim("demo-t01", os.getpid())                 # live, started by another `factory run`

    def finish(n):
        if n == 3:
            db.update("demo-t01", status="pr_open", candidate_sha="sha", pr_url="u")
    _, launched, _ = _run(db, scheduler.Plan(name="demo", tasks=IDS, parallel=3), on_loop=finish)
    assert [t for t, _ in launched] == ["demo-t03", "demo-t02"]


def test_network_and_flags_pass_through_to_children(db):
    plan = scheduler.Plan(name="demo", tasks=IDS, parallel=2, network_for=("demo-t03",),
                          child_args=["--max-attempts", "2", "--max-cost", "3.0"])
    _, launched, _ = _run(db, plan)
    args = dict(launched)
    assert args["demo-t01"] == ["--max-attempts", "2", "--max-cost", "3.0"]
    assert args["demo-t03"] == ["--max-attempts", "2", "--max-cost", "3.0", "--network"]


def test_a_plan_run_passes_its_flow_to_each_task(db):
    from argparse import Namespace
    from factory.cli import _child_args

    args = _child_args(Namespace(base=None, model=None, skip_gates=None, max_cost=None, flow="careful",
                                 max_attempts=2, network=False, no_sandbox=False, no_pr=False,
                                 full_e2e=False, notify=False))
    plan = scheduler.Plan(name="demo", tasks=IDS, parallel=3, child_args=args)
    _, launched, _ = _run(db, plan)
    for _, child in launched:
        assert child == ["--flow", "careful", "--max-attempts", "2"]


def test_default_launch_runs_quiet_child_factory(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(scheduler.subprocess, "Popen", lambda argv, **kw: seen.update(argv=argv, kw=kw))
    scheduler.default_launch(tmp_path)("demo-t01", ["--network"])
    assert seen["argv"][1:] == ["-m", "factory.cli", "run", "demo-t01", "--quiet", "--network"]
    assert seen["kw"]["cwd"] == tmp_path and seen["kw"]["start_new_session"] is True


def test_a_pr_with_conflicts_runs_again_to_resolve_them(db):
    db.update("demo-t03", status="conflict", candidate_sha="x", pr_url="u", note="its PR conflicts with main")
    db.update("demo-t01", status="pr_open", candidate_sha="y", pr_url="v")
    results, launched, _ = _run(db, scheduler.Plan(name="demo", tasks=IDS))
    assert [t for t, _ in launched] == ["demo-t02", "demo-t03"] and results["demo-t03"] == "pr_open"


def test_a_pr_whose_ci_fails_runs_again_to_fix_it_and_its_dependents_wait(db):
    db.update("demo-t01", status="ci_failed", candidate_sha="y", pr_url="v", note="CI fails on its head: rust fmt")
    db.update("demo-t03", status="pr_open", candidate_sha="x", pr_url="u")
    assert db.readiness("demo-t02") == "waits for demo-t01 (ci_failed)"     # nothing stacks on a red PR
    results, launched, _ = _run(db, scheduler.Plan(name="demo", tasks=IDS))
    assert [t for t, _ in launched] == ["demo-t01", "demo-t02"] and results["demo-t01"] == "pr_open"


def test_dependents_wait_while_changes_are_requested(db):
    db.update("demo-t01", status="changes_requested", candidate_sha="y", pr_url="v",
              note="a review requests changes (@alice): `factory run demo-t01` addresses them")
    db.update("demo-t03", status="pr_open", candidate_sha="x", pr_url="u")
    assert db.readiness("demo-t02") == "waits for demo-t01 (changes_requested)"
    summary = scheduler.summary(db, scheduler.Plan(name="demo", tasks=IDS))
    assert "v" in summary and "@alice" in summary


def test_a_pr_with_requested_changes_runs_again_to_address_them(db):
    db.update("demo-t01", status="changes_requested", candidate_sha="y", pr_url="v",
              note="a review requests changes (@alice): `factory run demo-t01` addresses them")
    db.update("demo-t03", status="pr_open", candidate_sha="x", pr_url="u")
    assert db.readiness("demo-t02") == "waits for demo-t01 (changes_requested)"
    results, launched, _ = _run(db, scheduler.Plan(name="demo", tasks=IDS))
    assert [t for t, _ in launched] == ["demo-t01", "demo-t02"] and results["demo-t01"] == "pr_open"


# --------------------------------------------------------------- claims (devbox-t11)

def _a_claim(when=None, host="devbox-b", board="0ee33bad3f7c"):
    """Another board's recorded claim, as a refresh writes it from its block on a draft PR."""
    when = dt.datetime.now(dt.timezone.utc) if when is None else when
    since = when.isoformat(timespec="seconds") if isinstance(when, dt.datetime) else str(when)
    return json.dumps({"board": board, "host": host, "kind": "build", "since": since,
                       "heartbeat": since, "url": "https://github.test/pr/9"}, separators=(",", ":"))


def test_a_recorded_claim_names_its_holder_until_it_goes_silent(db):
    """What the test below builds on: a recorded claim — the JSON a refresh writes for another
    board's claim block — makes readiness name the holder while its heartbeat is within claims.TTL,
    and offer the claim to a run once the heartbeat is older."""
    db.update("demo-t01", claim=_a_claim())
    assert db.readiness("demo-t01").startswith("claimed on devbox-b since")
    silent = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=claims.TTL + 60)
              ).isoformat(timespec="seconds")
    db.update("demo-t01", claim=_a_claim(when=silent))
    assert db.readiness("demo-t01").startswith("claim on devbox-b silent since")


class LostClaim:
    """A child that lost its claim race: it exits 75 — as claims.ClaimLost does — leaving its task
    queued on the board with the claim's note."""

    def __init__(self, db, tid, note):
        self.db, self.tid, self.note = db, tid, note
        self.returncode, self.stderr = None, io.StringIO(note + "\n")

    def poll(self):
        if self.returncode is None:
            self.db.update(self.tid, note=self.note, progress=None)
            self.returncode = 75
        return self.returncode


def test_a_plan_run_skips_tasks_claimed_elsewhere(db, capsys):
    """A task whose recorded claim heartbeats within claims.TTL — another board's live claim — is
    never started by a plan run: it is left where it was, its dependents wait, and the run's summary
    marks it `claimed on HOST`. A claim older than claims.TTL is startable, so the plan run starts
    that task and takes the claim over; a child that exits 75 is logged `claimed TASK: NOTE` and is
    not started again in the same run."""
    db.update("demo-t01", claim=_a_claim())                   # devbox-b holds demo-t01, heartbeating now
    results, launched, _ = _run(db, scheduler.Plan(name="demo", tasks=IDS, parallel=3))
    assert [t for t, _ in launched] == ["demo-t03"]          # t01 is held by the claim; t02 waits for it
    assert results == {"demo-t03": "pr_open"}
    out = capsys.readouterr().out
    assert "start  demo-t01" not in out
    summary = scheduler.summary(db, scheduler.Plan(name="demo", tasks=IDS))
    assert "claimed on devbox-b" in summary                   # the summary marks each such task

    # A claim older than claims.TTL no longer holds the task: the plan run starts it, taking the
    # claim over, and the dependent stacks on the PR that run opens.
    silent = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=claims.TTL + 60)
              ).isoformat(timespec="seconds")
    db.update("demo-t01", claim=_a_claim(when=silent))
    results, launched, _ = _run(db, scheduler.Plan(name="demo", tasks=IDS, parallel=3))
    assert [t for t, _ in launched] == ["demo-t01", "demo-t02"]
    assert results == {"demo-t01": "pr_open", "demo-t02": "pr_open"}

    # A child that exits 75 — a race the refresh hadn't seen — is logged as the claim it lost, and
    # counts as neither refused nor failed: the plan run does not start the task again in this run.
    db.update("demo-t01", status="queued", claim=None, pr_url=None, candidate_sha=None, note=None)
    seen, note = [], "claimed by devbox-b since 10:00 UTC: https://github.test/pr/9"

    def lost(tid, args):
        seen.append(tid)
        return LostClaim(db, tid, note)

    capsys.readouterr()
    scheduler.run(db, scheduler.Plan(name="demo", tasks=IDS, parallel=3), lost,
                  clock=lambda: 0.0, sleep=lambda _: None)
    out = capsys.readouterr().out
    assert seen == ["demo-t01"]                              # started once, never again in this run
    assert db.task("demo-t01")["status"] == "queued"        # neither refused into a hold nor failed
    assert re.search(rf"claimed\s+demo-t01: {re.escape(note)}", out)
