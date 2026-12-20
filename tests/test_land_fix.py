"""factory land starts fixes for what blocks a PR (land-fix-t03).

A task in a selected plan whose PR is blocked by a conflict with the trunk, a failing check or
the lander's hold gets `factory run TASK --flow fix` started for it: up to land.fix_parallel
fixes running at once, each with land.fix_max_cost as its budget, at most land.max_fixes fixes
per task between fresh builds. Past that, the PR waits for a human.
"""

import json
import os
import shutil
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage

from conftest import git, plan_text
from factory import agents, cli, config as C, land, scheduler
from factory.cli import main
from factory.contracts import parse_text
from factory.db import open_db

from fake_model import call, scripts
from test_dev_lifecycle import TODAY, LifecycleModel
from test_land import GREEN, _check, _github, _live_pr, _passing_gates, _scripted_lander

TRUNK = "main"
SANDBOX = [] if shutil.which("bwrap") else ["--no-sandbox"]
IDS = ("demo-t01", "demo-t02", "demo-t03", "demo-t04", "demo-t05")

# A land config with no CI required on the trunk, so a pass never waits on the trunk's checks.
FIX_CONFIG = ("trunk: main\n"
              "land:\n"
              "  release: release\n"
              "  require_checks: false\n")


def _contract(tid, risk="low"):
    return (f"- id: {tid}\n"
            f"  goal: \"Goal for {tid}\"\n"
            "  spec_refs: []\n"
            "  depends_on: []\n"
            "  non_goals: []\n"
            "  acceptance: [\"Done\"]\n"
            "  verification: [\"true\"]\n"
            f"  risk: {risk}\n")


PLAN_BODY = "".join(_contract(tid) for tid in IDS)


@pytest.fixture
def fix_land(repo, home, fake_gh, monkeypatch):
    """A repo with land configured, one plan of five tasks on the board, and a PR per task."""
    monkeypatch.chdir(repo)
    (repo / ".factory/config.yaml").write_text(FIX_CONFIG)
    (repo / "docs/plans/demo/demo.md").write_text(plan_text(PLAN_BODY))
    db = open_db(home)
    for task in parse_text(plan_text(PLAN_BODY), "docs/plans/demo/demo.md"):
        db.upsert_task(task)
    return repo


# ------------------------------------------------------------------ blocked tasks on the board

def _board(home, tid, *, status, land_fixes, land_hold=None, note=None, pid=None):
    """One PR's board row at a given fix count, blocked or not."""
    db = open_db(home)
    db.update(tid, status=status, land_fixes=land_fixes, land_hold=land_hold, note=note, pid=pid)
    return db.task(tid)


def _conflict(repo, home, fake_gh, tid, land_fixes=0):
    """A PR the board and GitHub both say conflicts with the trunk."""
    head, url = _live_pr(repo, home, fake_gh, tid)
    state = _github(fake_gh)
    state["prs"][f"factory/{tid}"]["mergeable"] = "CONFLICTING"
    fake_gh.write_text(json.dumps(state))
    _board(home, tid, status="conflict", land_fixes=land_fixes,
           note=f"its PR conflicts with {TRUNK}: `factory run {tid}` resolves it")
    return head, url


def _ci_failed(repo, home, fake_gh, tid, land_fixes=0, pid=None):
    """A PR whose head fails the factory's own CI, at the candidate the factory pushed."""
    head, url = _live_pr(repo, home, fake_gh, tid)
    state = _github(fake_gh)
    state["prs"][f"factory/{tid}"]["statusCheckRollup"] = [_check("fmt", "FAILURE"), _check("tests")]
    fake_gh.write_text(json.dumps(state))
    _board(home, tid, status="ci_failed", land_fixes=land_fixes, pid=pid,
           note=f"CI fails on its head: factory / fmt: `factory run {tid}` fixes it")
    return head, url


def _held(repo, home, fake_gh, tid, land_fixes=0):
    """A PR the lander held at its head: changes_requested with a land_hold on the board."""
    head, url = _live_pr(repo, home, fake_gh, tid)
    db = open_db(home)
    run_id = db.start_run(tid, "land", db.task(tid)["attempts"], step="review")
    db.finish_run(run_id, "hold", "src/example.py:1: fix this finding.", sha=head)
    _board(home, tid, status="changes_requested", land_fixes=land_fixes, land_hold=run_id,
           note="the lander holds this PR")
    return head, url


