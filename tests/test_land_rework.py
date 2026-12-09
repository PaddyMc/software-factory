"""A HOLD from `factory land` sends the PR back for rework, as a human review's request for changes.

A hold marks the task `changes_requested`, points `land_hold` at the run that held it and counts
itself in `land_holds`; the refresh treats an unaddressed hold like a review that requests changes,
and `factory run TASK` reworks the PR's branch at its candidate with the lander's findings — then
any unaddressed human review requests — as the builder's feedback, clearing the hold and keeping the
count. After `land.max_holds` (2 by default) holds since the last fresh build the next hold leaves
the PR for a human instead: the task stays `pr_open` with a note and a comment, and `readiness`
reports it as `human` until a fresh build resets the count.
"""

import json
import re
import shutil

import pytest

from factory import agents
from factory import config as C
from factory import land, lander, scheduler
from factory.cli import main
from factory.contracts import parse_text
from factory.db import open_db
from langchain_core.messages import AIMessage

from conftest import DEMO_CONFIG, git, plan_text
from fake_model import ScriptedModel, call, scripts

SKIP = "unit_tests,e2e_tests"   # the toy repo has no Cargo workspace
SANDBOX = [] if shutil.which("bwrap") else ["--no-sandbox"]
LAND = ["land", "--no-sandbox"]
RUN = ["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]

TASKS = {t.id: t for t in parse_text(plan_text(), "docs/plans/demo/demo.md")}
GREEN = [{"__typename": "CheckRun", "workflowName": "factory", "name": "tests", "status": "COMPLETED",
          "conclusion": "SUCCESS", "detailsUrl": ""},
         {"__typename": "CheckRun", "workflowName": "factory", "name": "fmt", "status": "COMPLETED",
          "conclusion": "SUCCESS", "detailsUrl": ""}]


@pytest.fixture
def land_repo(repo, home, fake_gh, monkeypatch):
    """A repo whose demo-t01 can be run (scripted agents), landed (scripted lander) and refreshed.

    `factory run` builds real branches and PRs on the real origin; `factory land` reads a land
    config that releases to its own branch, so PRs on the trunk may merge.
    """
    monkeypatch.chdir(repo)
    (repo / ".factory/config.yaml").write_text(DEMO_CONFIG + "\ntrunk: main\nland:\n"
                                               "  release: release\n  method: squash\n  require_checks: false\n")
    (repo / ".factory/agents").mkdir(parents=True)
    for role in ("planner", "builder", "reviewer", "verifier"):
        (repo / ".factory/agents" / f"{role}.md").write_text(
            f"---\nmodel: fake:{role}\nmax_steps: 20\n---\nYou are the {role.upper()} for one task.\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "land config and agents")
    git(repo, "push", "-q", "origin", "main")
    monkeypatch.setenv("FAKE_API_KEY", "x")
    monkeypatch.setitem(agents.PROVIDER_KEYS, "fake", "FAKE_API_KEY")
    db = open_db(home)
    for task in TASKS.values():
        db.upsert_task(task)
    fake_gh.write_text(json.dumps({"calls": [], "prs": {}, "origin": git(repo, "remote", "get-url", "origin")}))
    return repo


# --------------------------------------------------------------------------- scripted factories

def _use_model(monkeypatch, plays):
    """The scripted model plays every agent: `model: fake:{role}` in the agent files names the role."""
    monkeypatch.setattr(agents, "build_model", lambda spec: ScriptedModel(plays=plays))
    return plays["_calls"]


def _github(fake_gh):
    return json.loads(fake_gh.read_text())


def _sync_head(fake_gh, tid, head, base="main", rollup=GREEN):
    """The PR as GitHub reports it at `head`, checks green, once a run pushed that head."""
    state = _github(fake_gh)
    state["prs"][f"factory/{tid}"].update({"headRefOid": head, "commits": [{"oid": head}], "base": base,
                                           "baseRefName": base, "statusCheckRollup": list(rollup),
                                           "mergeable": "MERGEABLE"})
    fake_gh.write_text(json.dumps(state))


def _passing_gates(home, tid, head, report="PASS unit_tests: all tests passed"):
    """A passing gates run at `head`, as the run's own verify step records after pushing it."""
    db = open_db(home)
    if db.conn.execute("SELECT 1 FROM runs WHERE task_id=? AND role='verify' AND step='gates' "
                       "AND outcome='pass' AND sha=?", (tid, head)).fetchone():
        return
    run_id = db.start_run(tid, "verify", db.task(tid)["attempts"], step="gates")
    db.finish_run(run_id, "pass", report, sha=head)


def _scripted_lander(monkeypatch, *decisions):
    """A lander script that writes the same land review run as the real lander and captures its brief."""
    calls = []

    def review(**kwargs):
        decision = decisions[min(len(calls), len(decisions) - 1)] if decisions else "MERGE"
        calls.append(kwargs)
        report = {"MERGE": "The head is ready.\n\nVERDICT: MERGE",
                  "HOLD": "src/example.py:1: fix this finding.\n\nVERDICT: HOLD",
                  None: "The lander did not decide."}[decision]
        db, task = kwargs["db"], kwargs["task"]
        run_id = db.start_run(task.id, "land", db.task(task.id)["attempts"], step="review")
        outcome = "no_verdict" if decision is None else decision.lower()
        db.finish_run(run_id, outcome, report, sha=kwargs["head"])
        return lander.Review(decision, report, None)

    monkeypatch.setattr(land.lander, "review", review)
    return calls


def _hold_runs(db, tid):
    """The land review runs that held the task, in the order they happened."""
    return db.conn.execute("SELECT * FROM runs WHERE task_id=? AND role='land' AND step='review' "
                           "AND outcome='hold' ORDER BY id", (tid,)).fetchall()


def _ready_pr(head, base="main"):
    """The PR `gh pr view` reports ready: open on the trunk at the candidate, checks green."""
    return {"state": "OPEN", "mergeable": "MERGEABLE", "headRefOid": head, "base": base, "baseRefName": base,
            "commits": [{"oid": head}], "statusCheckRollup": GREEN, "files": [{"path": "src/greet.txt"}]}


def _open_pr(repo, home, fake_gh, monkeypatch):
    """A real `factory run demo-t01`: a real branch and PR on the real origin, both sides of the
    board in sync, and a passing gates run at the head `factory land` reviews."""
    calls = _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))
    assert main(RUN) == 0
    db = open_db(home)
    row = db.task("demo-t01")
    head, url = row["candidate_sha"], row["pr_url"]
    assert url
    _sync_head(fake_gh, "demo-t01", head)
    _passing_gates(home, "demo-t01", head)
    return head, url


