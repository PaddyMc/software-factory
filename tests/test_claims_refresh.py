"""Another board's claims, as this board's refresh reads them (devbox.md#what-other-boards-do,
devbox.md#the-claim-block).

Every board's refresh asks GitHub for the draft state and the body of the factory PRs. A draft PR
whose body starts with another board's claim block is that board's work in progress: the task it
belongs to is recorded as claimed — not taken up as pr_open, not stacked on, not marked for rework —
until the block goes, and a PR that is no longer a draft is taken up as today. A claim that closed
failed leaves its time on the task. A push a factory makes to a task's PR — its own pr step, a
restack, another board's rebase — leaves `<!-- factory-candidate SHA -->` at the end of the PR's
body, and the refresh takes the head that marker names up as its own candidate, while a human's push
is left to whoever pushed it. A restack whose leased push finds the PR already moved changes
nothing and waits for the next refresh.
"""

import datetime as dt
import json
import sqlite3

from factory import claims, stack
from factory.cli import main
from factory.contracts import parse_text
from factory.db import open_db
from factory.pipeline import PipelineError
from factory.web.server import App
from conftest import TASK, git, plan_text
from test_pipeline import (FMT, SANDBOX, SKIP, _github_says, _push_to_main, _review, _use_model, factory_repo,
                           scripts)
from test_web import _get, _task_row


def _other_board(tmp_path):
    """A second board's FACTORY_HOME, as another maintainer's would be."""
    b = tmp_path / "board-b"
    b.mkdir(exist_ok=True)
    return b


def _state(fake_gh):
    """The fake gh's state file, empty until the first gh call makes it."""
    return json.loads(fake_gh.read_text()) if fake_gh.exists() else {"prs": {}, "calls": []}


def _pr(fake_gh, branch):
    """One PR's record on the fake gh's state file, as GitHub would report it."""
    return _state(fake_gh)["prs"][branch]


def _a_pr(fake_gh, branch, **fields):
    """A PR on GitHub that no run opened: a test puts it on the state file itself."""
    state = _state(fake_gh)
    pr = {"url": f"https://github.test/pr/{len(state['prs']) + 1}", "state": "OPEN", "base": "main",
          "title": branch, "body": "", "isDraft": False}
    pr.update(fields)
    state["prs"][branch] = pr
    fake_gh.write_text(json.dumps(state))
    return pr


def _last_line(body):
    """The line a PR's body ends with, whatever blank lines follow it."""
    return [l for l in body.splitlines() if l.strip()][-1]


def _claim_line(block):
    """A claim block as the first line of a PR's body, as claims.write leaves it."""
    return f"<!-- factory-claim {json.dumps(block)} -->\n"