def _human(repo, home, fake_gh, tid):
    """A PR a human review blocks: changes_requested with no land_hold, so no fix."""
    head, url = _live_pr(repo, home, fake_gh, tid)
    _board(home, tid, status="changes_requested", land_fixes=0, land_hold=None,
           note="a review requests changes (@alice)")
    return head, url


class Child:
    """A finished detached child, as Popen reports one: its exit code, and its pid."""

    def __init__(self, code, pid):
        self.returncode, self.pid = code, pid

    def poll(self):
        return self.returncode


class Running:
    """A fix child that stays running until the test finishes it, as a detached process does."""

    def __init__(self, tid, pid, home, fake_gh):
        self.tid, self.pid, self.home, self.fake_gh = tid, pid, home, fake_gh
        self.code = None
        open_db(home).update(tid, pid=pid)          # the child claims the board's pid slot

    def poll(self):
        return self.code

    def finish(self):
        """The fix flow pushed a new head and CI is green on it: ready to be judged afresh."""
        self.code = 0
        head = open_db(self.home).task(self.tid)["candidate_sha"]
        state = _github(self.fake_gh)
        state["prs"][f"factory/{self.tid}"].update(
            {"headRefOid": head, "commits": [{"oid": head}], "mergeable": "MERGEABLE",
             "mergeStateStatus": "CLEAN", "statusCheckRollup": list(GREEN)})
        self.fake_gh.write_text(json.dumps(state))
        open_db(self.home).update(self.tid, status="pr_open", note=None, pid=None)


def _launches(monkeypatch, home, pid=999999, child=None):
    """Land's fix children run in-process, through the launch hook the plan scheduler's tests use.
    Each launch records (task, args); a task's child claims the board's pid slot as a real
    `factory run` child would. `child` makes the child object, so a test can keep one running."""
    launched = []

    def default_launch(root):
        def launch(task_id, args):
            if child is None:
                open_db(home).update(task_id, pid=pid)
                kid = Child(0, pid)
            else:
                kid = child(task_id)
            launched.append((task_id, args))
            return kid
        return launch

    monkeypatch.setattr(scheduler, "default_launch", default_launch)
    return launched


def _rows(home):
    return {tid: open_db(home).task(tid) for tid in IDS}


# ------------------------------------------------------------- one pass starts a fix per blocker

def test_land_starts_a_fix_for_each_blocker(fix_land, home, fake_gh, monkeypatch, capsys):
    """After its landings, one pass starts a fix for every blocked task of the selected plans: a
    conflict, a failing check and the lander's hold each launch `factory run TASK --flow fix
    --quiet --max-cost FIX_MAX_COST --max-attempts 2` in the checkout, increment land_fixes, and
    log `TASK: fixing BLOCKER (pid N)`. A human review's changes_requested blocks no fix."""
    (fix_land / ".factory/config.yaml").write_text(FIX_CONFIG + "  fix_parallel: 3\n")
    launched = _launches(monkeypatch, home)
    _conflict(fix_land, home, fake_gh, "demo-t01")            # a conflict with the trunk
    _ci_failed(fix_land, home, fake_gh, "demo-t02")           # a failing check
    _held(fix_land, home, fake_gh, "demo-t03")                # the lander's hold
    _human(fix_land, home, fake_gh, "demo-t04")               # a human review: no fix
    _live_pr(fix_land, home, fake_gh, "demo-t05")             # a ready PR: it lands
    head = open_db(home).task("demo-t05")["candidate_sha"]
    _passing_gates(home, "demo-t05", head)
    _scripted_lander(monkeypatch, "MERGE")

    capsys.readouterr()
    assert main(["land", "--no-sandbox"]) == 0
    text = "".join(capsys.readouterr())

    assert [tid for tid, _ in launched] == ["demo-t01", "demo-t02", "demo-t03"]   # plan order
    for _, args in launched:                                   # the contract's command line
        assert args[:2] == ["--flow", "fix"] and "--quiet" in args
        assert args[args.index("--max-cost") + 1] in ("3", "3.0")
        assert args[args.index("--max-attempts") + 1] == "2"
    # the pass lands what it can first, then starts the fixes
    assert text.index("demo-t05: landed on main") < text.index("demo-t01: fixing")
    assert "demo-t01: fixing a conflict with main (pid 999999)\n" in text
    assert "demo-t02: fixing failing CI (factory / fmt" in text
    assert "demo-t03: fixing the lander's hold (pid 999999)\n" in text

    rows = _rows(home)                                   # each fix counts once, the rest not at all
    assert [rows[tid]["land_fixes"] for tid in IDS] == [1, 1, 1, 0, 0]
    assert rows["demo-t01"]["status"] == "conflict" and rows["demo-t05"]["status"] == "merged"
    assert "demo-t04: fixing" not in text                        # a human review is not fixed