def _land_rework(repo, home, fake_gh, monkeypatch, greeting):
    """A `factory run demo-t01` on a held task: the builder reworks the PR's branch at the lander's
    findings, and a new head is pushed to the same PR."""
    plays = scripts(review_verdicts=["APPROVE"])
    plays["BUILDER"] = [call("write_file", path="src/greet.txt", content=f"{greeting}\n"),
                        AIMessage("Addressed the lander's findings.\nRESULT: DONE")]
    calls = _use_model(monkeypatch, plays)
    assert main(RUN) == 0
    head = open_db(home).task("demo-t01")["candidate_sha"]
    _sync_head(fake_gh, "demo-t01", head)
    _passing_gates(home, "demo-t01", head)
    return head, calls


# ---------------------------------------------------------------------------- the lander holds

def test_a_hold_marks_the_task_changes_requested_with_the_landers_note(land_repo, home, fake_gh, monkeypatch):
    head, url = _open_pr(land_repo, home, fake_gh, monkeypatch)
    _scripted_lander(monkeypatch, "HOLD")

    assert main(LAND) == 0

    db = open_db(home)
    row = db.task("demo-t01")
    # the hold sends the PR back for rework, as a human review's request for changes does: the
    # lander's run is pointed at, and the count since the last fresh build is one higher
    assert row["status"] == "changes_requested"
    assert row["land_holds"] == 1
    assert _hold_runs(db, "demo-t01")[-1]["sha"] == head
    assert row["land_hold"] == _hold_runs(db, "demo-t01")[-1]["id"], row["note"]
    # the note says the lander holds it at the head, and that a run of the task addresses it
    assert f"lander holds it at {head[:12]}" in row["note"], row["note"]
    assert "factory run demo-t01" in row["note"] and "addresses it" in row["note"], row["note"]
    # ... and the land-t04 hold comment is posted: the lander's header, then the findings
    pr = _github(fake_gh)["prs"]["factory/demo-t01"]
    comments = [c["body"] for c in pr["issue_comments"]
                if c["body"].startswith("The lander holds this PR")]
    assert len(comments) == 1 and comments[0].startswith(f"The lander holds this PR at {head}"), pr["issue_comments"]
    assert "src/example.py:1: fix this finding." in comments[0]
    # a held PR is left open, never merged
    assert pr["state"] == "OPEN" and pr["url"] == url
    assert not [c for c in _github(fake_gh)["calls"] if "PUT" in c]