def _moved_stack(home, repo, fake_gh):
    """Both of the demo plan's PRs open on this board; demo-t01's candidate has just moved, and
    demo-t02 is stacked on it, recorded against the candidate it was built from, so demo-t02's PR
    needs a restack."""
    trunk = git(repo, "rev-parse", "main")
    git(repo, "checkout", "-q", "-B", "dep", "main")
    (repo / "dep.txt").write_text("dep\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "demo-t01")
    dep = git(repo, "rev-parse", "HEAD")
    (repo / "dep.txt").write_text("dep, moved\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "demo-t01 moved")
    moved = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "-B", "factory/demo-t01", moved)
    git(repo, "push", "-q", "origin", "factory/demo-t01")
    git(repo, "checkout", "-q", "-B", "factory/demo-t02", dep)
    (repo / "task.txt").write_text("task\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "demo-t02")
    task = git(repo, "rev-parse", "HEAD")
    git(repo, "push", "-q", "origin", "factory/demo-t02")
    git(repo, "checkout", "-q", "main")
    db = open_db(home)
    for t in parse_text(plan_text(), "docs/plans/demo/demo.md"):
        db.upsert_task(t)
    db.update("demo-t01", status="pr_open", branch="factory/demo-t01", pr_url="https://github.test/pr/1",
              candidate_sha=moved, base_sha=trunk, base_ref="main", trunk="main")
    db.update("demo-t02", status="pr_open", branch="factory/demo-t02", pr_url="https://github.test/pr/2",
              candidate_sha=task, base_sha=dep, base_ref="factory/demo-t01", stacked_on="demo-t01",
              trunk="main")
    _a_pr(fake_gh, "factory/demo-t01", url="https://github.test/pr/1", title="demo-t01",
          body="## What changed\n\n- the first thing\n")
    _a_pr(fake_gh, "factory/demo-t02", url="https://github.test/pr/2", base="factory/demo-t01",
          title="demo-t02", body="## What changed\n\n- the second thing\n")
    return db, task


def test_the_claim_fixture_opens_a_draft_pr_with_another_boards_claim_block(factory_repo, home, fake_gh,
                                                                            tmp_path):
    """What the fixtures below build on: another board's claim opens a draft PR on factory/TASK whose
    body starts with its claim block, on a branch pushed to the origin."""
    assert main(["sync"]) == 0
    db = open_db(home)
    board_b = _other_board(tmp_path)
    claim = claims.create(factory_repo, board_b, db.contract("demo-t01"), "main",
                          git(factory_repo, "rev-parse", "origin/main"))
    assert claim is not None
    pr = _pr(fake_gh, "factory/demo-t01")
    assert pr["url"] == claim.url and pr["state"] == "OPEN" and pr["isDraft"] is True
    block = claims.parse(pr["body"])
    assert block is not None and block["board"] == claims.board_id(board_b)
    assert block["board"] != claims.board_id(home)            # another board's, not this board's
    assert git(factory_repo, "rev-parse", "origin/factory/demo-t01") == claim.sha


def test_the_moved_stack_fixture_rebases_a_stacked_pr_onto_the_moved_candidate(home, repo, fake_gh):
    """What the fixtures below build on: a stack whose dependency's candidate moved, with both PRs on
    this board, restacks cleanly onto the new candidate."""
    db, task = _moved_stack(home, repo, fake_gh)
    assert stack.restack(db, repo, home, "demo-t02") == "demo-t02: rebased onto demo-t01"
    row = db.task("demo-t02")
    assert row["base_sha"] == db.task("demo-t01")["candidate_sha"]   # now built on the moved candidate
    assert row["candidate_sha"] != task
    assert git(repo, "ls-remote", "origin", "refs/heads/factory/demo-t02").split()[0] == row["candidate_sha"]


def test_refresh_records_another_boards_claim_without_taking_it_up(factory_repo, home, fake_gh, tmp_path):
    """A queued task whose draft PR carries another board's claim block stays where it was: the claim
    is recorded on the board, nothing is taken up, so nothing stacks on it. Once the PR carries no
    claim block the record clears, and a PR that is no longer a draft is taken up as today."""
    old = sqlite3.connect(home / "factory.db")     # a board from before the claim columns, migrated on open
    old.executescript("""
        CREATE TABLE tasks (id TEXT PRIMARY KEY, plan TEXT NOT NULL, contract TEXT NOT NULL, status TEXT NOT NULL,
            branch TEXT, base_ref TEXT, base_sha TEXT, candidate_sha TEXT, pr_url TEXT,
            attempts INTEGER NOT NULL DEFAULT 0, note TEXT, updated_at TEXT NOT NULL);
        CREATE TABLE runs (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, role TEXT NOT NULL,
            attempt INTEGER NOT NULL, model TEXT, started_at TEXT NOT NULL, ended_at TEXT, outcome TEXT,
            sha TEXT, report TEXT);""")
    old.close()
    assert main(["sync"]) == 0
    db = open_db(home)
    board_b = _other_board(tmp_path)
    start = git(factory_repo, "rev-parse", "origin/main")
    claim = claims.create(factory_repo, board_b, db.contract("demo-t01"), "main", start)
    assert claim is not None
    block = claims.parse(_pr(fake_gh, "factory/demo-t01")["body"])

    assert main(["status", "--refresh"]) == 0
    row = db.task("demo-t01")
    assert row["status"] == "queued"                       # not taken up as pr_open
    assert row["pr_url"] is None and row["candidate_sha"] is None
    recorded = json.loads(row["claim"])                    # the claim column holds the block's JSON
    for key, value in block.items():
        assert recorded.get(key) == value
    assert row["claim_failed_at"] is None
    why = db.readiness("demo-t02")                             # so nothing stacks on the claim
    assert why.startswith("waits for demo-t01") and "stacks on" not in why

    _github_says(fake_gh, "factory/demo-t01", body="## What changed\n\n- the greeting module\n")
    assert main(["status", "--refresh"]) == 0
    assert db.task("demo-t01")["claim"] is None            # the claim clears once the PR has no block

    _github_says(fake_gh, "factory/demo-t01", isDraft=False)
    assert main(["status", "--refresh"]) == 0
    row = db.task("demo-t01")
    assert row["status"] == "pr_open" and row["pr_url"] == claim.url
    assert row["candidate_sha"] == claim.sha and row["base_sha"] == start   # taken up as today
    assert row["claim"] is None


def test_a_claimed_pr_is_not_marked_for_rework(factory_repo, home, fake_gh, tmp_path, monkeypatch):
    """This board's open PR, claimed by another board for a rework, is not marked conflict, ci_failed
    or changes_requested while the claim lasts; once the PR carries no claim block, the board judges
    its own PR again."""
    _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0
    db = open_db(home)
    candidate = db.task("demo-t01")["candidate_sha"]
    board_b = _other_board(tmp_path)
    assert claims.rework(factory_repo, board_b, db.contract("demo-t01"), candidate, "resolve") is not None
    block = claims.parse(_pr(fake_gh, "factory/demo-t01")["body"])
    assert block is not None and block["board"] != claims.board_id(home)

    _github_says(fake_gh, "factory/demo-t01", mergeable="CONFLICTING")
    assert main(["status", "--refresh"]) == 0
    row = db.task("demo-t01")
    assert row["status"] == "pr_open"                      # not marked conflict
    assert {k: json.loads(row["claim"])[k] for k in block} == block

    _github_says(fake_gh, "factory/demo-t01", mergeable="MERGEABLE", commits=[{"oid": candidate}],
                 statusCheckRollup=[FMT])
    assert main(["status", "--refresh"]) == 0
    assert db.task("demo-t01")["status"] == "pr_open"      # not marked ci_failed

    _github_says(fake_gh, "factory/demo-t01", statusCheckRollup=[],
                 reviews=[_review(101, "you", "CHANGES_REQUESTED", "nope")])
    assert main(["status", "--refresh"]) == 0
    assert db.task("demo-t01")["status"] == "pr_open"      # not marked changes_requested
    assert db.task("demo-t01")["claim"] is not None        # recorded while the claim lasts

    _github_says(fake_gh, "factory/demo-t01", reviews=[], statusCheckRollup=[FMT],
                 body="## What changed\n\n- the greeting module\n", isDraft=False)
    assert main(["status", "--refresh"]) == 0
    row = db.task("demo-t01")
    assert row["status"] == "ci_failed"                    # the claim over, the board judges it again
    assert row["claim"] is None


def test_a_failed_tasks_open_pr_records_a_rework_claim(factory_repo, home, fake_gh, tmp_path, monkeypatch):
    """A failed rework keeps its open PR and its failed status. Another board's claim on that PR is
    still recorded, without adopting the PR or moving the candidate, and clears when its block goes."""
    _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0
    db = open_db(home)
    db.update("demo-t01", status="failed", note="the rework failed")
    before = dict(db.task("demo-t01"))
    board_b = _other_board(tmp_path)
    claim = claims.rework(factory_repo, board_b, db.contract("demo-t01"), before["candidate_sha"], "resolve")
    assert claim is not None
    block = claims.parse(_pr(fake_gh, "factory/demo-t01")["body"])

    assert main(["status", "--refresh"]) == 0
    row = db.task("demo-t01")
    assert {k: json.loads(row["claim"])[k] for k in block} == block
    for column in ("status", "pr_url", "candidate_sha", "base_sha", "base_ref", "note"):
        assert row[column] == before[column]
    assert db.readiness("demo-t01").startswith(f"claimed on {block['host']} since ")

    _github_says(fake_gh, "factory/demo-t01", body=claim.body, isDraft=False)
    assert main(["status", "--refresh"]) == 0
    row = db.task("demo-t01")
    assert row["claim"] is None
    for column in ("status", "pr_url", "candidate_sha", "base_sha", "base_ref", "note"):
        assert row[column] == before[column]


def test_a_gh_outage_keeps_a_recorded_claim(factory_repo, home, fake_gh, tmp_path, monkeypatch):
    """A failed factory-PR listing says nothing about a claim: the last recorded block stays until a
    successful listing establishes that the PR no longer carries it."""
    assert main(["sync"]) == 0
    db = open_db(home)
    board_b = _other_board(tmp_path)
    assert claims.create(factory_repo, board_b, db.contract("demo-t01"), "main",
                         git(factory_repo, "rev-parse", "origin/main")) is not None
    assert main(["status", "--refresh"]) == 0
    recorded = db.task("demo-t01")["claim"]
    assert recorded is not None

    monkeypatch.setattr("factory.cli._factory_pr_list", lambda root: None)
    assert main(["status", "--refresh"]) == 0
    assert db.task("demo-t01")["claim"] == recorded


def test_a_dependent_does_not_restack_onto_a_claimed_candidate(home, repo, fake_gh, monkeypatch):
    """A claimed dependency's newly recorded head is not something a dependent stacks on while the
    claim lasts; its restack waits for the claim block to go."""
    db, task = _moved_stack(home, repo, fake_gh)
    monkeypatch.chdir(repo)
    before = dict(db.task("demo-t02"))
    pr_before = _pr(fake_gh, "factory/demo-t02")
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    block = {"board": "another-board", "host": "board-b", "kind": "resolve",
             "since": now, "heartbeat": now}
    _github_says(fake_gh, "factory/demo-t01", body=_claim_line(block), isDraft=True,
                 commits=[{"oid": db.task("demo-t01")["candidate_sha"]}])

    assert main(["status", "--refresh"]) == 0
    assert db.task("demo-t01")["claim"] is not None
    row = db.task("demo-t02")
    assert row["candidate_sha"] == task and row["candidate_sha"] == before["candidate_sha"]
    assert row["base_sha"] == before["base_sha"]
    assert _pr(fake_gh, "factory/demo-t02") == pr_before


def test_another_boards_factory_push_becomes_the_candidate(factory_repo, home, fake_gh, monkeypatch):
    """Every push the factory makes to a task's PR — its own pr step, a restack — leaves the PR's body
    ending with a marker naming the pushed head, and a head the refresh finds that differs from the
    candidate but is named by that marker becomes the task's candidate, with its merge base, and the
    board carries on with it as its own."""
    assert main(["sync"]) == 0
    _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0
    db = open_db(home)
    candidate = db.task("demo-t01")["candidate_sha"]
    pr = _pr(fake_gh, "factory/demo-t01")
    assert _last_line(pr["body"]) == f"<!-- factory-candidate {candidate} -->"   # the pr step's push

    # a restack pushes its rebased head the same way
    t02 = git(factory_repo, "commit-tree", f"{candidate}^{{tree}}", "-p", candidate, "-m", "demo-t02")
    git(factory_repo, "push", "-q", "origin", f"{t02}:refs/heads/factory/demo-t02")
    _a_pr(fake_gh, "factory/demo-t02", url="https://github.test/pr/2", base="factory/demo-t01",
          title="demo-t02", body="## What changed\n\n- the second thing\n")
    db.update("demo-t02", status="pr_open", branch="factory/demo-t02", pr_url="https://github.test/pr/2",
              candidate_sha=t02, base_sha=candidate, base_ref="factory/demo-t01", stacked_on="demo-t01",
              trunk="main")
    moved = git(factory_repo, "commit-tree", f"{candidate}^{{tree}}", "-p", candidate, "-m", "demo-t01 moved")
    git(factory_repo, "push", "-q", "origin", f"{moved}:refs/heads/factory/demo-t01")
    db.update("demo-t01", candidate_sha=moved)
    assert stack.restack(db, factory_repo, home, "demo-t02") == "demo-t02: rebased onto demo-t01"
    pushed = git(factory_repo, "ls-remote", "origin", "refs/heads/factory/demo-t02").split()[0]
    body = _pr(fake_gh, "factory/demo-t02")["body"]
    assert "the second thing" in body                      # the body the PR had is left in place
    assert _last_line(body) == f"<!-- factory-candidate {pushed} -->"     # naming the pushed head

    # another board's factory rebases the task onto the new trunk: its head, named in the body, is ours
    new_main = _push_to_main(factory_repo, "on-main.txt", "more\n", "more on main")
    head = git(factory_repo, "commit-tree", f"{new_main}^{{tree}}", "-p", new_main, "-m", "rebased elsewhere")
    git(factory_repo, "push", "-q", "--force", "origin", f"{head}:refs/heads/factory/demo-t01")
    body = "\n".join(l for l in pr["body"].splitlines() if "<!-- factory-candidate" not in l)
    _github_says(fake_gh, "factory/demo-t01", body=body + f"\n\n<!-- factory-candidate {head} -->",
                 commits=[{"oid": head}])
    assert main(["status", "--refresh"]) == 0
    row = db.task("demo-t01")
    assert row["candidate_sha"] == head                    # the pushed head becomes the candidate
    assert row["base_sha"] == new_main                     # its merge base with the PR's base
    assert row["status"] == "pr_open" and row["claim"] is None
    assert "left to whoever pushed it" not in (row["note"] or "")

    # and the board carries on with that head as its own: CI on it is this board's to fix
    _github_says(fake_gh, "factory/demo-t01", statusCheckRollup=[FMT])
    assert main(["status", "--refresh"]) == 0
    row = db.task("demo-t01")
    assert row["status"] == "ci_failed" and "rust fmt" in (row["note"] or "")


def test_a_human_push_is_still_left_to_whoever_pushed(factory_repo, home, fake_gh, monkeypatch):
    """A head that is neither the task's candidate nor the sha the PR's body names is left to whoever
    pushed it: the board keeps its candidate and its PR is not the board's to fix or review."""
    _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0
    db = open_db(home)
    candidate = db.task("demo-t01")["candidate_sha"]
    _github_says(fake_gh, "factory/demo-t01", commits=[{"oid": candidate}], statusCheckRollup=[FMT])
    assert main(["status", "--refresh"]) == 0
    assert db.task("demo-t01")["status"] == "ci_failed"     # CI fails on the board's own candidate

    human = git(factory_repo, "commit-tree", f"{candidate}^{{tree}}", "-p", candidate, "-m", "a human fixup")
    git(factory_repo, "push", "-q", "origin", f"{human}:refs/heads/factory/demo-t01")
    _github_says(fake_gh, "factory/demo-t01", commits=[{"oid": human}])    # the body still names the candidate
    assert main(["status", "--refresh"]) == 0
    row = db.task("demo-t01")
    assert row["status"] == "pr_open"                      # not the board's to fix
    assert row["candidate_sha"] == candidate               # the head is not taken up
    assert "left to whoever pushed it" in (row["note"] or "")

    # the same when the body carries no candidate marker at all
    _github_says(fake_gh, "factory/demo-t01", body="## What changed\n\n- the greeting module\n")
    assert main(["status", "--refresh"]) == 0
    row = db.task("demo-t01")
    assert row["status"] == "pr_open" and row["candidate_sha"] == candidate


def test_a_failed_claim_is_recorded_with_its_time(factory_repo, home, fake_gh, tmp_path):
    """A claim that closed failed on another board is history this board keeps: the closed PR's
    failed block sets the task's claim_failed_at, and only when it is later than the time recorded."""
    assert main(["sync"]) == 0
    db = open_db(home)
    board_b = _other_board(tmp_path)
    claim = claims.create(factory_repo, board_b, db.contract("demo-t01"), "main",
                          git(factory_repo, "rev-parse", "origin/main"))
    assert claim is not None
    block = claims.parse(_pr(fake_gh, "factory/demo-t01")["body"])
    failed_at = "2026-12-11T09:05:17.482000+00:00"
    failed = {"board": block["board"], "host": block["host"], "at": failed_at}
    # the claim ends failed: the PR is closed with the failed block as its body's first line, the branch deleted
    _github_says(fake_gh, "factory/demo-t01", state="CLOSED",
                 body=f"<!-- factory-claim-failed {json.dumps(failed)} -->\n\n## What changed\n\n- nothing\n")
    git(factory_repo, "push", "-q", "origin", ":refs/heads/factory/demo-t01")
    db.update("demo-t01", claim_failed_at="2026-12-11T08:59:00.000000+00:00")   # an earlier claim's time

    assert main(["status", "--refresh"]) == 0
    row = db.task("demo-t01")
    assert row["status"] == "queued" and row["pr_url"] is None    # a closed PR is not taken up
    assert row["claim_failed_at"] == failed_at                    # the later block's time
    assert row["claim"] is None

    earlier = {**failed, "at": "2026-12-11T08:00:00.000000+00:00"}
    _github_says(fake_gh, "factory/demo-t01",
                 body=f"<!-- factory-claim-failed {json.dumps(earlier)} -->\n\n## What changed\n\n- nothing\n")
    assert main(["status", "--refresh"]) == 0
    assert db.task("demo-t01")["claim_failed_at"] == failed_at     # an earlier block never moves it back


def test_readiness_names_the_board_holding_a_claim(factory_repo, home, fake_gh, tmp_path, capsys):
    """A recorded claim is what the board says about a waiting task: who holds it and since when, or
    that its claim went silent and a run takes it over. `factory status`, `factory top` and the web
    board show it, and a claim this board holds is not recorded."""
    assert main(["sync"]) == 0
    db = open_db(home)
    board_b = _other_board(tmp_path)
    claim = claims.create(factory_repo, board_b, db.contract("demo-t01"), "main",
                          git(factory_repo, "rev-parse", "origin/main"))
    assert claim is not None
    block = claims.parse(_pr(fake_gh, "factory/demo-t01")["body"])

    assert main(["status", "--refresh"]) == 0
    live = f"claimed on {block['host']} since {str(block['since'])[11:16]} UTC: {claim.url}"
    assert db.readiness("demo-t01") == live
    main(["status"])
    out = capsys.readouterr().out                  # the live claim puts the task under Running
    assert "Running  1" in out and "  ▶ demo-t01" in out
    main(["top", "demo", "--once"])
    assert live in capsys.readouterr().out
    assert live in _task_row(_get(App(home, factory_repo), "/plans/demo")[2], "demo-t01")

    # the heartbeat goes silent: older than claims.TTL, so only a run takes the claim over
    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=claims.TTL * 5)).isoformat()
    beat = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=claims.TTL * 4)).isoformat()
    _github_says(fake_gh, "factory/demo-t01", body=_claim_line({**block, "since": since, "heartbeat": beat}))
    assert main(["status", "--refresh"]) == 0
    silent = f"claim on {block['host']} silent since {beat[11:16]} UTC; a run takes it over"
    assert db.readiness("demo-t01") == silent
    main(["status"])
    out = capsys.readouterr().out                  # a silent claim no longer runs the task
    assert "  ▶ demo-t01" not in out and "    demo-t01" in out

    # a claim this board holds is not recorded
    _github_says(fake_gh, "factory/demo-t01", body=_claim_line({**block, "board": claims.board_id(home)}))
    assert main(["status", "--refresh"]) == 0
    assert db.task("demo-t01")["claim"] is None