def test_land_respects_fix_parallel_and_skips_running_tasks(fix_land, home, fake_gh, monkeypatch,
                                                            capsys):
    """--watch land starts at most land.fix_parallel fixes and leaves a task with a live process
    on the board alone. Each pass reaps its finished children and logs `TASK: fix finished:
    STATUS`, and a fixed PR is judged afresh by a later pass once its CI is green: gates at the
    new head, then the lander."""
    children = []

    def make_child(tid):
        kid = Running(tid, os.getpid(), home, fake_gh)
        children.append(kid)
        return kid

    launched = _launches(monkeypatch, home, child=make_child)
    _conflict(fix_land, home, fake_gh, "demo-t01")            # fixed and landed afresh later
    _ci_failed(fix_land, home, fake_gh, "demo-t02")           # its child never finishes
    _held(fix_land, home, fake_gh, "demo-t03")                # deferred by the parallel cap
    _ci_failed(fix_land, home, fake_gh, "demo-t04", pid=os.getpid())   # running: never fixed
    _scripted_lander(monkeypatch, "MERGE")

    passes = []

    def stop(*_):
        passes.append(1)
        if len(passes) == 2:                      # the first pass's fixes have settled by now
            next(c for c in children if c.tid == "demo-t01").finish()
        if len(launched) >= 3 or len(passes) > 6:
            raise KeyboardInterrupt                # the third fix shows the freed slot

    # Keep the stop hook local to the CLI: patching time.sleep itself lets any background sleeper
    # advance `passes` and makes the parallel-cap assertions depend on unrelated thread timing.
    monkeypatch.setattr(cli, "time", SimpleNamespace(sleep=stop))
    capsys.readouterr()
    assert main(["land", "--watch", "--poll", "0.01", "--no-sandbox"]) == 0
    text = "".join(capsys.readouterr())

    # two fixes run at once (fix_parallel: 2); the running task never gets one
    assert [tid for tid, _ in launched] == ["demo-t01", "demo-t02", "demo-t03"]
    # a finished fix is reaped and logged before the slot it frees starts the next fix
    assert "demo-t01: fix finished: pr_open\n" in text
    assert text.index("demo-t01: fix finished: pr_open") < text.index("demo-t03: fixing")
    assert "demo-t02: fix finished" not in text                  # its child never finished
    # the fixed PR is judged afresh: gates at its head, then the lander merges it
    assert "demo-t01: landed on main" in text
    rows = _rows(home)
    assert rows["demo-t01"]["status"] == "merged"
    assert (rows["demo-t02"]["status"], rows["demo-t02"]["land_fixes"]) == ("ci_failed", 1)
    assert (rows["demo-t03"]["status"], rows["demo-t03"]["land_fixes"]) == ("changes_requested", 1)
    assert (rows["demo-t04"]["status"], rows["demo-t04"]["land_fixes"]) == ("ci_failed", 0)