def test_refresh_keeps_an_unaddressed_hold(land_repo, home, fake_gh, monkeypatch, capsys):
    head, url = _open_pr(land_repo, home, fake_gh, monkeypatch)
    _scripted_lander(monkeypatch, "HOLD")
    assert main(LAND) == 0
    db = open_db(home)
    assert db.task("demo-t01")["status"] == "changes_requested"
    hold = db.task("demo-t01")["land_hold"]

    # no GitHub review requests changes, but an unaddressed hold is a request for changes on its
    # own: the refresh leaves the task changes_requested, pointing at the run that held it
    capsys.readouterr()
    assert main(["status", "--refresh"]) == 0
    row = open_db(home).task("demo-t01")
    assert row["status"] == "changes_requested" and row["land_hold"] == hold and row["land_holds"] == 1
    assert _github(fake_gh)["prs"]["factory/demo-t01"]["state"] == "OPEN"

    # when someone else pushes to the PR, the hold is cleared with the same note as for reviews
    _sync_head(fake_gh, "demo-t01", "f" * 40)
    capsys.readouterr()
    assert main(["status", "--refresh"]) == 0
    row = open_db(home).task("demo-t01")
    assert row["status"] == "pr_open" and row["land_hold"] is None and row["land_holds"] == 1
    assert f"its head {('f' * 40)[:12]} isn't the factory's candidate" in row["note"], row["note"]
    assert "whoever pushed it" in row["note"], row["note"]


# ------------------------------------------------------------------------------- the rework runs

def test_the_rework_feedback_holds_the_landers_findings_and_human_requests(land_repo, home, fake_gh, monkeypatch):
    head, url = _open_pr(land_repo, home, fake_gh, monkeypatch)
    _scripted_lander(monkeypatch, "HOLD")
    assert main(LAND) == 0

    # a human review requests changes too, after the lander held it
    state = _github(fake_gh)
    state["prs"]["factory/demo-t01"]["reviews"] = [
        {"id": 1, "user": {"login": "alice"}, "state": "CHANGES_REQUESTED",
         "body": "Please be careful here.", "commit_id": head}]
    fake_gh.write_text(json.dumps(state))

    before = {r["id"] for r in open_db(home).runs("demo-t01")}
    second, calls = _land_rework(land_repo, home, fake_gh, monkeypatch, "hello, lander")

    db = open_db(home)
    # the PR's branch is reworked at its candidate: no plan step, a `land` rework run, then the
    # usual build → review → gates → PR, and no second PR for the same branch
    assert "PLANNER" not in {r for r, _ in calls}
    runs = [r for r in db.runs("demo-t01") if r["id"] not in before]
    assert [r["role"] for r in runs] == ["land", "build", "review", "verify", "verify", "pr"], runs
    assert second != head and git(land_repo, "rev-parse", f"{second}^") == head
    assert git(land_repo, "ls-remote", "origin", "refs/heads/factory/demo-t01").split()[0] == second
    # the log line, the commit body and the PR comment name the lander
    assert "lander" in (home / "logs/demo-t01.log").read_text()
    assert "lander" in git(land_repo, "log", "-1", "--format=%B", second)
    comments = [c["body"] for c in _github(fake_gh)["prs"]["factory/demo-t01"]["issue_comments"]]
    assert comments and "lander" in comments[-1], comments

    # the builder's feedback holds the lander's findings from the held run's report, followed by
    # the human review's requests
    sent = open(next(r for r in runs if r["role"] == "build")["transcript"]).read()
    assert "src/example.py:1: fix this finding." in sent, sent[:500]
    assert "Please be careful here." in sent, sent[:500]
    assert sent.index("fix this finding") < sent.index("Please be careful here")