def test_a_rejected_restack_push_waits_for_the_next_refresh(home, repo, fake_gh, monkeypatch, capsys):
    """A restack whose leased push is rejected — the PR moved under it — changes nothing on the
    board, says the next refresh takes up its head, and the refresh carries on."""
    db, task = _moved_stack(home, repo, fake_gh)
    monkeypatch.chdir(repo)
    before = db.task("demo-t02")
    state_before = _pr(fake_gh, "factory/demo-t02")
    someone = git(repo, "commit-tree", f"{task}^{{tree}}", "-p", task, "-m", "another board's claim commit")
    git(repo, "push", "-q", "origin", f"{someone}:refs/heads/factory/demo-t02")   # the PR moved

    assert main(["status", "--refresh"]) == 0
    assert "demo-t02: its PR moved; the next refresh takes up its head" in capsys.readouterr().err
    row = db.task("demo-t02")
    for column in ("status", "candidate_sha", "base_sha", "base_ref", "stacked_on", "note", "pr_url"):
        assert row[column] == before[column]               # nothing changed on the board
    assert row["claim"] is None
    assert _pr(fake_gh, "factory/demo-t02") == state_before        # no comment, no retarget, no edit

    assert main(["status", "--refresh"]) == 0              # the refresh carries on
    row = db.task("demo-t02")
    for column in ("status", "candidate_sha", "base_sha", "base_ref", "stacked_on", "note", "pr_url"):
        assert row[column] == before[column]