def test_land_waits_to_fix_a_stacked_pr_until_its_dependency_has_an_open_pr(fix_land, home, fake_gh,
                                                                            monkeypatch, capsys):
    """While the PR below is mid-fix, `factory run` refuses its dependent, so land starts no fix for
    it and spends none of its land.max_fixes; once the dependency merges, the dependent gets its fix."""
    stacked = PLAN_BODY.replace("- id: demo-t02\n  goal: \"Goal for demo-t02\"\n  spec_refs: []\n  depends_on: []",
                                "- id: demo-t02\n  goal: \"Goal for demo-t02\"\n  spec_refs: []\n"
                                "  depends_on: [demo-t01]")
    assert stacked != PLAN_BODY
    (fix_land / "docs/plans/demo/demo.md").write_text(plan_text(stacked))
    db = open_db(home)
    for task in parse_text(plan_text(stacked), "docs/plans/demo/demo.md"):
        db.upsert_task(task)
    launched = _launches(monkeypatch, home)
    _live_pr(fix_land, home, fake_gh, "demo-t01")
    _board(home, "demo-t01", status="verifying", land_fixes=1)      # its own fix is still running
    _conflict(fix_land, home, fake_gh, "demo-t02")

    for _ in range(3):
        assert main(["land", "--no-sandbox"]) == 0
    assert launched == [] and open_db(home).task("demo-t02")["land_fixes"] == 0

    open_db(home).update("demo-t01", status="merged")
    capsys.readouterr()
    assert main(["land", "--no-sandbox"]) == 0
    assert [tid for tid, _ in launched] == ["demo-t02"]
    assert open_db(home).task("demo-t02")["land_fixes"] == 1


def test_land_stops_fixing_at_max_fixes(fix_land, home, fake_gh, monkeypatch, capsys):
    """A task stops getting fixes at land.max_fixes: still blocked, it takes the note `fixed N
    times by factory land: fix it by hand or factory run TASK`, one cap comment and one land
    handoff comment, and no further fixes. --dry-run prints `would fix: BLOCKER`, or the human's
    next step when a task waits for
    a human, and starts nothing. A fresh build resets the counter, as it does land_holds. An
    outstanding human review cannot erase a capped held task's marker and repeat its comment."""
    launched = _launches(monkeypatch, home)
    _conflict(fix_land, home, fake_gh, "demo-t01", land_fixes=2)      # already at max_fixes
    _ci_failed(fix_land, home, fake_gh, "demo-t02", land_fixes=1)      # one fix left
    _held(fix_land, home, fake_gh, "demo-t03", land_fixes=0)           # two fixes left
    _ci_failed(fix_land, home, fake_gh, "demo-t04", pid=os.getpid())   # running: never fixed
    reviewed_head, reviewed_url = _held(fix_land, home, fake_gh, "demo-t05", land_fixes=2)
    state = _github(fake_gh)                       # capped, lander-held, and human-reviewed
    state["prs"]["factory/demo-t05"]["reviews"] = [
        {"id": 1, "state": "CHANGES_REQUESTED", "commit_id": reviewed_head,
         "user": {"login": "you"}, "body": "A human also requested a change."}]
    fake_gh.write_text(json.dumps(state))

    real_comment = land.comment                   # a transient failure must not set the marker
    failed = []

    def fail_first_reviewed_comment(root, url, body):
        if url == reviewed_url and not failed:
            failed.append(1)
            return False
        return real_comment(root, url, body)

    monkeypatch.setattr(land, "comment", fail_first_reviewed_comment)

    # the config land accepts: max_fixes, fix_max_cost and fix_parallel, with their defaults
    cfg = C.parse({"trunk": "main", "land": {"release": "release"}})
    assert (cfg.land.max_fixes, cfg.land.fix_max_cost, cfg.land.fix_parallel) == (2, 3.0, 2)
    for key, value in (("max_fixes", -1), ("max_fixes", "two"), ("fix_max_cost", 0),
                        ("fix_parallel", 0), ("fix_parallel", "two")):
        with pytest.raises(C.ConfigError) as e:
            C.parse({"trunk": "main", "land": {"release": "release", key: value}})
        assert key in str(e.value)

    note01 = open_db(home).task("demo-t01")["note"]
    capsys.readouterr()
    assert main(["land", "--dry-run"]) == 0
    text = "".join(capsys.readouterr())
    dry_run = {line.split()[0]: line for line in text.splitlines() if line.startswith("demo-")}
    assert "needs you: Land started 2 fixes for a conflict with main" in dry_run["demo-t01"]
    assert "would fix: failing CI (factory / fmt" in dry_run["demo-t02"]
    assert open_db(home).task("demo-t01")["note"] == note01      # a dry run changes nothing
    assert main(["land", "--no-sandbox"]) == 0                   # pass 1: t02 and t03 get fixes
    assert [tid for tid, _ in launched] == ["demo-t02", "demo-t03"]
    assert open_db(home).task("demo-t01")["note"] == \
        "fixed 2 times by factory land: fix it by hand or factory run demo-t01"
    assert failed == [1]                                       # t05's first comment failed
    assert open_db(home).task("demo-t05")["note"] != land.fix_cap_note(open_db(home).task("demo-t05"))
    comments = _github(fake_gh)["prs"]["factory/demo-t05"]["issue_comments"]
    assert len(comments) == 1 and comments[0]["body"].startswith("<!-- factory-land ")
    assert main(["land", "--no-sandbox"]) == 0                   # pass 2: t03's second fix
    assert [tid for tid, _ in launched] == ["demo-t02", "demo-t03", "demo-t03"]
    row05 = open_db(home).task("demo-t05")                     # the failed comment was retried
    assert row05["note"] == land.fix_cap_note(row05)
    assert len(_github(fake_gh)["prs"]["factory/demo-t05"]["issue_comments"]) == 2
    assert main(["land", "--no-sandbox"]) == 0                   # pass 3: nothing left to fix
    assert [tid for tid, _ in launched] == ["demo-t02", "demo-t03", "demo-t03"]

    rows = _rows(home)
    assert [rows[tid]["land_fixes"] for tid in IDS] == [2, 2, 2, 0, 2]
    for tid in ("demo-t01", "demo-t02", "demo-t03", "demo-t05"):  # one cap and one handoff comment
        assert rows[tid]["note"] == land.fix_cap_note(rows[tid])
        comments = _github(fake_gh)["prs"][f"factory/{tid}"].get("issue_comments", [])
        assert len(comments) == 2, (tid, comments)
        assert sum(c["body"].startswith("<!-- factory-land ") for c in comments) == 1
        assert any("fixed" in c["body"] and "factory run" in c["body"] for c in comments)
    assert not _github(fake_gh)["prs"]["factory/demo-t04"].get("issue_comments")

    # a fresh build resets both counters; its old PR is closed, so the leftover branch can be claimed over
    state = _github(fake_gh)
    state["prs"]["factory/demo-t01"]["state"] = "CLOSED"
    fake_gh.write_text(json.dumps(state))
    open_db(home).update("demo-t01", status="failed", land_fixes=2, land_holds=3, note=None,
                         pid=None, pr_url=None)
    monkeypatch.setattr("factory.pipeline.Pipeline",
                        lambda *a, **k: type("P", (), {"run": lambda self:
                                                       {"outcome": "verified"}})())
    monkeypatch.setenv("FAKE_API_KEY", "1")
    monkeypatch.setitem(agents.PROVIDER_KEYS, "fake", "FAKE_API_KEY")
    assert main(["run", "demo-t01", "--model", "fake:reset", *SANDBOX]) == 0
    row = open_db(home).task("demo-t01")
    assert row["land_fixes"] == 0 and row["land_holds"] == 0


