"""`factory land --dry-run`: what each open factory PR waits for before it can land on the trunk.

`land.readiness` judges one task from its board row, its contract and the PR as `gh pr view`
reports it (state, mergeability, head, checks, base, changed files), with no model call: ready,
`waits` with a reason (the factory will act later) or `human` with a reason (only a person can
move it). The dry run prints one line per open factory PR of the selected plans, in plan order,
and changes nothing: no refresh, no comment, no merge, no model, the board untouched.
"""

import json
import re
import subprocess
import threading
from types import SimpleNamespace

import pytest

from factory import config as C
from factory import land, stack
from factory.cli import main
from factory.contracts import parse_text
from factory.db import open_db
from factory.pipeline import PipelineError
from conftest import git, plan_text

TRUNK = "dev"                      # the configured trunk; land.release is main
HEAD = "c" * 40                    # the candidate the factory built and pushed
PUSHED = "f" * 40                  # a commit someone else pushed to the PR's branch
URL = "https://github.test/pr/1"
# The demo plan's two tasks: demo-t01 (risk low) and demo-t02 (risk high, depends on demo-t01).
TASKS = {t.id: t for t in parse_text(plan_text(), "docs/plans/demo/demo.md")}


def _cfg(require_checks=True, guidance=("AGENTS.md", "CLAUDE.md")):
    return C.parse({"trunk": TRUNK, "guidance": list(guidance),
                    "land": {"release": "main", "require_checks": require_checks}})


def _check(name, conclusion="SUCCESS", status="COMPLETED"):
    return {"__typename": "CheckRun", "workflowName": "factory", "name": name,
            "status": status, "conclusion": conclusion, "detailsUrl": ""}


def _status(context, state):
    return {"__typename": "StatusContext", "context": context, "state": state, "targetUrl": ""}


GREEN = [_check("tests"), _check("fmt")]


def _pr(base=TRUNK, head=HEAD, mergeable="MERGEABLE", rollup=GREEN, files=("src/greet.txt",),
        state="OPEN", merge_state="CLEAN"):
    """The PR as `gh pr view` reports it: state, mergeability, head, checks, base, changed files
    and GitHub's mergeStateStatus (land-fix-t02)."""
    return {"state": state, "mergeable": mergeable, "headRefOid": head, "statusCheckRollup": list(rollup),
            "baseRefName": base, "files": [{"path": p} for p in files],
            "mergeStateStatus": merge_state}


def _row(home, tid="demo-t01", **fields):
    """The task's board row as `readiness` sees it: an open PR on the trunk at the candidate."""
    db = open_db(home)
    for t in TASKS.values():
        db.upsert_task(t)
    db.update(tid, **{"status": "pr_open", "candidate_sha": HEAD, "pr_url": URL,
                      "base_ref": TRUNK, "trunk": TRUNK, **fields})
    return db.task(tid)


# -------------------------------------------------------------------------- readiness, one task

def test_a_pr_on_the_trunk_with_green_checks_is_ready(tmp_path):
    row, task = _row(tmp_path / "a"), TASKS["demo-t01"]
    assert land.readiness(row, task, _pr(), _cfg()) == ("ready", None)

    # a finished check that says nothing about the change (cancelled) is not a failure
    assert land.readiness(row, task, _pr(rollup=[_check("tests"), _check("fmt", "CANCELLED")]), _cfg()) == \
        ("ready", None)

    # with land.require_checks: false, a head with no checks at all counts as checked
    assert land.readiness(row, task, _pr(rollup=[]), _cfg(require_checks=False)) == ("ready", None)

    # anything but pr_open waits on the board's note, whatever GitHub says about the PR
    for status in ("conflict", "ci_failed", "changes_requested"):
        note = f"{status}: fixed by a run"
        assert land.readiness(_row(tmp_path / status, status=status, note=note), task, _pr(), _cfg()) == \
            ("waits", f"{status}: {note}")

    # GitHub says the head is behind the trunk: the one thing left between an otherwise-ready PR
    # and its landing, which land replays onto the trunk (land-fix-t02)
    verdict, reason = land.readiness(row, task, _pr(merge_state="BEHIND"), _cfg())
    assert verdict == "waits" and reason.startswith(f"behind {TRUNK}")
    # ... and only then: a PR whose checks fail still waits on them, behind or not
    assert land.readiness(row, task, _pr(merge_state="BEHIND",
                                         rollup=[_check("fmt", "FAILURE")]), _cfg()) == \
        ("waits", "CI failed (factory / fmt)")


def test_stacked_prs_wait_for_their_dependency(tmp_path):
    task = TASKS["demo-t02"]                # depends on demo-t01; the board says the PR is stacked on it
    stacked = {"stacked_on": "demo-t01", "base_ref": "factory/demo-t01"}
    row = _row(tmp_path / "a", "demo-t02", **stacked)
    assert land.readiness(row, task, _pr(base="factory/demo-t01"), _cfg()) == \
        ("waits", "stacked on demo-t01")

    # the stack is what it waits for, whatever else the PR looks like
    worse = _pr(base="factory/demo-t01", mergeable="CONFLICTING", rollup=[_check("fmt", "FAILURE")])
    assert land.readiness(row, task, worse, _cfg()) == ("waits", "stacked on demo-t01")
    # GitHub retargets the PR when its dependency merges; until the board restacks it, it still waits
    assert land.readiness(row, task, _pr(), _cfg()) == \
        ("waits", "stacked on demo-t01 until a refresh restacks it")
    # ... and only its status comes first
    moved = _row(tmp_path / "b", "demo-t02", status="ci_failed", note="CI fails on its head", **stacked)
    assert land.readiness(moved, task, _pr(base="factory/demo-t01"), _cfg()) == \
        ("waits", "ci_failed: CI fails on its head")


def test_pending_failed_or_missing_checks_and_unknown_mergeability_wait(tmp_path):
    row, task = _row(tmp_path / "a"), TASKS["demo-t01"]

    # GitHub hasn't computed mergeability yet: wait, whatever the checks say
    for rollup in (GREEN, [_check("fmt", "FAILURE")]):
        assert land.readiness(row, task, _pr(mergeable="UNKNOWN", rollup=rollup), _cfg()) == \
            ("waits", "GitHub hasn't computed mergeability yet")

    # a conflict with the trunk waits too, before anything the checks say
    running = [_check("tests"), _check("fmt", None, status="IN_PROGRESS")]
    assert land.readiness(row, task, _pr(mergeable="CONFLICTING", rollup=running), _cfg()) == \
        ("waits", f"conflicts with {TRUNK}")

    # checks still running: how many of the head's checks are pending
    assert land.readiness(row, task, _pr(rollup=running + [_check("e2e", None, status="QUEUED")]), _cfg()) == \
        ("waits", "CI running (2 of 3 checks pending)")
    # a pending check outranks one that failed
    assert land.readiness(row, task, _pr(rollup=running + [_check("e2e", "FAILURE")]), _cfg()) == \
        ("waits", "CI running (1 of 3 checks pending)")

    # failed checks, none pending
    assert land.readiness(row, task, _pr(rollup=[_check("tests"), _check("fmt", "FAILURE"),
                                                _check("e2e", "TIMED_OUT")]), _cfg()) == \
        ("waits", "CI failed (factory / fmt, factory / e2e)")
    # ... including a failed status context
    assert land.readiness(row, task, _pr(rollup=[_status("ci/external", "FAILURE")]), _cfg()) == \
        ("waits", "CI failed (ci/external)")

    # no checks on the head at all, while the config requires at least one
    assert land.readiness(row, task, _pr(rollup=[]), _cfg()) == ("waits", "no CI checks on its head yet")


def test_a_pushed_head_or_a_pr_on_another_base_waits_for_a_human(tmp_path):
    row, task = _row(tmp_path / "a"), TASKS["demo-t01"]

    # someone else pushed to the PR's branch: the head isn't the factory's candidate
    assert land.readiness(row, task, _pr(head=PUSHED), _cfg()) == ("human", "someone else pushed to it")
    # ... before GitHub's mergeability is even read
    assert land.readiness(row, task, _pr(head=PUSHED, mergeable="UNKNOWN"), _cfg()) == \
        ("human", "someone else pushed to it")

    # a PR on another branch targets somewhere else — even when the trunk the task was built on
    # is not the configured one
    elsewhere = _row(tmp_path / "b", trunk="main", base_ref="main")
    for pr in (_pr(base="main"), _pr(base="main", head=PUSHED), _pr(base="main", mergeable="UNKNOWN")):
        assert land.readiness(elsewhere, task, pr, _cfg()) == \
            ("human", f"targets main, not the trunk {TRUNK}")