def test_a_rework_clears_the_hold_and_land_reviews_the_new_head(land_repo, home, fake_gh, monkeypatch):
    head, url = _open_pr(land_repo, home, fake_gh, monkeypatch)
    _scripted_lander(monkeypatch, "HOLD")
    assert main(LAND) == 0
    assert open_db(home).task("demo-t01")["land_hold"]

    second, _ = _land_rework(land_repo, home, fake_gh, monkeypatch, "hello, lander")
    db = open_db(home)
    row = db.task("demo-t01")
    # the rework updates the PR: the hold is addressed and cleared, the count of holds since the
    # last fresh build is kept
    assert row["status"] == "pr_open" and row["pr_url"] == url
    assert row["land_hold"] is None and row["land_holds"] == 1
    assert row["candidate_sha"] == second and second != head

    # `factory land` reviews the new head on a later pass — and merges it there
    lander_calls = _scripted_lander(monkeypatch, "MERGE")
    assert main(LAND) == 0
    assert [c["head"] for c in lander_calls] == [second]
    db = open_db(home)
    assert db.task("demo-t01")["status"] == "merged"
    assert _github(fake_gh)["prs"]["factory/demo-t01"]["state"] == "MERGED"


# --------------------------------------------------------------------------- one hold too many

def test_after_max_holds_the_pr_waits_for_a_human(land_repo, home, fake_gh, monkeypatch, capsys):
    head, url = _open_pr(land_repo, home, fake_gh, monkeypatch)
    lander_calls = _scripted_lander(monkeypatch, "HOLD")

    # hold 1: sent back for rework — one hold since the last fresh build
    assert main(LAND) == 0
    assert open_db(home).task("demo-t01")["land_holds"] == 1
    second, _ = _land_rework(land_repo, home, fake_gh, monkeypatch, "hello, lander")
    assert open_db(home).task("demo-t01")["land_holds"] == 1        # a rework keeps the count

    # hold 2: still below land.max_holds (2 by default), so sent back for rework once more
    assert main(LAND) == 0
    row = open_db(home).task("demo-t01")
    assert row["status"] == "changes_requested" and row["land_holds"] == 2
    third, _ = _land_rework(land_repo, home, fake_gh, monkeypatch, "hello, lander, again")

    # hold 3: one too many — the PR waits for a human instead
    capsys.readouterr()
    assert main(LAND) == 0
    db = open_db(home)
    row = db.task("demo-t01")
    assert row["status"] == "pr_open" and row["land_holds"] == 3
    assert [c["head"] for c in lander_calls] == [head, second, third]
    note = row["note"]
    assert re.fullmatch(r"held 3 times by the lander: merge it, close it, or `?factory run demo-t01 "
                        r"--force`? to rebuild", note), note
    # ... the same text is posted as a comment, and the PR is left open: no rework, no merge
    pr = _github(fake_gh)["prs"]["factory/demo-t01"]
    assert [c["body"] for c in pr["issue_comments"] if "times by the lander" in c["body"]] == [note]
    assert pr["state"] == "OPEN"
    assert not [c for c in _github(fake_gh)["calls"] if "PUT" in c]

    # readiness reports it as a human's call until the task is built from scratch
    cfg = C.load(land_repo)
    task = db.contract("demo-t01")
    db.update("demo-t01", land_holds=2)
    assert land.readiness(db.task("demo-t01"), task, _ready_pr(third), cfg) == ("ready", None)
    db.update("demo-t01", land_holds=3)
    assert land.readiness(db.task("demo-t01"), task, _ready_pr(third), cfg) == \
        ("human", "held 3 times by the lander")
    capsys.readouterr()
    assert main(["land", "--dry-run"]) == 0
    out = capsys.readouterr()
    assert re.search(r"demo-t01\s+waits for a human: held 3 times by the lander\s+"
                     +
                     re.escape(url), out.out + out.err)


# --------------------------------------------------------------------------- starting from zero