# ----------------------------------------------------- land fixes and lands every blocked PR end to end

TRUNK_DEV = "dev"
E2E_CONFIG = (f"trunk: {TRUNK_DEV}\n"
              "land:\n"
              "  release: main\n"
              "  method: merge\n"
              "  require_checks: false\n"
              "session_log: docs/sessions\n"
              "flow: default\n"
              "flows:\n"
              "  default: [plan, build, review, gates, verify]\n"
              "models:\n"
              "  plan: fake:lifecycle\n"
              "  build: fake:lifecycle\n"
              "  review: fake:lifecycle\n"
              "  verify: fake:lifecycle\n")
E2E_PLAN = (
    "- id: demo-t01\n"
    "  goal: \"The first change\"\n"
    "  spec_refs: []\n"
    "  depends_on: []\n"
    "  non_goals: []\n"
    "  acceptance: [\"Done\"]\n"
    "  verification: [\"grep -q t01 src/feat.txt\"]\n"
    "  risk: low\n"
    "- id: demo-t02\n"
    "  goal: \"The second change, over the same file\"\n"
    "  spec_refs: []\n"
    "  depends_on: []\n"
    "  non_goals: []\n"
    "  acceptance: [\"Done\"]\n"
    "  verification: [\"grep -q t02 src/feat.txt\"]\n"
    "  risk: low\n"
    "- id: demo-t03\n"
    "  goal: \"The third change, on its own\"\n"
    "  spec_refs: []\n"
    "  depends_on: []\n"
    "  non_goals: []\n"
    "  acceptance: [\"Done\"]\n"
    "  verification: [\"grep -q t03 src/t03.txt\"]\n"
    "  risk: low\n")