def test_risk_high_and_steering_paths_wait_for_a_human(tmp_path):
    low, high = TASKS["demo-t01"], TASKS["demo-t02"]
    row = _row(tmp_path / "a")

    # a high-risk contract is a human's call, once everything else is ready
    assert land.readiness(_row(tmp_path / "b", "demo-t02"), high, _pr(), _cfg()) == ("human", "risk: high")

    # so is a change under .factory/ or .github/, or to a guidance file
    assert land.readiness(row, low, _pr(files=("docs/x.md", ".factory/agents/lander.md")), _cfg()) == \
        ("human", "changes .factory/agents/lander.md")
    assert land.readiness(row, low, _pr(files=(".github/workflows/ci.yml", ".factory/config.yaml")), _cfg()) == \
        ("human", "changes .github/workflows/ci.yml")
    # the first such path in the PR's files is the one named
    assert land.readiness(row, low, _pr(files=("src/ok.txt", "AGENTS.md", ".github/x.yml")), _cfg()) == \
        ("human", "changes AGENTS.md")
    # only paths under those directories count, and only the config's guidance files do
    assert land.readiness(row, low, _pr(files=(".factoryrc", "src/x.py")), _cfg()) == ("ready", None)
    assert land.readiness(row, low, _pr(files=("CLAUDE.md",)), _cfg(guidance=("AGENTS.md",))) == ("ready", None)

    # the contract's risk comes before the files it changes, and neither outranks an unready PR
    assert land.readiness(_row(tmp_path / "c", "demo-t02"), high,
                          _pr(files=(".factory/config.yaml",)), _cfg()) == ("human", "risk: high")
    assert land.readiness(_row(tmp_path / "d", "demo-t02"), high,
                          _pr(rollup=[_check("fmt", "FAILURE")]), _cfg()) == \
        ("waits", "CI failed (factory / fmt)")

    # a behind trunk doesn't outrank the human decision a high-risk contract needs (land-fix-t02)
    assert land.readiness(_row(tmp_path / "e", "demo-t02"), high, _pr(merge_state="BEHIND"), _cfg()) == \
        ("human", "risk: high")


# ------------------------------------------------------------------------ factory land --dry-run

LAND_CONFIG = f"trunk: {TRUNK}\nland:\n  release: main\n"
BASE = "d" * 40                       # where the trunk was when each task branched off
H1, H2, H3, H4, H5, H6 = ("a" * 40, "b" * 40, "e" * 40, "3" * 40, "4" * 40, "5" * 40)
OPEN = ("alpha-t02", "alpha-t01", "alpha-t03", "zoo-t01")   # the open factory PRs, in plan order
ZOO_NOTE = "a review requests changes (@alice): `factory run zoo-t01` addresses them"


def _contract(tid, goal, depends=()):
    return (f"- id: {tid}\n"
            f"  goal: \"{goal}\"\n"
            f"  spec_refs: []\n"
            f"  depends_on: [{', '.join(depends)}]\n"
            f"  non_goals: []\n"
            f"  acceptance: [\"{goal} done\"]\n"
            f"  verification: [\"true\"]\n"
            f"  risk: low\n")


ALPHA = (_contract("alpha-t02", "Second thing first") +
         _contract("alpha-t01", "First thing, second in its plan") +
         _contract("alpha-t03", "Stacked on its dependency", ("alpha-t02",)))
ZOO = (_contract("zoo-t01", "A review still requests changes") +
       _contract("zoo-t02", "Merged already") +
       _contract("zoo-t03", "Still queued"))
SOLO = _contract("solo-t01", "Merged, nothing open")


@pytest.fixture
def land_repo(repo, home, fake_gh, monkeypatch):
    """A repo on the dev trunk with land configured, three plans (alpha, solo, zoo — discovered in
    that order), a board row per task and each PR on GitHub. The dry run reads exactly these."""
    monkeypatch.chdir(repo)
    (repo / ".factory/config.yaml").write_text(LAND_CONFIG)
    (repo / "docs/plans/demo/demo.md").unlink()          # this repo has only the plans below
    tasks = []
    for name, body in (("alpha", ALPHA), ("solo", SOLO), ("zoo", ZOO)):
        (repo / f"docs/plans/{name}").mkdir()
        (repo / f"docs/plans/{name}/{name}.md").write_text(plan_text(body))
        tasks += parse_text(plan_text(body), f"docs/plans/{name}/{name}.md")
    db = open_db(home)
    for t in tasks:
        db.upsert_task(t)
    db.update("alpha-t02", status="pr_open", candidate_sha=H1, base_ref=TRUNK, base_sha=BASE,
              trunk=TRUNK, pr_url="https://github.test/pr/1")
    db.update("alpha-t01", status="pr_open", candidate_sha=H2, base_ref=TRUNK, base_sha=BASE,
              trunk=TRUNK, pr_url="https://github.test/pr/2")
    db.update("alpha-t03", status="pr_open", candidate_sha=H3, base_ref="factory/alpha-t02",
              base_sha=H1, trunk=TRUNK, stacked_on="alpha-t02", pr_url="https://github.test/pr/3")
    db.update("zoo-t01", status="changes_requested", candidate_sha=H4, base_ref=TRUNK, base_sha=BASE,
              trunk=TRUNK, pr_url="https://github.test/pr/4", note=ZOO_NOTE)
    db.update("zoo-t02", status="merged", candidate_sha=H5, base_ref=TRUNK, trunk=TRUNK,
              pr_url="https://github.test/pr/5")
    db.update("solo-t01", status="merged", candidate_sha=H6, base_ref=TRUNK, trunk=TRUNK,
              pr_url="https://github.test/pr/6")

    def gh_pr(number, base, head, state="OPEN", files=("src/a.txt",)):
        return {"url": f"https://github.test/pr/{number}", "state": state, "base": base,
                "baseRefName": base, "mergeable": "MERGEABLE", "headRefOid": head,
                "commits": [{"oid": head}], "statusCheckRollup": GREEN,
                "files": [{"path": p} for p in files]}

    fake_gh.write_text(json.dumps({"calls": [], "prs": {
        "factory/alpha-t02": gh_pr(1, TRUNK, H1),
        "factory/alpha-t01": gh_pr(2, TRUNK, H2, files=("src/b.txt", ".factory/config.yaml")),
        "factory/alpha-t03": gh_pr(3, "factory/alpha-t02", H3),
        "factory/zoo-t01": gh_pr(4, TRUNK, H4),
        "factory/zoo-t02": gh_pr(5, TRUNK, H5, state="MERGED"),
        "factory/solo-t01": gh_pr(6, TRUNK, H6, state="MERGED"),
    }}))
    git(repo, "push", "-q", "origin", f"main:refs/heads/{TRUNK}")   # the trunk exists on origin
    git(repo, "branch", "-q", TRUNK)
    return repo


def _pr_lines(text, ids=OPEN):
    """The dry run's PR lines, in the order they printed."""
    return [l for l in text.splitlines() if l.split()[:1] and l.split()[0] in ids]


def _shape(line, tid, verdict, url):
    """One dry-run line: the task id, `ready` or the reason, then the PR URL, in that order."""
    assert re.fullmatch(rf"{re.escape(tid)}\s+{re.escape(verdict)}\s+{re.escape(url)}", line.rstrip()), \
        f"expected `{tid} … {verdict} … {url}`, got {line!r}"


def test_dry_run_prints_each_open_pr_and_changes_nothing(land_repo, home, fake_gh, capsys):
    db = open_db(home)
    board = [dict(r) for r in db.tasks()]
    github = json.loads(fake_gh.read_text())

    assert main(["land", "--dry-run"]) == 0
    out = capsys.readouterr()
    text = out.out + out.err
    # one line per open factory PR, in plan order (not task id order): alpha's tasks in the plan's
    # order, then zoo's
    lines = _pr_lines(text)
    assert [l.split()[0] for l in lines] == list(OPEN)
    _shape(lines[0], "alpha-t02", "ready", "https://github.test/pr/1")
    _shape(lines[1], "alpha-t01", "waits: the lander reviews it first and a person merges it.",
           "https://github.test/pr/2")
    _shape(lines[2], "alpha-t03", "waits: stacked on alpha-t02", "https://github.test/pr/3")
    _shape(lines[3], "zoo-t01", "needs you: @alice requested changes.", "https://github.test/pr/4")
    # merged, queued and PR-less tasks have no open factory PR
    assert not _pr_lines(text, ("zoo-t02", "zoo-t03", "solo-t01"))

    # it changes nothing: the board and its runs are untouched, and GitHub saw reads only —
    # no refresh, no comment, no merge, no model call (reading the trunk's checks included)
    assert [dict(r) for r in db.tasks()] == board
    assert list(db.conn.execute("SELECT * FROM runs")) == []
    calls = json.loads(fake_gh.read_text())["calls"]
    assert calls and all(c[:2] in (["pr", "view"], ["pr", "list"])
                         or (c[0] == "api" and "/commits/" in " ".join(c[1:])) for c in calls)
    assert json.loads(fake_gh.read_text())["prs"] == github["prs"]

    # --plan selects plans, repeats, and --no-sandbox is accepted
    assert main(["land", "--dry-run", "--plan", "alpha"]) == 0
    out = capsys.readouterr()
    assert [l.split()[0] for l in _pr_lines(out.out + out.err)] == \
        ["alpha-t02", "alpha-t01", "alpha-t03"]
    assert main(["land", "--dry-run", "--plan", "alpha", "--plan", "zoo", "--no-sandbox"]) == 0
    out = capsys.readouterr()
    assert [l.split()[0] for l in _pr_lines(out.out + out.err)] == list(OPEN)

    # a plan whose tasks are all merged has no open factory PR
    assert main(["land", "--dry-run", "--plan", "solo"]) == 0
    out = capsys.readouterr()
    assert "no open factory PRs" in out.out + out.err
    assert not _pr_lines(out.out + out.err)

    # and so does a board where nothing is open any more, on GitHub as on the board
    for tid in OPEN:
        db.update(tid, status="merged")
    state = json.loads(fake_gh.read_text())
    state["prs"] = {head: {**pr, "state": "MERGED"} for head, pr in state["prs"].items()}
    fake_gh.write_text(json.dumps(state))
    assert main(["land", "--dry-run"]) == 0
    out = capsys.readouterr()
    assert "no open factory PRs" in out.out + out.err
    assert not _pr_lines(out.out + out.err)