def test_a_fresh_build_resets_the_hold_count(land_repo, home, fake_gh, monkeypatch):
    head, url = _open_pr(land_repo, home, fake_gh, monkeypatch)
    _scripted_lander(monkeypatch, "HOLD")
    assert main(LAND) == 0
    assert open_db(home).task("demo-t01")["land_holds"] == 1

    # a land rework that fails leaves the PR alone, and its failure note names the lander
    _use_model(monkeypatch, scripts(review_verdicts=["CHANGES"]))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, "--max-attempts", "1", *SANDBOX]) == 1
    db = open_db(home)
    row = db.task("demo-t01")
    assert row["status"] == "failed" and row["land_holds"] == 1
    assert "lander" in row["note"], row["note"]
    assert row["candidate_sha"] == head
    # A failed rework's claim is the only thing left on the branch — an empty commit on the old
    # head, which devbox-t09 puts back — so the PR's commits are still just the old candidate's.
    on_origin = git(land_repo, "ls-remote", "origin", "refs/heads/factory/demo-t01").split()[0]
    assert on_origin == head or git(land_repo, "rev-parse", f"{on_origin}^") == head

    # a run from failed is a fresh build: the planner builds from scratch, and the hold count
    # starts over
    calls = _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))
    monkeypatch.setenv("GIT_COMMITTER_DATE", "2030-01-01T00:00:00Z")
    assert main(RUN) == 0
    db = open_db(home)
    row = db.task("demo-t01")
    assert row["status"] == "pr_open" and row["land_holds"] == 0 and row["land_hold"] is None
    assert "PLANNER" in {r for r, _ in calls}
    fresh = row["candidate_sha"]
    assert fresh != head
    _sync_head(fake_gh, "demo-t01", fresh)
    _passing_gates(home, "demo-t01", fresh)

    # so the next hold starts the count again, from zero
    _scripted_lander(monkeypatch, "HOLD")
    assert main(LAND) == 0
    row = open_db(home).task("demo-t01")
    assert row["status"] == "changes_requested" and row["land_holds"] == 1

    # and --force on the held task is a fresh build too: no rework, the count reset
    calls = _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, "--force", *SANDBOX]) == 0
    row = open_db(home).task("demo-t01")
    assert row["status"] == "pr_open" and row["land_holds"] == 0 and row["land_hold"] is None
    assert "PLANNER" in {r for r, _ in calls}


def test_a_plan_run_starts_a_held_task(tmp_path):
    """A plan run starts a held task as any changes_requested one: the scheduler launches it — its
    rework is a child run — and the task stacked on it waits for that rework."""
    home = tmp_path / "home"
    db = open_db(home)
    db.sync({t.id: t for t in parse_text(plan_text(), "docs/plans/demo/demo.md")})

    # a land review held it at its candidate: the board says changes_requested, pointing at that run
    head = "a" * 40
    hold = db.start_run("demo-t01", "land", db.task("demo-t01")["attempts"], step="review")
    db.finish_run(hold, "hold", "The lander holds it: fix the finding.", sha=head)
    db.update("demo-t01", status="changes_requested", candidate_sha=head, base_ref="main", base_sha="b" * 40,
              trunk="main", pr_url="https://github.test/pr/1", land_hold=hold, land_holds=1,
              note="The lander holds it at aaa…: `factory run demo-t01` addresses it")
    assert db.readiness("demo-t02") == "waits for demo-t01 (changes_requested)"

    class Reworked:
        """A child run that leaves its task with a fresh open PR: what a land rework does."""

        def __init__(self, db, tid):
            self.db, self.tid, self.returncode, self.stderr = db, tid, None, None

        def poll(self):
            self.db.update(self.tid, status="pr_open", candidate_sha="c" * 40, base_ref="main",
                           base_sha="b" * 40, trunk="main", pr_url="https://github.test/pr/2",
                           land_hold=None, note=None)
            self.returncode = 0
            return 0

    launched = []

    def launch(tid, args):
        launched.append(tid)
        return Reworked(db, tid)

    results = scheduler.run(db, scheduler.Plan(name="demo", tasks=["demo-t01", "demo-t02"]), launch,
                            clock=lambda: 0.0, sleep=lambda s: None)
    # the held task is started, exactly as a changes_requested one is, and its dependents follow
    assert launched == ["demo-t01", "demo-t02"]
    assert results == {"demo-t01": "pr_open", "demo-t02": "pr_open"}
    assert db.readiness("demo-t02") == "ready, stacks on demo-t01"