E2E_TASKS = ("demo-t01", "demo-t02", "demo-t03")
FMT = _check("fmt", "FAILURE")                       # the factory's own CI, failing
RUNNING = _check("build", None, "IN_PROGRESS")       # a check that has not finished yet


def _builder_script(tid, path, content):
    """A builder that writes its module and its session log entry, as the gates require."""
    return [call("write_file", path=path, content=content),
            call("write_file", path=f"docs/sessions/{TODAY}-{tid}.md",
                 content=f"# {tid}\n\nWhat changed, the commands run.\n"),
            call("write_file", path=f"docs/sessions/.audit/{tid}.json",
                 content=json.dumps({"task": tid})),
            AIMessage(f"Written {path}.\nRESULT: DONE")]


def _fixer_script(path, content):
    return [call("write_file", path=path, content=content), AIMessage("RESULT: DONE")]


def test_land_fixes_and_lands_every_blocked_pr(repo, home, fake_gh, monkeypatch, capsys):
    """End to end: `factory land --watch` lands every PR of a plan through a conflict, a failing
    check and a lander's hold. It starts one `factory run TASK --flow fix` per blocked task, runs
    the children in-process through the plan scheduler's launch hook, reaps them, judges each
    fixed PR afresh (gates, then the lander) and merges it. No fix ran a verifier or a tester."""
    monkeypatch.chdir(repo)
    (repo / ".factory/config.yaml").write_text(E2E_CONFIG)
    (repo / "docs/plans/demo/demo.md").write_text(plan_text(E2E_PLAN))
    git(repo, "push", "-q", "origin", f"main:refs/heads/{TRUNK_DEV}")
    fake_gh.write_text(json.dumps({"calls": [], "prs": {}}))

    plays = scripts(review_verdicts=["APPROVE"])
    plays["_calls"] = []
    plays["_land"] = ["HOLD", "MERGE", "MERGE", "MERGE"]
    plays["FIXER"] = []                              # a fix without a script fails loudly
    plays["FIX REVIEWER"] = ["VERDICT"]
    builders = {"demo-t01": _builder_script("demo-t01", "src/feat.txt", "from t01\n"),
                "demo-t02": _builder_script("demo-t02", "src/feat.txt", "from t02\n"),
                "demo-t03": _builder_script("demo-t03", "src/t03.txt", "t03\n")}
    fixers = {"demo-t01": _fixer_script("src/ci-fix.txt", "the CI fix\n"),
              "demo-t02": _fixer_script("src/feat.txt", "from t01, resolved for t02\n"),
              "demo-t03": _fixer_script("src/t03-fix.txt", "the lander's fix\n")}
    monkeypatch.setattr(agents, "build_model", lambda spec: LifecycleModel(plays=plays))
    monkeypatch.setitem(agents.PROVIDER_KEYS, "fake", "FAKE_API_KEY")
    monkeypatch.setenv("FAKE_API_KEY", "1")

    def _head(tid):
        return open_db(home).task(tid)["candidate_sha"]

    def pr_say(tid, *, rollup, merge_state="CLEAN"):
        """The PR as GitHub sees it at the task's candidate head."""
        state = _github(fake_gh)
        state["prs"][f"factory/{tid}"].update(
            {"headRefName": f"factory/{tid}", "headRefOid": _head(tid), "base": TRUNK_DEV,
             "baseRefName": TRUNK_DEV, "commits": [{"oid": _head(tid)}], "mergeable": "MERGEABLE",
             "mergeStateStatus": merge_state, "statusCheckRollup": list(rollup),
             "reviews": [], "comments": [], "issue_comments": []})
        fake_gh.write_text(json.dumps(state))

    launched = []
    first_fix = []

    def default_launch(root):
        def launch(task_id, args):
            if args[:2] == ["--flow", "fix"]:        # land's fix child, run in-process
                plays["FIXER"] = fixers[task_id]
                code = cli.main(["run", task_id, "--quiet", *args, *SANDBOX])
                launched.append((task_id, args))
                if code == 0:                        # the fix flow pushed: green at its new head
                    pr_say(task_id, rollup=GREEN)
                if code == 0 and not first_fix:      # CI finishes demo-t02's check; it is behind
                    first_fix.append(1)
                    state = _github(fake_gh)
                    state["prs"]["factory/demo-t02"]["statusCheckRollup"] = list(GREEN)
                    state["prs"]["factory/demo-t02"]["mergeStateStatus"] = "BEHIND"
                    fake_gh.write_text(json.dumps(state))
                return Child(code, os.getpid())
            plays["BUILDER"] = builders[task_id]      # a plan child, run in-process
            return Child(cli.main(["run", task_id, "--quiet", *args, *SANDBOX]), os.getpid())
        return launch

    monkeypatch.setattr(scheduler, "default_launch", default_launch)

    capsys.readouterr()
    assert main(["sync"]) == 0
    assert main(["run", "demo", "--model", "fake:lifecycle", *SANDBOX]) == 0
    assert {tid: open_db(home).task(tid)["status"] for tid in E2E_TASKS} == \
        {tid: "pr_open" for tid in E2E_TASKS}
    pr_say("demo-t01", rollup=[FMT])                 # CI fails on demo-t01's head
    pr_say("demo-t02", rollup=[RUNNING])             # CI is still running on demo-t02
    pr_say("demo-t03", rollup=GREEN)                 # demo-t03 is ready

    ticks = []

    def stop(*_):
        ticks.append(1)
        if all(open_db(home).task(tid)["status"] == "merged" for tid in E2E_TASKS):
            raise KeyboardInterrupt
        if len(ticks) > 12:
            raise AssertionError("factory land --watch never landed the plan")

    monkeypatch.setattr(cli, "time", SimpleNamespace(sleep=stop))
    assert main(["land", "--watch", "--poll", "0.01", "--model", "fake:lifecycle",
                 *SANDBOX]) == 0
    text = capsys.readouterr().out

    # one fix child per blocked task, in plan order, with the contract's command line
    assert [tid for tid, _ in launched] == ["demo-t01", "demo-t03", "demo-t02"]
    for _, args in launched:
        assert args[:2] == ["--flow", "fix"] and "--quiet" in args
    for tid in E2E_TASKS:
        assert f"{tid}: fix finished: pr_open" in text

    db = open_db(home)
    rows = {tid: db.task(tid) for tid in E2E_TASKS}
    assert [rows[tid]["status"] for tid in E2E_TASKS] == ["merged", "merged", "merged"]
    assert [rows[tid]["land_fixes"] for tid in E2E_TASKS] == [1, 1, 1]
    assert [rows[tid]["land_holds"] for tid in E2E_TASKS] == [0, 0, 1]   # demo-t03 held once

    lander_reviews = db.conn.execute(
        "SELECT task_id, sha, outcome FROM runs WHERE role='land' AND step='review' "
        "ORDER BY id").fetchall()
    assert [r["outcome"] for r in lander_reviews] == ["hold", "merge", "merge", "merge"]
    assert lander_reviews[0]["task_id"] == "demo-t03"      # the one ready PR of the first pass
    assert lander_reviews[0]["sha"] != rows["demo-t03"]["candidate_sha"]  # held its pre-fix head

    fix_runs = db.conn.execute(
        "SELECT task_id, role, step FROM runs WHERE flow='fix' ORDER BY id").fetchall()
    assert len([r for r in fix_runs if r["step"] == "fixer"]) == len(E2E_TASKS)  # one fix each
    assert sorted({r["task_id"] for r in fix_runs}) == sorted(E2E_TASKS)
    assert not [r for r in fix_runs if r["step"] == "verify" or r["role"] == "test"]
    roles = [c[0] for c in plays["_calls"]]
    assert len([r for r in roles if r == "VERIFIER"]) == len(E2E_TASKS)   # the plan runs' only
    assert not [r for r in roles if r == "TESTER"]                        # no fix ran a tester

    git(repo, "fetch", "-q", "origin")
    assert git(repo, "show", f"origin/{TRUNK_DEV}:src/feat.txt") == "from t01, resolved for t02"
    assert git(repo, "show", f"origin/{TRUNK_DEV}:src/t03.txt").strip() == "t03"

    assert main(["status"]) == 0