def test_land_refuses_without_land_config(repo, home, fake_gh, monkeypatch, capsys):
    monkeypatch.chdir(repo)      # the fixture's config has no land: block

    assert main(["land", "--dry-run"]) == 1
    text = capsys.readouterr()
    assert "land: is not configured in .factory/config.yaml: factory land merges only into a " \
           "configured trunk" in text.out + text.err
    assert main(["land"]) == 1
    text = capsys.readouterr()
    assert "land: is not configured in .factory/config.yaml" in text.out + text.err

    # with land: configured, --plan must name a plan file
    (repo / ".factory/config.yaml").write_text(LAND_CONFIG)
    assert main(["land", "--dry-run", "--plan", "nope"]) == 1
    text = capsys.readouterr()
    assert "nope is not a plan (a plan's file name without .md)" in text.out + text.err

    # ... and an existing plan with an empty board is a dry run with nothing to land
    assert main(["land", "--dry-run", "--plan", "demo"]) == 0
    text = capsys.readouterr()
    assert "no open factory PRs" in text.out + text.err


def test_a_behind_pr_waits_for_the_replay_land_makes(land_repo, home, fake_gh, capsys):
    """A PR GitHub reports as BEHIND waits for the replay land makes, not for a human: readiness
    says so only when nothing else blocks the PR, the dry run prints it as such, and the fake gh
    reports a PR's mergeStateStatus from its state file, CLEAN when it doesn't say (land-fix-t02)."""
    def view(field):
        p = subprocess.run(["gh", "pr", "view", "https://github.test/pr/1", "--json", field],
                           cwd=land_repo, capture_output=True, text=True)
        assert p.returncode == 0 and p.stdout.strip(), p.stderr
        return json.loads(p.stdout)[field]

    # the fake gh reports a PR's mergeStateStatus from its state file, CLEAN by default
    assert view("mergeStateStatus") == "CLEAN"
    state = _github(fake_gh)
    state["prs"]["factory/alpha-t02"]["mergeStateStatus"] = "BEHIND"   # ready but for this
    state["prs"]["factory/alpha-t01"]["mergeStateStatus"] = "BEHIND"   # and blocked by more
    fake_gh.write_text(json.dumps(state))
    assert view("mergeStateStatus") == "BEHIND"

    # readiness: behind the trunk, and only for a PR that would otherwise be ready
    cfg = C.load(land_repo)
    tasks = {t.id: t for t in parse_text(plan_text(ALPHA), "docs/plans/alpha/alpha.md")}
    prs = _github(fake_gh)["prs"]
    verdict, reason = land.readiness(open_db(home).task("alpha-t02"), tasks["alpha-t02"],
                                     prs["factory/alpha-t02"], cfg)
    assert verdict == "waits" and reason.startswith(f"behind {TRUNK}")
    assert land.readiness(open_db(home).task("alpha-t01"), tasks["alpha-t01"],
                          prs["factory/alpha-t01"], cfg) == ("human", "changes .factory/config.yaml")

    # the dry run prints it as waiting for the replay, and prints the other blockers as before
    assert main(["land", "--dry-run"]) == 0
    out = capsys.readouterr()
    lines = _pr_lines(out.out + out.err)
    _shape(lines[0], "alpha-t02", f"waits: behind {TRUNK} (land replays it)", "https://github.test/pr/1")
    _shape(lines[1], "alpha-t01", "waits: the lander reviews it first and a person merges it.",
           "https://github.test/pr/2")


# -------------------------------------------------------------------------- real land passes

LIVE_BODY = (_contract("demo-t01", "The bottom of a stack") +
             _contract("demo-t02", "The top of a stack", ("demo-t01",)) +
             "- id: human-t01\n"
             "  goal: \"A human merges this\"\n"
             "  spec_refs: []\n"
             "  depends_on: []\n"
             "  non_goals: []\n"
             "  acceptance: [\"Reviewed\"]\n"
             "  verification: [\"true\"]\n"
             "  risk: high\n")
LIVE_TASKS = {t.id: t for t in parse_text(plan_text(LIVE_BODY), "docs/plans/demo/demo.md")}


@pytest.fixture
def live_land(repo, home, fake_gh, monkeypatch):
    """A real origin and board with two low-risk stackable tasks and one high-risk task."""
    monkeypatch.chdir(repo)
    # The trunk carries no CI checks here (`require_checks: false`), so a head with no checks counts
    # as green: the green-trunk gate itself is what the checked_land fixture below exercises.
    (repo / ".factory/config.yaml").write_text(
        "trunk: main\nland:\n  release: release\n  method: squash\n  require_checks: false\n")
    (repo / "docs/plans/demo/demo.md").write_text(plan_text(LIVE_BODY))
    db = open_db(home)
    for task in LIVE_TASKS.values():
        db.upsert_task(task)
    fake_gh.write_text(json.dumps({"calls": [], "prs": {}, "origin": git(repo, "remote", "get-url", "origin")}))
    return repo


def _live_pr(repo, home, fake_gh, tid, base="main", stacked_on=None):
    """Commit and push a factory branch, open its PR, and put both sides of the board in sync."""
    import subprocess

    branch = f"factory/{tid}"
    source = base if base.startswith("factory/") else "main"
    base_sha = git(repo, "rev-parse", source)
    git(repo, "checkout", "-q", "-B", branch, source)
    path = repo / "src" / f"{tid}.txt"
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"{tid}\n")
    git(repo, "add", str(path.relative_to(repo)))
    git(repo, "commit", "-q", "-m", f"build {tid}")
    head = git(repo, "rev-parse", "HEAD")
    git(repo, "push", "-q", "-u", "origin", branch)
    url = subprocess.run(["gh", "pr", "create", "--base", base, "--head", branch,
                          "--title", f"Title for {tid}", "--body", f"Body and checks for {tid}"],
                         cwd=repo, capture_output=True, text=True, check=True).stdout.strip()
    git(repo, "checkout", "-q", "main")
    state = json.loads(fake_gh.read_text())
    state["prs"][branch].update({
        "baseRefName": base, "headRefOid": head, "headRefName": branch, "mergeable": "MERGEABLE",
        "commits": [{"oid": head}], "statusCheckRollup": GREEN, "files": [{"path": f"src/{tid}.txt"}],
        "issue_comments": [], "reviews": [], "comments": [],
    })
    fake_gh.write_text(json.dumps(state))
    db = open_db(home)
    db.update(tid, status="pr_open", branch=branch, pr_url=url, candidate_sha=head, base_ref=base,
              base_sha=base_sha, trunk="main", stacked_on=stacked_on, note=None)
    return head, url


def _passing_gates(home, tid, head, report="PASS unit_tests: all tests passed"):
    db = open_db(home)
    run_id = db.start_run(tid, "verify", db.task(tid)["attempts"], step="gates")
    db.finish_run(run_id, "pass", report, sha=head)


def _scripted_lander(monkeypatch, *decisions):
    """A lander script that writes the same run record as the real lander and captures its brief."""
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
        return land.lander.Review(decision, report, None)

    monkeypatch.setattr(land.lander, "review", review)
    return calls


def _github(fake_gh):
    return json.loads(fake_gh.read_text())


def _sync_head(fake_gh, tid, head, base="main", rollup=GREEN):
    state = _github(fake_gh)
    state["prs"][f"factory/{tid}"].update({"headRefOid": head, "commits": [{"oid": head}], "base": base,
                                               "baseRefName": base, "statusCheckRollup": list(rollup),
                                               "mergeable": "MERGEABLE"})
    fake_gh.write_text(json.dumps(state))