def test_a_failed_restack_push_leaves_the_pr_to_the_next_refresh(home, repo, fake_gh, monkeypatch, capsys):
    """A restack whose push fails — the network, or GitHub — is reported and changes nothing on the
    board; the refresh goes on to the other PRs, and the next one restacks it."""
    db, task = _moved_stack(home, repo, fake_gh)
    other = TASK.replace("demo-t01", "demo-t03").replace("demo-t02", "demo-t04")
    for t in parse_text(plan_text(TASK + other), "docs/plans/demo/demo.md"):
        db.upsert_task(t)
    git(repo, "push", "-q", "origin", f"{task}:refs/heads/factory/demo-t03")       # a second PR on demo-t01
    db.update("demo-t03", status="pr_open", branch="factory/demo-t03", pr_url="https://github.test/pr/3",
              candidate_sha=task, base_sha=db.task("demo-t02")["base_sha"], base_ref="factory/demo-t01",
              stacked_on="demo-t01", trunk="main")
    _a_pr(fake_gh, "factory/demo-t03", url="https://github.test/pr/3", base="factory/demo-t01")
    monkeypatch.chdir(repo)
    before, moved = db.task("demo-t02"), db.task("demo-t01")["candidate_sha"]
    run_git = stack.git

    def push_fails(cwd, *args, **kwargs):
        if args[0] == "push" and args[-1].endswith("/demo-t02"):
            raise PipelineError("git push: remote: fatal: early EOF\nerror: failed to push some refs")
        return run_git(cwd, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(stack, "git", push_fails)
        assert main(["status", "--refresh"]) == 0
    assert ("demo-t02: couldn't restack its PR, the next refresh tries again: git push: remote: fatal: early EOF "
            "error: failed to push some refs\n") in capsys.readouterr().err
    row = db.task("demo-t02")
    for column in ("status", "candidate_sha", "base_sha", "base_ref", "stacked_on", "note"):
        assert row[column] == before[column]
    assert db.task("demo-t03")["base_sha"] == moved                 # the PR after it was restacked

    assert main(["status", "--refresh"]) == 0
    row = db.task("demo-t02")
    assert row["base_sha"] == moved and row["candidate_sha"] != task
    assert git(repo, "ls-remote", "origin", "refs/heads/factory/demo-t02").split()[0] == row["candidate_sha"]