def test_land_merges_a_ready_pr_at_the_reviewed_head(live_land, home, fake_gh, monkeypatch):
    head, url = _live_pr(live_land, home, fake_gh, "demo-t01")
    _passing_gates(home, "demo-t01", head, "PASS unit_tests: gate table at the reviewed head")
    db = open_db(home)
    review_id = db.start_run("demo-t01", "review", 0, step="review")
    db.finish_run(review_id, "approve", "The build reviewer approved this head.", sha=head)
    old_id = db.start_run("demo-t01", "land", 0, step="review")
    db.finish_run(old_id, "hold", "An earlier head had a finding.", sha="0" * 40)
    state = _github(fake_gh)
    pr = state["prs"]["factory/demo-t01"]
    pr["issue_comments"] = [{"body": "Please answer the conversation", "user": {"login": "alice"}}]
    pr["comments"] = [{"body": "An inline remark", "path": "src/demo-t01.txt", "line": 1,
                       "user": {"login": "bob"}}]
    fake_gh.write_text(json.dumps(state))
    calls = _scripted_lander(monkeypatch, "MERGE")

    assert main(["land", "--no-sandbox", "--model", "fake:lander"]) == 0, _github(fake_gh)

    brief = calls[0]
    assert brief["head"] == head and brief["title"] == "Title for demo-t01"
    assert brief["body"] == "Body and checks for demo-t01" and brief["model"] == "fake:lander"
    assert "gate table at the reviewed head" in brief["gates"]
    assert ("factory / tests", "SUCCESS") in brief["checks"]
    assert "build reviewer approved" in brief["review_report"]
    assert ("alice", "Please answer the conversation") in brief["conversation"]
    assert ("bob", "src/demo-t01.txt:1 — An inline remark") in brief["inline_comments"]
    assert "earlier head had a finding" in brief["earlier_findings"]
    assert brief["worktree"].exists() is False       # removed after the scripted review returns

    state = _github(fake_gh)
    assert state["prs"]["factory/demo-t01"]["state"] == "MERGED"
    merge_calls = [c for c in state["calls"] if c[0] == "api" and "PUT" in c]
    assert len(merge_calls) == 1
    assert f"merge_method=squash" in merge_calls[0] and f"sha={head}" in merge_calls[0]
    landed = [c["body"] for c in state["prs"]["factory/demo-t01"]["issue_comments"]
              if c["body"].startswith("Landed on main by factory land")]
    assert len(landed) == 1 and "The head is ready" in landed[0]
    assert db.task("demo-t01")["status"] == "merged"
    merged = db.conn.execute("SELECT * FROM runs WHERE role='land' AND step='merge'").fetchall()
    assert len(merged) == 1 and merged[0]["outcome"] == "merged" and merged[0]["sha"] == head
    merge_record = db.conn.execute("SELECT * FROM runs WHERE task_id='demo-t01' AND role='merge'").fetchone()
    assert merge_record["outcome"] == "as_built" and merge_record["sha"] == head
    assert not list((home / "review").glob("*"))


def test_a_head_without_passing_gates_is_gated_first_and_failing_gates_hold_it(
        live_land, home, fake_gh, monkeypatch):
    import subprocess

    head, _ = _live_pr(live_land, home, fake_gh, "demo-t01")
    gate_calls = []

    def failing_gates(task, worktree, base, sha, sandbox, cfg):
        gate_calls.append((worktree, base, sha))
        assert git(worktree, "rev-parse", "HEAD") == head
        assert subprocess.run(["git", "symbolic-ref", "-q", "HEAD"], cwd=worktree,
                              capture_output=True).returncode != 0       # detached
        return [land.G.Gate("unit_tests", False, "test_result: FAILED; unit_tests failed output")]

    monkeypatch.setattr(land.G, "run_gates", failing_gates)
    calls = _scripted_lander(monkeypatch, "MERGE")

    assert main(["land", "--no-sandbox"]) == 0
    assert not calls                         # failing deterministic gates never call the model
    assert len(gate_calls) == 1 and gate_calls[0][2] == head
    assert gate_calls[0][1] == git(live_land, "merge-base", "origin/main", head)
    assert not gate_calls[0][0].exists()
    db = open_db(home)
    gates = db.conn.execute("SELECT * FROM runs WHERE role='land' AND step='gates'").fetchone()
    assert gates["outcome"] == "fail" and gates["sha"] == head
    held = db.conn.execute("SELECT * FROM runs WHERE role='land' AND step='review'").fetchone()
    assert held["outcome"] == "hold" and "unit_tests failed output" in held["report"]
    row = db.task("demo-t01")
    # failing gates hold the PR as the lander does: sent back for rework, pointing at that run
    assert row["status"] == "changes_requested" and "lander holds" in row["note"]
    assert row["land_hold"] == held["id"] and row["land_holds"] == 1
    pr = _github(fake_gh)["prs"]["factory/demo-t01"]
    assert pr["state"] == "OPEN"
    assert pr["issue_comments"][0]["body"].startswith(f"The lander holds this PR at {head}")
    assert "unit_tests failed output" in pr["issue_comments"][0]["body"]


def test_a_hold_comments_its_findings_and_does_not_merge(live_land, home, fake_gh, monkeypatch):
    head, _ = _live_pr(live_land, home, fake_gh, "demo-t01")
    _passing_gates(home, "demo-t01", head)
    _scripted_lander(monkeypatch, "HOLD")

    assert main(["land", "--no-sandbox"]) == 0
    assert main(["land", "--no-sandbox"]) == 0       # a held head is not reviewed or commented again

    db = open_db(home)
    row = db.task("demo-t01")
    # the hold sends the PR back for rework: the task is changes_requested, pointing at that run
    assert row["status"] == "changes_requested" and "lander holds" in row["note"]
    reviews = db.conn.execute("SELECT * FROM runs WHERE role='land' AND step='review'").fetchall()
    assert len(reviews) == 1 and reviews[0]["outcome"] == "hold" and reviews[0]["sha"] == head
    assert row["land_hold"] == reviews[0]["id"] and row["land_holds"] == 1
    pr = _github(fake_gh)["prs"]["factory/demo-t01"]
    comments = [c["body"] for c in pr["issue_comments"] if c["body"].startswith("The lander holds this PR")]
    assert len(comments) == 1 and "src/example.py:1: fix this finding" in comments[0]
    assert pr["state"] == "OPEN"
    assert not [c for c in _github(fake_gh)["calls"] if "PUT" in c]


def test_each_head_is_reviewed_once(live_land, home, fake_gh, monkeypatch):
    first, _ = _live_pr(live_land, home, fake_gh, "demo-t01")
    _passing_gates(home, "demo-t01", first)
    calls = _scripted_lander(monkeypatch, "HOLD")
    assert main(["land", "--no-sandbox"]) == 0
    assert main(["land", "--no-sandbox"]) == 0
    assert len(calls) == 1

    git(live_land, "checkout", "-q", "factory/demo-t01")
    (live_land / "src/demo-t01.txt").write_text("a new head\n")
    git(live_land, "add", "src/demo-t01.txt")
    git(live_land, "commit", "-q", "-m", "new head")
    second = git(live_land, "rev-parse", "HEAD")
    git(live_land, "push", "-q", "origin", "factory/demo-t01")
    git(live_land, "checkout", "-q", "main")
    _sync_head(fake_gh, "demo-t01", second)
    open_db(home).update("demo-t01", candidate_sha=second, note=None)
    _passing_gates(home, "demo-t01", second)

    assert main(["land", "--no-sandbox"]) == 0
    assert [c["head"] for c in calls] == [first, second]


def test_a_head_without_a_verdict_is_retried_at_most_twice(live_land, home, fake_gh, monkeypatch):
    head, _ = _live_pr(live_land, home, fake_gh, "demo-t01")
    _passing_gates(home, "demo-t01", head)
    calls = _scripted_lander(monkeypatch, None)

    for _ in range(3):
        assert main(["land", "--no-sandbox"]) == 0
    assert len(calls) == 2
    runs = open_db(home).conn.execute(
        "SELECT * FROM runs WHERE role='land' AND step='review' AND outcome='no_verdict'").fetchall()
    assert len(runs) == 2 and all(r["sha"] == head for r in runs)
    pr = _github(fake_gh)["prs"]["factory/demo-t01"]
    assert pr["state"] == "OPEN"
    assert len(pr["issue_comments"]) == 1               # only the needs-you handoff, no review comment
    assert pr["issue_comments"][0]["body"].startswith("<!-- factory-land ")


def test_a_merge_github_refuses_is_retried_without_a_new_review(live_land, home, fake_gh, monkeypatch, capsys):
    head, _ = _live_pr(live_land, home, fake_gh, "demo-t01")
    _passing_gates(home, "demo-t01", head)
    calls = _scripted_lander(monkeypatch, "MERGE")
    state = _github(fake_gh)
    state["refuse_merges"] = [1]
    fake_gh.write_text(json.dumps(state))

    assert main(["land", "--no-sandbox"]) == 1
    assert "Pull Request is not mergeable" in capsys.readouterr().out
    assert open_db(home).task("demo-t01")["status"] == "pr_open"
    state = _github(fake_gh)
    state["refuse_merges"] = []
    fake_gh.write_text(json.dumps(state))

    assert main(["land", "--no-sandbox"]) == 0
    assert len(calls) == 1
    merge_calls = [c for c in _github(fake_gh)["calls"] if c[0] == "api" and "PUT" in c]
    assert len(merge_calls) == 2 and all(f"sha={head}" in c for c in merge_calls)
    assert len(open_db(home).conn.execute(
        "SELECT * FROM runs WHERE role='land' AND step='merge' AND outcome='merged'").fetchall()) == 1


def test_human_only_prs_get_one_comment_per_head_and_are_never_merged(live_land, home, fake_gh, monkeypatch):
    head, _ = _live_pr(live_land, home, fake_gh, "human-t01")
    _passing_gates(home, "human-t01", head)
    calls = _scripted_lander(monkeypatch, "MERGE")

    assert main(["land", "--no-sandbox"]) == 0
    assert main(["land", "--no-sandbox"]) == 0
    assert len(calls) == 1
    pr = _github(fake_gh)["prs"]["factory/human-t01"]
    comments = [c["body"] for c in pr["issue_comments"]
                if c["body"].startswith("factory land won't merge this PR (risk: high): a human merges it")]
    assert len(comments) == 1 and "The head is ready" in comments[0]
    assert pr["state"] == "OPEN" and not [c for c in _github(fake_gh)["calls"] if "PUT" in c]


def test_land_never_merges_off_the_trunk(live_land, home, fake_gh, monkeypatch):
    head, _ = _live_pr(live_land, home, fake_gh, "demo-t01", base="release")
    _passing_gates(home, "demo-t01", head)
    calls = _scripted_lander(monkeypatch, "MERGE")

    assert main(["land", "--no-sandbox"]) == 0
    assert not calls
    pr = _github(fake_gh)["prs"]["factory/demo-t01"]
    assert pr["state"] == "OPEN"
    assert len(pr["issue_comments"]) == 1
    assert pr["issue_comments"][0]["body"].startswith("<!-- factory-land ")
    assert not [c for c in _github(fake_gh)["calls"] if "PUT" in c]

    # Even a pre-existing MERGE verdict cannot land into the configured release branch.
    db = open_db(home)
    run_id = db.start_run("demo-t01", "land", 0, step="review")
    db.finish_run(run_id, "merge", "Old verdict.\n\nVERDICT: MERGE", sha=head)
    assert main(["land", "--no-sandbox"]) == 0
    assert not calls and _github(fake_gh)["prs"]["factory/demo-t01"]["state"] == "OPEN"
    assert not [c for c in _github(fake_gh)["calls"] if "PUT" in c]


def test_watch_repeats_the_pass_and_one_land_runs_per_board(live_land, home, monkeypatch, capsys):
    import os
    from factory import cli

    refreshes = []
    real_refresh = cli._refresh

    def counted_refresh(db):
        refreshes.append(db)
        return real_refresh(db)

    sleeps = []

    def stop_after_two(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_refresh", counted_refresh)
    # Replace the CLI's module reference, not process-wide time.sleep: an unrelated background
    # sleeper must not consume this watch test's passes or raise its KeyboardInterrupt.
    monkeypatch.setattr(cli, "time", SimpleNamespace(sleep=stop_after_two))
    assert main(["land", "--watch", "--poll", "0.01"]) == 0
    assert len(refreshes) == 2 and sleeps == [0.01, 0.01]
    assert not (home / "land.pid").exists()
    output = capsys.readouterr().out
    assert "factory land stopped" in output
    assert all(line[:4].isdigit() and line[4:5] == "-" for line in output.splitlines()
               if "no open factory PRs" in line or "next land pass" in line)

    (home / "land.pid").write_text(str(os.getpid()))
    assert main(["land"]) == 1
    assert f"factory land is already running on this board (pid {os.getpid()})" in capsys.readouterr().err
    (home / "land.pid").unlink()

    default_poll = []

    def stop_first(seconds):
        default_poll.append(seconds)
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "time", SimpleNamespace(sleep=stop_first))
    assert main(["land", "--watch"]) == 0
    assert default_poll == [120]
    assert not (home / "land.pid").exists()


def test_land_takes_a_stack_to_the_trunk_bottom_up(live_land, home, fake_gh, monkeypatch):
    bottom, _ = _live_pr(live_land, home, fake_gh, "demo-t01")
    top, _ = _live_pr(live_land, home, fake_gh, "demo-t02", base="factory/demo-t01",
                      stacked_on="demo-t01")
    _passing_gates(home, "demo-t01", bottom)
    calls = _scripted_lander(monkeypatch, "MERGE")
    gate_calls = []

    def passing_gates(task, worktree, base, sha, sandbox, cfg):
        gate_calls.append((task.id, worktree, base, sha))
        return [land.G.Gate("unit_tests", True, "all tests passed")]

    monkeypatch.setattr(land.G, "run_gates", passing_gates)

    assert main(["land", "--no-sandbox"]) == 0
    db = open_db(home)
    assert db.task("demo-t01")["status"] == "merged"
    assert db.task("demo-t02")["status"] == "pr_open"
    restacked = db.task("demo-t02")["candidate_sha"]
    assert restacked != top and db.task("demo-t02")["base_ref"] == "main"
    assert db.task("demo-t02")["stacked_on"] is None
    assert [c["head"] for c in calls] == [bottom]       # the top belongs to a later pass
    assert not gate_calls
    state = _github(fake_gh)
    assert state["prs"]["factory/demo-t01"]["state"] == "MERGED"
    assert state["prs"]["factory/demo-t02"]["state"] == "OPEN"

    pending = [{"__typename": "CheckRun", "workflowName": "factory", "name": "tests",
                "status": "IN_PROGRESS", "conclusion": None}]
    _sync_head(fake_gh, "demo-t02", restacked, rollup=pending)
    assert main(["land", "--no-sandbox"]) == 0
    assert len(calls) == 1 and not gate_calls            # CI must pass before gates and review

    _sync_head(fake_gh, "demo-t02", restacked)
    assert main(["land", "--no-sandbox"]) == 0
    assert [c["head"] for c in calls] == [bottom, restacked]
    assert gate_calls == [("demo-t02", gate_calls[0][1], gate_calls[0][2], restacked)]
    assert gate_calls[0][2] == git(live_land, "merge-base", "origin/main", restacked)
    assert db.task("demo-t02")["status"] == "merged"
    assert _github(fake_gh)["prs"]["factory/demo-t02"]["state"] == "MERGED"
    git(live_land, "fetch", "-q", "origin", "main")
    assert git(live_land, "show", "origin/main:src/demo-t01.txt").strip() == "demo-t01"
    assert git(live_land, "show", "origin/main:src/demo-t02.txt").strip() == "demo-t02"
    assert not list((home / "review").glob("*"))
    assert not list((home / "restack").glob("*"))


# ------------------------------------------------------- behind the trunk, replayed by land (land-fix-t02)


def _behind(fake_gh, tid, status="BEHIND"):
    """GitHub's mergeStateStatus for a PR, as its state file reports it."""
    state = _github(fake_gh)
    state["prs"][f"factory/{tid}"]["mergeStateStatus"] = status
    fake_gh.write_text(json.dumps(state))


def _sync_replay_head(fake_gh, tid, head, rollup=GREEN):
    """GitHub after a replay push: the PR's head is the new sha, CI has run on it green, and the
    branch is up to date with the trunk again (mergeStateStatus CLEAN)."""
    state = _github(fake_gh)
    state["prs"][f"factory/{tid}"].update(
        {"headRefOid": head, "commits": [{"oid": head}], "statusCheckRollup": list(rollup),
         "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN"})
    fake_gh.write_text(json.dumps(state))


def _advance_trunk(repo, message="the trunk moves on"):
    """Move the trunk one commit and push it, so PRs built on its old head are behind it."""
    git(repo, "checkout", "-q", "main")
    path = repo / "src" / "trunk.txt"
    path.parent.mkdir(exist_ok=True)
    path.write_text("a change the PRs don't touch\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    git(repo, "push", "-q", "origin", "main")
    return git(repo, "rev-parse", "origin/main")


def _pushed(monkeypatch):
    """Every git push's arguments, recorded around the real call: land's replay push among them."""
    pushes = []
    real = subprocess.run

    def run_recording(args=None, *rest, **kwargs):
        done = real(args, *rest, **kwargs)
        if args and args[:1] == ["git"] and "push" in args:
            pushes.append(list(args))
        return done

    monkeypatch.setattr(subprocess, "run", run_recording)
    return pushes


def _leased(pushes):
    """The force pushes, and so the lease each one carries."""
    return [p for p in pushes if any(a.startswith("--force-with-lease=refs/heads/") for a in p)]


def test_land_replays_the_next_behind_pr_onto_the_trunk(live_land, home, fake_gh, monkeypatch):
    """A pass replays only the first behind PR in plan order onto the trunk, with no agent: its
    commits are replayed leased on its old head, the board records the new head as the candidate
    and the trunk's sha as its base, the PR gets one comment, and everything else — the other
    behind PRs, and the replayed PR's own landing, whose CI runs on the new head — waits for
    later passes."""
    first, _ = _live_pr(live_land, home, fake_gh, "demo-t01")
    second, _ = _live_pr(live_land, home, fake_gh, "demo-t02")
    pushes = _pushed(monkeypatch)
    calls = _scripted_lander(monkeypatch, "MERGE")
    gate_calls = []

    def passing_gates(task, worktree, base, sha, sandbox, cfg):
        gate_calls.append((task.id, sha))
        return [land.G.Gate("unit_tests", True, "all tests passed")]

    monkeypatch.setattr(land.G, "run_gates", passing_gates)

    trunk = _advance_trunk(live_land)      # both PRs are behind the trunk now, as GitHub reports them
    _behind(fake_gh, "demo-t01")
    _behind(fake_gh, "demo-t02")

    assert main(["land", "--no-sandbox"]) == 0      # one pass: only the first behind PR is replayed
    db = open_db(home)
    new = db.task("demo-t01")["candidate_sha"]
    assert new != first and db.task("demo-t01")["base_sha"] == trunk
    assert _tip(live_land, "factory/demo-t01") == new
    assert git(live_land, "rev-parse", f"{new}^") == trunk      # replayed onto the trunk's head
    assert git(live_land, "show", f"{new}:src/demo-t01.txt").strip() == "demo-t01"
    comments = [c["body"] for c in _github(fake_gh)["prs"]["factory/demo-t01"]["issue_comments"]]
    assert len(comments) == 1
    assert re.fullmatch(rf"Replayed onto main at {_at(trunk)} by factory land: no conflicts", comments[0])
    # it lands on a later pass, once CI has run on the new head: nothing merged, nothing reviewed
    assert _github(fake_gh)["prs"]["factory/demo-t01"]["state"] == "OPEN"
    assert not calls
    assert not [c for c in _github(fake_gh)["calls"] if "PUT" in c]

    # the push carried a lease on the old head, and only the first behind PR got one
    leased = _leased(pushes)
    assert len(leased) == 1
    assert f"--force-with-lease=refs/heads/factory/demo-t01:{first}" in leased[0]

    # the second behind PR waits for a later pass: nothing about it changed
    assert _tip(live_land, "factory/demo-t02") == second
    assert db.task("demo-t02")["candidate_sha"] == second
    assert _github(fake_gh)["prs"]["factory/demo-t02"]["issue_comments"] == []

    # with CI green on the new head, a later pass gates and reviews it there and lands it — and the
    # other behind PR, still behind the trunk as it now is, gets its replay in that later pass
    _sync_replay_head(fake_gh, "demo-t01", new)
    assert main(["land", "--no-sandbox"]) == 0
    assert gate_calls == [("demo-t01", new)]        # the gates ran at the new head
    assert [c["head"] for c in calls] == [new]      # and the lander reviewed it there, once
    assert _github(fake_gh)["prs"]["factory/demo-t01"]["state"] == "MERGED"
    assert open_db(home).task("demo-t01")["status"] == "merged"
    landed = _tip(live_land, "main")
    assert git(live_land, "show", f"{landed}:src/demo-t01.txt").strip() == "demo-t01"
    row = open_db(home).task("demo-t02")
    assert row["candidate_sha"] != second and row["base_sha"] == landed
    assert _tip(live_land, "factory/demo-t02") == row["candidate_sha"]
    assert git(live_land, "rev-parse", f"{row['candidate_sha']}^") == landed
    replays = [c["body"] for c in _github(fake_gh)["prs"]["factory/demo-t02"]["issue_comments"]
               if c["body"].startswith("Replayed onto")]
    assert len(replays) == 1
    assert re.fullmatch(rf"Replayed onto main at {_at(landed)} by factory land: no conflicts", replays[0])


def test_a_replay_waits_for_another_process_and_leaves_a_pr_it_moved(live_land, home, fake_gh, monkeypatch, capsys):
    """Land's replay takes the task's restack lock before it trusts the row its pass read: when another
    factory process moved the PR meanwhile, the replay pushes nothing and leaves it to the next pass."""
    head, _ = _live_pr(live_land, home, fake_gh, "demo-t01")
    trunk = _advance_trunk(live_land)
    db = open_db(home)
    row = db.task("demo-t01")                       # as the pass read it, before the other process moved it
    pushes = _pushed(monkeypatch)
    locked, release = threading.Event(), threading.Event()

    def other_process():
        with stack.task_lock(home, "demo-t01"):
            locked.set()
            release.wait(10)
            open_db(home).update("demo-t01", candidate_sha=trunk)

    other = threading.Thread(target=other_process)
    replay = threading.Thread(target=lambda: land._replay_behind(
        live_land, home, open_db(home), LIVE_TASKS["demo-t01"], row, C.load(live_land), trunk, land.event))
    other.start()
    assert locked.wait(10)
    replay.start()
    replay.join(0.5)
    assert replay.is_alive() and not pushes         # it waits while the other process holds the lock
    release.set()
    other.join(10)
    replay.join(10)
    assert not replay.is_alive()
    assert "demo-t01: its PR moved during this pass; the next pass looks at it again" in capsys.readouterr().out
    assert not pushes and _tip(live_land, "factory/demo-t01") == head
    assert db.task("demo-t01")["candidate_sha"] == trunk            # what the other process recorded


@pytest.mark.parametrize("failure", ["failed", "rejected"])
def test_a_replay_that_cannot_push_does_not_end_the_pass(live_land, home, fake_gh, monkeypatch, capsys, failure):
    """A replay whose push fails, or loses to a head somebody else pushed, is a line in the log: nothing
    changes on the board, the pass lands the ready PR after it, and land keeps running."""
    head, _ = _live_pr(live_land, home, fake_gh, "demo-t01")
    second, _ = _live_pr(live_land, home, fake_gh, "demo-t02")
    _passing_gates(home, "demo-t02", second, "PASS unit_tests")
    _scripted_lander(monkeypatch, "MERGE")
    _advance_trunk(live_land)
    _behind(fake_gh, "demo-t01")
    if failure == "rejected":
        someone = git(live_land, "commit-tree", f"{head}^{{tree}}", "-p", head, "-m", "someone else's commit")
        git(live_land, "push", "-q", "origin", f"{someone}:refs/heads/factory/demo-t01")
        line = "demo-t01: its PR moved; the next refresh takes up its head"
    else:
        run_git = stack.git

        def push_fails(cwd, *args, **kwargs):
            if args[0] == "push":
                raise PipelineError("git push: remote: fatal: early EOF")
            return run_git(cwd, *args, **kwargs)

        monkeypatch.setattr(stack, "git", push_fails)
        line = "demo-t01: couldn't replay it onto main, the next pass tries again: git push: remote: fatal: early EOF"
    db = open_db(home)
    before = db.task("demo-t01")

    assert main(["land", "--no-sandbox"]) == 0
    assert line in capsys.readouterr().out
    after = db.task("demo-t01")
    for column in ("status", "candidate_sha", "base_sha", "note"):
        assert after[column] == before[column]
    assert db.task("demo-t02")["status"] == "merged"


def test_an_unchanged_replay_keeps_the_lander_merge(live_land, home, fake_gh, monkeypatch):
    """A merge GitHub refuses because the head branch is out of date is treated as BEHIND on the
    next pass: the pass replays the commits onto the moved trunk, and since they are the same
    change (an equal patch-id), the MERGE the lander gave at the old head counts for the new head —
    no new lander review runs, and the gates run at the new head before the merge."""
    head, _ = _live_pr(live_land, home, fake_gh, "demo-t01")
    _passing_gates(home, "demo-t01", head)
    calls = _scripted_lander(monkeypatch, "MERGE")
    trunk = _advance_trunk(live_land)          # the head is out of date with the trunk
    state = _github(fake_gh)
    state["refuse_merges"] = [1]               # GitHub refuses the merge: the branch is behind
    fake_gh.write_text(json.dumps(state))

    assert main(["land", "--no-sandbox"]) == 1        # the refusal is reported; the MERGE is kept
    assert [c["head"] for c in calls] == [head]       # reviewed once, at the old head
    assert _github(fake_gh)["prs"]["factory/demo-t01"]["state"] == "OPEN"

    _behind(fake_gh, "demo-t01")               # GitHub now reports the refused PR as behind
    gate_calls = []

    def passing_gates(task, worktree, base, sha, sandbox, cfg):
        gate_calls.append(sha)
        return [land.G.Gate("unit_tests", True, "all tests passed")]

    monkeypatch.setattr(land.G, "run_gates", passing_gates)

    assert main(["land", "--no-sandbox"]) == 0         # the next pass replays it onto the trunk
    db = open_db(home)
    row = db.task("demo-t01")
    new = row["candidate_sha"]
    assert new != head and row["base_sha"] == trunk
    assert _tip(live_land, "factory/demo-t01") == new
    assert git(live_land, "rev-parse", f"{new}^") == trunk
    comments = [c["body"] for c in _github(fake_gh)["prs"]["factory/demo-t01"]["issue_comments"]
                if c["body"].startswith("Replayed onto")]
    assert len(comments) == 1
    assert re.fullmatch(rf"Replayed onto main at {_at(trunk)} by factory land: no conflicts", comments[0])
    assert _github(fake_gh)["prs"]["factory/demo-t01"]["state"] == "OPEN"   # merged on a later pass

    # the replayed commits are the same change: the old head's MERGE counts at the new head, so no
    # new lander review runs, and the gates run at the new head before the merge
    _sync_replay_head(fake_gh, "demo-t01", new)
    assert main(["land", "--no-sandbox"]) == 0
    assert [c["head"] for c in calls] == [head]       # still the one review, at the old head
    assert gate_calls == [new]                        # the gates ran at the new head, once
    assert _github(fake_gh)["prs"]["factory/demo-t01"]["state"] == "MERGED"
    merged = open_db(home).conn.execute(
        "SELECT * FROM runs WHERE role='land' AND step='merge'").fetchall()
    assert len(merged) == 1 and merged[0]["sha"] == new


def test_a_replay_that_does_not_apply_becomes_a_conflict(live_land, home, fake_gh, monkeypatch):
    """A behind PR whose commits don't apply onto the trunk is pushed nowhere: the task becomes a
    conflict with a note saying who fixes it, and nothing else happens — no comment about a
    replay, no review, no merge."""
    head, _ = _live_pr(live_land, home, fake_gh, "demo-t01")
    calls = _scripted_lander(monkeypatch, "MERGE")

    # the trunk moves, changing the same file the PR changes: the replay cannot apply
    git(live_land, "checkout", "-q", "main")
    (live_land / "src").mkdir(exist_ok=True)
    (live_land / "src" / "demo-t01.txt").write_text("changed on the trunk\n")
    git(live_land, "add", "-A")
    git(live_land, "commit", "-q", "-m", "the trunk changes the same file")
    git(live_land, "push", "-q", "origin", "main")
    _behind(fake_gh, "demo-t01")

    assert main(["land", "--no-sandbox"]) == 0

    db = open_db(home)
    row = db.task("demo-t01")
    assert row["status"] == "conflict"
    assert row["note"] == ("behind main and its commits conflict with it: "
                           "factory land fixes it, or factory run demo-t01")
    # nothing was pushed: the branch keeps the head the factory built, and nothing merged
    assert _tip(live_land, "factory/demo-t01") == head
    assert row["candidate_sha"] == head
    pr = _github(fake_gh)["prs"]["factory/demo-t01"]
    assert pr["state"] == "OPEN"
    assert not [c for c in pr["issue_comments"] if c["body"].startswith("Replayed onto")]
    assert not calls
    assert not [c for c in _github(fake_gh)["calls"] if "PUT" in c]


# ------------------------------------------------------------------- a green trunk (land-t07)


@pytest.fixture
def checked_land(live_land):
    """live_land with a trunk that demands green checks (`land.require_checks: true`): each test sets
    the trunk head's checks on the fake gh itself, as CI on that head would report them."""
    (live_land / ".factory/config.yaml").write_text(
        "trunk: main\nland:\n  release: release\n  method: squash\n  require_checks: true\n")
    return live_land


def _set_commit_checks(fake_gh, sha, runs=(), statuses=()):
    """A commit's checks on the fake gh, as CI on that commit reports them: the check runs
    /commits/SHA/check-runs lists and the statuses /commits/SHA/status lists."""
    state = json.loads(fake_gh.read_text())
    state.setdefault("commits", {})[sha] = {"check_runs": list(runs), "statuses": list(statuses)}
    fake_gh.write_text(json.dumps(state))


def _tip(repo, branch):
    """The bare origin's tip of `branch`, whatever the checkout's own refs say."""
    return git(repo, "ls-remote", git(repo, "remote", "get-url", "origin"),
              f"refs/heads/{branch}").split()[0]


def _trunk_line(text):
    """The dry run's trunk line: the trunk's head and its state."""
    return next(l for l in text.splitlines() if l.startswith("trunk "))


def _at(sha):
    """A sha as a log line shows it: its first 7 hex digits, plus whatever follows them."""
    return rf"{sha[:7]}\w*"


def test_trunk_state_reads_the_checks_on_the_trunk_head(checked_land, fake_gh):
    cfg = C.load(checked_land)
    head = _tip(checked_land, "main")

    # a head with no checks at all: nothing has run on the trunk yet
    state = land.trunk_state(checked_land, cfg)
    assert (state.state, state.sha) == ("none", head)

    # green: every check on the head completed successfully, check runs and commit statuses both
    _set_commit_checks(fake_gh, head, runs=[_check("tests"), _check("fmt")],
                       statuses=[_status("coverage", "success")])
    state = land.trunk_state(checked_land, cfg)
    assert (state.state, state.sha) == ("green", head)

    # red, counting GitHub's newest run of each check (it lists a name's newest run first): "tests"
    # was re-run and now passes, "end-to-end" was re-run and now fails
    _set_commit_checks(fake_gh, head, runs=[
        _check("tests", conclusion="SUCCESS"),
        _check("tests", conclusion="FAILURE"),
        _check("end-to-end: a plan to the release branch through dev", conclusion="FAILURE"),
        _check("end-to-end: a plan to the release branch through dev", conclusion="SUCCESS"),
    ], statuses=[_status("coverage", "success")])
    state = land.trunk_state(checked_land, cfg)
    assert state.state == "red"
    assert set(state.failed) == {"end-to-end: a plan to the release branch through dev"}

    # running: N of M checks pending, a live check among the statuses included
    _set_commit_checks(fake_gh, head, runs=[_check("tests"),
                                            _check("e2e", conclusion=None, status="IN_PROGRESS")],
                       statuses=[_status("live smoke", "pending")])
    state = land.trunk_state(checked_land, cfg)
    assert (state.state, state.pending, state.total) == ("running", 2, 3)

    # with land.require_checks false, a head with no checks is green
    (checked_land / ".factory/config.yaml").write_text(
        "trunk: main\nland:\n  release: release\n  require_checks: false\n")
    _set_commit_checks(fake_gh, head)
    assert land.trunk_state(checked_land, C.load(checked_land)).state == "green"

    # and it reads exactly the two endpoints the contract names, on the head of the trunk
    calls = [c for c in json.loads(fake_gh.read_text())["calls"] if c[0] == "api"]
    assert {c[2].split("?")[0] for c in calls if c[1] == "--paginate"} == {
        f"repos/{{owner}}/{{repo}}/commits/{head}/check-runs",
        f"repos/{{owner}}/{{repo}}/commits/{head}/status"}


def test_a_release_review_status_does_not_make_the_trunk_red(checked_land, fake_gh):
    """Every `release review` commit status is ignored when the trunk is judged
    (release-review-t04): however it reads — failure, pending, success — a head whose check runs
    have all passed is green, and a head with no checks still waits for CI, as the release review
    is not a check. Every other status counts as ever: a failing one still turns the trunk red, a
    pending one still leaves it running."""
    cfg = C.load(checked_land)
    head = _tip(checked_land, "main")

    # the release review holds the release: neither its failure nor its pending holds the trunk
    _set_commit_checks(fake_gh, head, runs=[_check("tests"), _check("fmt")],
                       statuses=[_status("release review", "failure")])
    state = land.trunk_state(checked_land, cfg)
    assert (state.state, state.sha) == ("green", head)
    assert (state.failed, state.pending, state.total) == ((), 0, 2)

    _set_commit_checks(fake_gh, head, runs=[_check("tests"), _check("fmt")],
                       statuses=[_status("release review", "pending")])
    assert land.trunk_state(checked_land, cfg).state == "green"     # the never-reviewed head

    _set_commit_checks(fake_gh, head, runs=[_check("tests"), _check("fmt")],
                       statuses=[_status("release review", "success")])
    assert land.trunk_state(checked_land, cfg).state == "green"

    # only the release review is ignored: a failing coverage status is still red, a pending live
    # smoke still running — and the release review never counts in the totals
    _set_commit_checks(fake_gh, head, runs=[_check("tests")],
                       statuses=[_status("release review", "failure"), _status("coverage", "failure")])
    state = land.trunk_state(checked_land, cfg)
    assert (state.state, state.failed, state.pending, state.total) == ("red", ("coverage",), 0, 2)

    _set_commit_checks(fake_gh, head, runs=[_check("tests")],
                       statuses=[_status("release review", "pending"), _status("live smoke", "pending")])
    state = land.trunk_state(checked_land, cfg)
    assert (state.state, state.pending, state.total) == ("running", 1, 2)

    # a head with no checks at all still waits for CI, release review status or not
    _set_commit_checks(fake_gh, head, statuses=[_status("release review", "failure")])
    assert land.trunk_state(checked_land, cfg).state == "none"

    # ... and with land.require_checks false, that head is green, not running
    (checked_land / ".factory/config.yaml").write_text(
        "trunk: main\nland:\n  release: release\n  method: squash\n  require_checks: false\n")
    assert land.trunk_state(checked_land, C.load(checked_land)).state == "green"


@pytest.mark.parametrize("other_app", [10, 20])
def test_same_named_checks_in_separate_suites_count_independently(checked_land, fake_gh, other_app):
    head = _tip(checked_land, "main")
    passed = {**_check("tests"), "app": {"id": 10}, "check_suite": {"id": 101}}
    old_attempt = {**passed, "conclusion": "failure"}
    other = {**_check("tests", conclusion="failure"), "app": {"id": other_app}, "check_suite": {"id": 202}}
    _set_commit_checks(fake_gh, head, runs=[passed, other, old_attempt])
    state = land.trunk_state(checked_land, C.load(checked_land))
    assert (state.state, state.total, state.failed) == ("red", 2, ("tests",))

    other.update(status="in_progress", conclusion=None)
    _set_commit_checks(fake_gh, head, runs=[passed, other, old_attempt])
    state = land.trunk_state(checked_land, C.load(checked_land))
    assert (state.state, state.total, state.pending) == ("running", 2, 1)


def test_land_reviews_and_merges_nothing_while_the_trunk_is_not_green(
        checked_land, home, fake_gh, monkeypatch, capsys):
    head, url = _live_pr(checked_land, home, fake_gh, "demo-t01")
    _passing_gates(home, "demo-t01", head)
    calls = _scripted_lander(monkeypatch, "MERGE")
    trunk = _tip(checked_land, "main")
    board = {r["id"]: dict(r) for r in open_db(home).tasks()}
    github = json.loads(fake_gh.read_text())

    # red: the pass reviews, gates and merges nothing, and the model is never called
    _set_commit_checks(fake_gh, trunk, runs=[
        _check("end-to-end: a plan to the release branch through dev", conclusion="FAILURE")])
    assert main(["land", "--no-sandbox"]) == 0
    out = capsys.readouterr()
    assert re.search(rf"main is red at {_at(trunk)} \("
                     rf"{re.escape('end-to-end: a plan to the release branch through dev')} failed\): "
                     r"factory land merges nothing until it is green", out.out + out.err)
    assert not calls
    assert json.loads(fake_gh.read_text())["prs"] == github["prs"]
    assert {r["id"]: dict(r) for r in open_db(home).tasks()} == board
    assert open_db(home).conn.execute("SELECT COUNT(*) FROM runs WHERE role='land'").fetchone()[0] == 0

    # running: same, with the counts it read
    _set_commit_checks(fake_gh, trunk, runs=[_check("tests"),
                                             _check("e2e", conclusion=None, status="IN_PROGRESS")])
    assert main(["land", "--no-sandbox"]) == 0
    out = capsys.readouterr()
    assert re.search(rf"main's checks are running at {_at(trunk)} \(1 of 2 pending\): "
                     r"factory land waits for them", out.out + out.err)
    assert not calls and json.loads(fake_gh.read_text())["prs"] == github["prs"]

    # a head with no checks: the pass waits for CI to run on the trunk's pushes
    _set_commit_checks(fake_gh, trunk)
    assert main(["land", "--no-sandbox"]) == 0
    out = capsys.readouterr()
    assert re.search(rf"main has no checks at {_at(trunk)} yet: "
                     r"factory land waits \(CI must run on pushes to main\)", out.out + out.err)
    assert not calls and json.loads(fake_gh.read_text())["prs"] == github["prs"]
    assert {r["id"]: dict(r) for r in open_db(home).tasks()} == board

    # green again: the same pass merges the PR it was holding back
    _set_commit_checks(fake_gh, trunk, runs=[_check("tests")])
    assert main(["land", "--no-sandbox"]) == 0
    assert [c["head"] for c in calls] == [head]
    assert json.loads(fake_gh.read_text())["prs"]["factory/demo-t01"]["state"] == "MERGED"
    assert open_db(home).task("demo-t01")["status"] == "merged"


def test_one_pass_lands_one_pr_per_trunk_ci_run(checked_land, home, fake_gh, monkeypatch, capsys):
    first, _ = _live_pr(checked_land, home, fake_gh, "demo-t01")
    second, _ = _live_pr(checked_land, home, fake_gh, "demo-t02")   # an independent second PR
    _passing_gates(home, "demo-t01", first)
    _passing_gates(home, "demo-t02", second)
    calls = _scripted_lander(monkeypatch, "MERGE", "MERGE")
    _set_commit_checks(fake_gh, _tip(checked_land, "main"), runs=[_check("tests")])

    assert main(["land", "--no-sandbox"]) == 0
    # one PR per trunk CI run: the pass read the trunk after the refresh and before anything else,
    # merged demo-t01, then read it again and found its new head check-less
    assert [c["head"] for c in calls] == [first]
    state = json.loads(fake_gh.read_text())
    assert state["prs"]["factory/demo-t01"]["state"] == "MERGED"
    assert state["prs"]["factory/demo-t02"]["state"] == "OPEN"
    assert len([c for c in state["calls"] if c[0] == "api" and "PUT" in c]) == 1
    seen = state["calls"]
    checks_at = next(i for i, c in enumerate(seen) if c[0] == "api" and "/check-runs" in c[2])
    merge_at = next(i for i, c in enumerate(seen) if c[0] == "api" and "PUT" in c)
    refresh_at = max(i for i, c in enumerate(seen[:checks_at]) if c[:2] == ["pr", "view"])
    assert refresh_at < checks_at < merge_at        # after the refresh, before any review or merge
    new = _tip(checked_land, "main")
    out = capsys.readouterr()
    assert re.search(rf"main has no checks at {_at(new)} yet: "
                     r"factory land waits \(CI must run on pushes to main\)", out.out + out.err)

    # with the trunk's new head green, the next pass lands the second PR
    _set_commit_checks(fake_gh, new, runs=[_check("tests")])
    assert main(["land", "--no-sandbox"]) == 0
    assert [c["head"] for c in calls] == [first, second]
    state = json.loads(fake_gh.read_text())
    assert state["prs"]["factory/demo-t02"]["state"] == "MERGED"
    assert all(p["base"] == "main" for p in state["prs"].values())     # nothing merged off the trunk


@pytest.mark.parametrize("change", ["pending", "red", "moved"])
def test_land_rechecks_the_green_trunk_head_before_merging(checked_land, home, fake_gh, monkeypatch, change):
    head, _ = _live_pr(checked_land, home, fake_gh, "demo-t01")
    _passing_gates(home, "demo-t01", head)
    trunk = _tip(checked_land, "main")
    _set_commit_checks(fake_gh, trunk, runs=[_check("tests")])
    calls = _scripted_lander(monkeypatch, "MERGE")
    review = land.lander.review

    def review_while_trunk_changes(**kwargs):
        if change == "moved":
            git(checked_land, "commit", "--allow-empty", "-m", "advance trunk")
            git(checked_land, "push", "origin", "main")
            _set_commit_checks(fake_gh, _tip(checked_land, "main"), runs=[_check("tests")])
        elif change == "red":
            _set_commit_checks(fake_gh, trunk, runs=[_check("tests", conclusion="FAILURE")])
        else:
            _set_commit_checks(fake_gh, trunk, runs=[_check("tests", status="IN_PROGRESS", conclusion=None)])
        return review(**kwargs)

    monkeypatch.setattr(land.lander, "review", review_while_trunk_changes)
    assert main(["land", "--no-sandbox"]) == 0
    state = _github(fake_gh)
    assert state["prs"]["factory/demo-t01"]["state"] == "OPEN"
    assert not any("PUT" in call for call in state["calls"])

    _set_commit_checks(fake_gh, _tip(checked_land, "main"), runs=[_check("tests")])
    assert main(["land", "--no-sandbox"]) == 0
    assert _github(fake_gh)["prs"]["factory/demo-t01"]["state"] == "MERGED"
    assert len(calls) == 1


def test_dry_run_starts_with_the_trunk_state(land_repo, fake_gh, capsys):
    trunk = _tip(land_repo, TRUNK)

    # a trunk head with no checks yet
    assert main(["land", "--dry-run"]) == 0
    out = capsys.readouterr()
    line = _trunk_line(out.out + out.err)
    assert re.fullmatch(rf"trunk {TRUNK} at {_at(trunk)}: no checks yet", line), line

    # green, red, running — each before the PR lines of the dry run
    _set_commit_checks(fake_gh, trunk, runs=[_check("tests")])
    assert main(["land", "--dry-run"]) == 0
    out = capsys.readouterr()
    line = _trunk_line(out.out + out.err)
    assert re.fullmatch(rf"trunk {TRUNK} at {_at(trunk)}: green", line), line

    _set_commit_checks(fake_gh, trunk, runs=[
        _check("tests"),
        _check("end-to-end: a plan to the release branch through dev", conclusion="FAILURE")])
    assert main(["land", "--dry-run"]) == 0
    out = capsys.readouterr()
    line = _trunk_line(out.out + out.err)
    assert re.fullmatch(rf"trunk {TRUNK} at {_at(trunk)}: red \("
                        rf"{re.escape('end-to-end: a plan to the release branch through dev')} failed\)",
                        line), line

    # ... and the running counts, with the PR lines of land-t02 following the trunk's state
    _set_commit_checks(fake_gh, trunk, runs=[_check("tests"),
                                             _check("e2e", conclusion=None, status="IN_PROGRESS")],
                       statuses=[_status("live smoke", "pending")])
    assert main(["land", "--dry-run"]) == 0
    out = capsys.readouterr()
    text = out.out + out.err
    lines = [l for l in text.splitlines() if l.strip()]
    assert lines[0] == _trunk_line(text)          # the trunk's state comes first
    assert re.fullmatch(rf"trunk {TRUNK} at {_at(trunk)}: checks running \(2 of 3 pending\)", lines[0])
    assert [l.split()[0] for l in _pr_lines(text)] == list(OPEN)   # then land-t02's PR lines
