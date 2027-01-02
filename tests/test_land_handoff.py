"""factory land's handoffs: the records every pass shares, and what it says when a PR needs a person.

Every live pass fetches the shared land records, judges the open factory PRs of the plans it was
given, and writes one record per PR it saw — readiness's verdict mapped onto the catalogue's
codes (docs/plans/land-handoffs.md#design) and carried over the record it fetched — then keeps
each PR's land comment and `factory: needs human in loop` label in step, caches the snapshot on its board
and writes its own instance record, so every board and every other land reads the same truth.
What a person must do reaches them the same way everywhere: a needs-you block the first time a
PR needs them and again when the reason changes, one line when it stops, a reminder at most
every 30 minutes, and a summary at the end of a one-shot pass. The tests build on the fake gh and
`live_land` fixtures of tests/test_land.py, with the bare origin those fixtures push to standing
in for GitHub: land's records are commits with no parent holding `record.json`, pushed to
`refs/factory/land/*`, which the fixtures write with the same plumbing landstate itself uses.
"""

import datetime as dt
import json
import os
import re
import signal
import socket
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import GIT_ENV, git, plan_text
from factory import claims, cli, handoff, land, landstate
from factory.cli import main
from factory.contracts import parse_text
from factory.db import open_db
from test_land import (_check, _github, _live_pr, _passing_gates, _scripted_lander,
                       _set_commit_checks, _sync_head, _tip, live_land)

TRUNK = "main"                     # the trunk live_land configures
PUSHED = "f" * 40                  # a commit someone else pushed to a PR's branch
LABEL = landstate.LABEL            # the label a PR that needs a person carries
STAMP = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}"   # the timestamp every event line carries
REVIEWED = "The head is ready.\n\nVERDICT: MERGE"


def _at(seconds_ago: int) -> str:
    """A record's timestamp, as land writes them everywhere: UTC, to the second."""
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=seconds_ago)).isoformat(
        timespec="seconds")


def _when(stamp: str) -> dt.datetime:
    """A record's timestamp back to a comparable datetime (they are UTC, to the second)."""
    when = dt.datetime.fromisoformat(stamp)
    return when if when.tzinfo else when.replace(tzinfo=dt.timezone.utc)


def _contract(tid: str, goal: str, depends=(), risk: str = "low") -> str:
    """One task contract, as the plan bodies of tests/test_land.py write them."""
    return (f"- id: {tid}\n"
            f"  goal: \"{goal}\"\n"
            "  spec_refs: []\n"
            f"  depends_on: [{', '.join(depends)}]\n"
            "  non_goals: []\n"
            f"  acceptance: [\"{goal} done\"]\n"
            "  verification: [\"true\"]\n"
            f"  risk: {risk}\n")


# One plan whose tasks name the cases a record must tell apart. They are listed in alphabetical
# order, which is also the plan's own order (dependencies run bottom-up here), so the order the
# pass judges them in and any sorted order agree.
DEMO_BODY = (_contract("base-t01", "A PR that needs a person") +
             _contract("cap-t01", "A PR land has fixed too many times") +
             _contract("demo-t01", "The bottom of a stack") +
             _contract("demo-t02", "The middle of a stack", ("demo-t01",)) +
             _contract("demo-t03", "The top of a stack", ("demo-t02",)) +
             _contract("fix-t01", "A PR land is fixing") +
             _contract("gone-t01", "A PR that has already merged") +
             _contract("hold-t01", "A PR the lander held too many times") +
             _contract("human-t01", "A human merges this", risk="high") +
             _contract("prot-t01", "A human merges this protected path") +
             _contract("ready-t01", "A PR that is ready to land"))
SOLO_BODY = _contract("solo-t01", "A task in a plan a pass can leave out")


@pytest.fixture
def handoff_land(live_land, home, fake_gh, monkeypatch):
    """live_land with this module's own demo plan, plus a second plan a pass can leave out."""
    (live_land / "docs/plans/demo/demo.md").write_text(plan_text(DEMO_BODY))
    solo = live_land / "docs/plans/solo"
    solo.mkdir(parents=True)
    (solo / "solo.md").write_text(plan_text(SOLO_BODY))
    db = open_db(home)
    for path in ("docs/plans/demo/demo.md", "docs/plans/solo/solo.md"):
        for task in parse_text((live_land / path).read_text(), path):
            db.upsert_task(task)
    return live_land


def _running_ci():
    """CI still running on a head: one check of two pending, as the fake gh reports it."""
    return [_check("tests", conclusion=None, status="IN_PROGRESS"), _check("fmt")]


def _git_in(root: Path, *args: str, stdin: str | None = None) -> str:
    """One git plumbing call, as landstate builds its record commits: no branch, no worktree."""
    done = subprocess.run(["git", *args], cwd=root, input=stdin, capture_output=True, text=True,
                          check=True, env={**os.environ, **GIT_ENV})
    return done.stdout.strip()


def _push_record(root: Path, record: handoff.Handoff, ref: str) -> str:
    """Another land's write: one parentless commit holding record.json, force-pushed to `ref`."""
    blob = _git_in(root, "hash-object", "-w", "--stdin", stdin=handoff.to_json(record))
    tree = _git_in(root, "mktree", stdin=f"100644 blob {blob}\trecord.json")
    commit = _git_in(root, "commit-tree", tree, "-m", "another land's record")
    _git_in(root, "push", "-q", "origin", f"+{commit}:{ref}")
    return commit


def _land_refs(root: Path) -> list[str]:
    """The land refs origin holds: every record any land has written."""
    return [line.split()[1] for line in git(root, "ls-remote", "origin").splitlines()
            if "refs/factory/land/" in line]


def _handoff(task_id: str, head: str, code: str, link: str, *, since: str | None = None,
             checked_at: str | None = None, board: str = "another-land", blocks=(),
             words_head: str | None = None, **facts) -> handoff.Handoff:
    """A Handoff as a land pass records it: the catalogue's fixed words for one case."""
    reason, next_step = handoff.describe(code, task_id=task_id, head=words_head or head,
                                         pr_url=link, trunk=TRUNK, **facts)
    return handoff.Handoff(task_id=task_id, head=head, state=handoff.CASES[code], code=code,
                           reason=reason, next_step=next_step, link=link, blocks=tuple(blocks),
                           blocked_by=None, since=since or _at(30 * 60), board=board,
                           checked_at=checked_at or _at(60),
                           counts=handoff.Counts(holds=(), fixes=0, no_verdict={}, refused=None))


def _land_merge(home, tid: str, head: str) -> None:
    """A lander's MERGE at a head, as the lander itself records one on the board."""
    db = open_db(home)
    run_id = db.start_run(tid, "land", db.task(tid)["attempts"], step="review")
    db.finish_run(run_id, "merge", REVIEWED, sha=head)


# ------------------------------------------------------------------ the records every pass shares


def test_a_pass_shares_every_open_pr_and_its_instance(handoff_land, home, fake_gh, monkeypatch,
                                                      capsys):
    """One pass writes a record for every open PR of the plans it was given, and its own record.

    The mapping is the design's: readiness's waits carry readiness's own reason as a sentence, a
    running fix is `fixing`, a PR a person must merge (risk high, the lander having passed its
    head) is `you` with the catalogue's words, and each record names what is stacked on it. The
    pass fetches first — the record another land wrote for the risky PR keeps its clock — deletes
    the record of a PR that merged before the pass, and leaves the plan `--plan` left out alone.
    Its own instance record names this board, host, pid and poll, and the trunk it judged against.
    """
    repo = handoff_land
    ci = _running_ci()
    head_waits, url_waits = _live_pr(repo, home, fake_gh, "demo-t01")
    _sync_head(fake_gh, "demo-t01", head_waits, rollup=ci)         # CI is running on its head
    head_top, url_top = _live_pr(repo, home, fake_gh, "demo-t02", base="factory/demo-t01",
                                 stacked_on="demo-t01")
    head_risk, url_risk = _live_pr(repo, home, fake_gh, "human-t01")
    _passing_gates(home, "human-t01", head_risk)
    head_fix, url_fix = _live_pr(repo, home, fake_gh, "fix-t01")
    _sync_head(fake_gh, "fix-t01", head_fix, rollup=[_check("fmt", "FAILURE"), _check("tests")])
    open_db(home).update("fix-t01", status="ci_failed", land_fixes=1, pid=os.getpid(),
                         note="CI fails on its head: factory / fmt: `factory run fix-t01` fixes it")
    head_solo, _ = _live_pr(repo, home, fake_gh, "solo-t01")      # a plan this pass leaves out
    _sync_head(fake_gh, "solo-t01", head_solo, rollup=ci)
    # gone-t01's PR merged before the pass, and another land had recorded both it and the risky PR
    head_gone, url_gone = _live_pr(repo, home, fake_gh, "gone-t01")
    state = _github(fake_gh)
    state["prs"]["factory/gone-t01"]["state"] = "MERGED"
    fake_gh.write_text(json.dumps(state))
    _push_record(repo, _handoff("gone-t01", head_gone, "ready", url_gone),
                 "refs/factory/land/tasks/gone-t01")
    was_since = _at(45 * 60)
    _push_record(repo, _handoff("human-t01", head_risk, "risk_high", url_risk,
                                since=was_since, checked_at=was_since),
                 "refs/factory/land/tasks/human-t01")
    assert set(landstate.fetch(repo).tasks) == {"gone-t01", "human-t01"}

    calls = _scripted_lander(monkeypatch, "MERGE")
    assert main(["land", "--no-sandbox", "--plan", "demo"]) == 0

    # every open PR of the selected plans has a record at its candidate head; the record of the
    # PR that merged is deleted by the pass that sees it, and the plan left out gets none
    snap = landstate.fetch(repo)
    assert set(snap.tasks) == {"demo-t01", "demo-t02", "human-t01", "fix-t01"}
    assert set(snap.instances) == {claims.board_id(home)}

    waits = snap.tasks["demo-t01"]
    assert (waits.state, waits.code, waits.reason, waits.next_step) == \
        ("waits", "waits", "CI running (1 of 2 checks pending).", None)
    assert (waits.head, waits.link, waits.blocks, waits.blocked_by) == \
        (head_waits, url_waits, ("demo-t02",), None)
    assert waits.board == claims.board_id(home)

    stacked = snap.tasks["demo-t02"]
    assert (stacked.state, stacked.code, stacked.reason, stacked.blocks) == \
        ("waits", "waits", "stacked on demo-t01.", ())
    assert (stacked.head, stacked.link) == (head_top, url_top)

    risk = snap.tasks["human-t01"]
    why, do = handoff.describe("risk_high", task_id="human-t01", head=head_risk,
                               pr_url=url_risk, trunk=TRUNK)
    assert (risk.state, risk.code, risk.reason, risk.next_step) == ("you", "risk_high", why, do)
    assert (risk.head, risk.link) == (head_risk, url_risk)
    assert risk.since == was_since       # fetched first, then carried: the clock another land set

    fixing = snap.tasks["fix-t01"]
    assert (fixing.state, fixing.code) == ("fixing", "fixing")
    assert "factory / fmt" in fixing.reason and fixing.next_step is None
    assert (fixing.head, fixing.link) == (head_fix, url_fix)

    # the pass's own record: this board, host, pid, its poll and watch, its start and end, and
    # the trunk it judged against — green, with nothing failed
    inst = snap.instances[claims.board_id(home)]
    assert (inst.board, inst.host, inst.pid) == \
        (claims.board_id(home), socket.gethostname(), os.getpid())
    assert (inst.watching, inst.poll) == (False, 120)
    assert _when(inst.started_at) <= _when(inst.checked_at)
    assert (inst.trunk, inst.trunk_sha, inst.trunk_state, inst.trunk_failed) == \
        (TRUNK, _tip(repo, TRUNK), "green", ())

    # the fetched-and-written snapshot is cached on the board, with when it was fetched
    cached, fetched_at = landstate.cached(open_db(home))
    for tid, record in snap.tasks.items():
        assert cached.tasks[tid] == record, tid
    assert fetched_at

    # the plan left out was neither judged nor merged, and only the risky head was reviewed
    assert _github(fake_gh)["prs"]["factory/solo-t01"]["state"] == "OPEN"
    assert open_db(home).task("solo-t01")["status"] == "pr_open"
    assert [c["head"] for c in calls] == [head_risk]


def test_a_pass_on_a_red_trunk_still_shares_each_pr(handoff_land, home, fake_gh, monkeypatch,
                                                    capsys):
    """A pass that merges nothing because the trunk is red still shares every PR and itself.

    The records it writes are the judgements it would act on: the PR waiting on CI keeps waiting,
    and the PR a person must merge still needs them. Its own record names the trunk red, with the
    checks that failed as (name, link) pairs — the links land-handoffs-t06 adds.
    """
    repo = handoff_land
    (repo / ".factory/config.yaml").write_text(
        "trunk: main\nland:\n  release: release\n  method: squash\n  require_checks: true\n")
    head_waits, url_waits = _live_pr(repo, home, fake_gh, "demo-t01")
    _sync_head(fake_gh, "demo-t01", head_waits, rollup=_running_ci())
    head_risk, url_risk = _live_pr(repo, home, fake_gh, "human-t01")
    _land_merge(home, "human-t01", head_risk)     # a lander already passed this head

    trunk = _tip(repo, TRUNK)
    _set_commit_checks(fake_gh, trunk, runs=[
        _check("end-to-end: a plan to the release branch through dev", conclusion="FAILURE")])
    calls = _scripted_lander(monkeypatch, "MERGE")

    assert main(["land", "--no-sandbox"]) == 0
    out = capsys.readouterr()
    assert re.search(rf"{TRUNK} is red at {trunk[:7]}\w* \(", out.out + out.err)
    assert not calls                              # a red trunk is not the pass's to review or merge

    # ... but it still writes every open PR's record and its own
    snap = landstate.fetch(repo)
    assert set(snap.tasks) == {"demo-t01", "human-t01"}
    waits = snap.tasks["demo-t01"]
    assert (waits.state, waits.code, waits.reason) == \
        ("waits", "waits", "CI running (1 of 2 checks pending).")
    assert (waits.head, waits.link) == (head_waits, url_waits)
    risk = snap.tasks["human-t01"]
    why, do = handoff.describe("risk_high", task_id="human-t01", head=head_risk,
                               pr_url=url_risk, trunk=TRUNK)
    assert (risk.state, risk.code, risk.reason, risk.next_step) == ("you", "risk_high", why, do)

    inst = snap.instances[claims.board_id(home)]
    assert (inst.trunk, inst.trunk_sha, inst.trunk_state) == (TRUNK, trunk, "red")
    assert inst.trunk_failed == \
        (("factory / end-to-end: a plan to the release branch through dev", ""),)
    assert all(link == "" for _, link in inst.trunk_failed)   # land-handoffs-t06 adds the links

    # and both PRs are exactly as they were
    state = _github(fake_gh)
    assert state["prs"]["factory/demo-t01"]["state"] == "OPEN"
    assert state["prs"]["factory/human-t01"]["state"] == "OPEN"
    assert open_db(home).task("demo-t01")["status"] == "pr_open"


# ------------------------------------------------------------------ the PR comment and its label


def test_a_pr_that_needs_you_gets_one_comment_and_the_label(handoff_land, home, fake_gh, capsys):
    """The land comment and the `factory: needs human in loop` label follow the record.

    A PR that needs a person gets one comment — the record hidden on its first line, the
    catalogue's why and do beneath the heading — and the label. A pass that changes its mind
    about nothing adds neither a second comment nor a second label. When the PR stops needing a
    person, the same comment is edited to the other heading, the new reason in it, and the label
    comes off.
    """
    repo = handoff_land
    head, url = _live_pr(repo, home, fake_gh, "base-t01")
    _sync_head(fake_gh, "base-t01", PUSHED)        # someone pushed to the PR's branch

    assert main(["land", "--no-sandbox"]) == 0
    record = landstate.fetch(repo).tasks["base-t01"]
    why, do = handoff.describe("pushed", task_id="base-t01", head=PUSHED, pr_url=url, trunk=TRUNK)
    assert (record.state, record.code, record.reason, record.next_step) == ("you", "pushed", why, do)
    assert record.head == head                    # the record is at the task's candidate head
    pr = _github(fake_gh)["prs"]["factory/base-t01"]
    assert len(pr["issue_comments"]) == 1
    body = pr["issue_comments"][0]["body"]
    assert body.startswith("<!-- factory-land ")
    assert "## factory land: needs you" in body and why in body and do in body
    assert [label["name"] for label in pr["labels"]] == [LABEL]
    assert [label["name"] for label in _github(fake_gh).get("labels", [])] == [LABEL]

    # the next pass judges the PR the same way: still one comment, still labelled, its clock kept
    assert main(["land", "--no-sandbox"]) == 0
    pr = _github(fake_gh)["prs"]["factory/base-t01"]
    assert len(pr["issue_comments"]) == 1 and [label["name"] for label in pr["labels"]] == [LABEL]
    again = landstate.fetch(repo).tasks["base-t01"]
    assert (again.code, again.reason, again.since) == ("pushed", why, record.since)

    # the push is gone and CI is running on the factory's own head: the PR waits instead, and
    # its comment and label follow
    _sync_head(fake_gh, "base-t01", head, rollup=_running_ci())
    assert main(["land", "--no-sandbox"]) == 0
    waiting = "CI running (1 of 2 checks pending)."
    record = landstate.fetch(repo).tasks["base-t01"]
    assert (record.state, record.code, record.reason) == ("waits", "waits", waiting)
    pr = _github(fake_gh)["prs"]["factory/base-t01"]
    assert len(pr["issue_comments"]) == 1         # the same comment, edited in place
    body = pr["issue_comments"][0]["body"]
    assert "## factory land: no longer needs you" in body and waiting in body
    assert pr["labels"] == []


def test_a_label_that_failed_is_tried_again(handoff_land, home, fake_gh, monkeypatch, capsys):
    """A label GitHub refused is put on, or taken off, by a later pass, though the record is unchanged.

    The first land leaves the PR unlabelled. A watch started later labels it on its first pass. When
    the PR stops needing a person and taking the label off fails, the watch's next pass takes it off.
    """
    repo = handoff_land
    head, _ = _live_pr(repo, home, fake_gh, "demo-t01")
    _sync_head(fake_gh, "demo-t01", PUSHED)

    def refuse(on: bool) -> None:
        state = _github(fake_gh)
        state["refuse_labels"] = on
        fake_gh.write_text(json.dumps(state))

    def labels() -> list[str]:
        return [label["name"] for label in _github(fake_gh)["prs"]["factory/demo-t01"].get("labels", [])]

    refuse(True)
    assert main(["land", "--no-sandbox"]) == 0
    out = capsys.readouterr()
    assert "land handoff: LandStateError: can't rename the 'factory: needs you' label" in out.out + out.err
    assert landstate.fetch(repo).tasks["demo-t01"].state == "you" and labels() == []

    refuse(False)
    seen = []

    def between_passes(seconds):
        seen.append(labels())
        if len(seen) == 1:                        # it no longer needs you, and GitHub refuses again
            _sync_head(fake_gh, "demo-t01", head, rollup=_running_ci())
            refuse(True)
        elif len(seen) == 2:
            refuse(False)
        else:
            raise KeyboardInterrupt

    monkeypatch.setattr(cli, "time", SimpleNamespace(sleep=between_passes))
    assert main(["land", "--no-sandbox", "--watch", "--poll", "1"]) == 0
    assert seen == [[LABEL], [LABEL], []]
    assert landstate.fetch(repo).tasks["demo-t01"].state == "waits"


# ------------------------------------------------------------------ what a watch prints, and when


def test_watch_prints_a_block_for_a_record_another_land_wrote(handoff_land, home, fake_gh,
                                                               monkeypatch, capsys):
    """A watch prints a block the first time a record is `you`, whoever wrote it.

    The record another land wrote for a pushed PR is printed with its own block; when the reason
    a person is needed changes, the block is printed again; when the PR stops needing one, one
    line says so, naming the new state. While the record is `you`, one reminder names how long
    it has needed them — at most every 30 minutes. The watch's own record says it watched, at its
    poll, and that a Ctrl-C stopped it.
    """
    repo = handoff_land
    head, url = _live_pr(repo, home, fake_gh, "demo-t01")
    _sync_head(fake_gh, "demo-t01", PUSHED)
    was_since = _at(45 * 60)                     # the record has needed a person for 45 minutes
    _push_record(repo, _handoff("demo-t01", head, "pushed", url, words_head=PUSHED,
                                since=was_since, checked_at=was_since),
                 "refs/factory/land/tasks/demo-t01")

    # the watch's three passes: the record as the other land wrote it; the same PR needing a
    # person for a different reason; then not needing one at all
    sleeps = []

    def between_passes(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 1:
            _sync_head(fake_gh, "demo-t01", head, base="release")
        elif len(sleeps) == 2:
            _sync_head(fake_gh, "demo-t01", head, rollup=_running_ci())
        else:
            raise KeyboardInterrupt

    monkeypatch.setattr(cli, "time", SimpleNamespace(sleep=between_passes))
    assert main(["land", "--no-sandbox", "--watch", "--poll", "1"]) == 0
    out = capsys.readouterr()
    text = out.out + out.err
    lines = text.splitlines()

    # a block for the record the other land wrote, and a second one when the reason changed:
    # the first line of each carries the watch's timestamp, the rest sit indented beneath it
    blocks = [i for i, line in enumerate(lines)
              if re.fullmatch(rf"{STAMP} NEEDS YOU demo-t01 {re.escape(url)}", line)]
    assert len(blocks) == 2
    pushed_why, pushed_do = handoff.describe("pushed", task_id="demo-t01", head=PUSHED,
                                             pr_url=url, trunk=TRUNK)
    based_why, based_do = handoff.describe("other_base", task_id="demo-t01", head=head,
                                           pr_url=url, trunk=TRUNK, base="release")
    assert lines[blocks[0] + 1:blocks[0] + 3] == \
        [f"    why:    {pushed_why}", f"    do:     {pushed_do}"]
    assert lines[blocks[1] + 1:blocks[1] + 3] == \
        [f"    why:    {based_why}", f"    do:     {based_do}"]

    # one line when the record stops being `you`, naming its new state
    assert len(re.findall(rf"^{STAMP} demo-t01: no longer needs you \(waits\)$", text, re.M)) == 1

    # and one reminder while it was `you`, naming how long it has needed a person
    assert len(re.findall(rf"^{STAMP} still needs you: demo-t01 \(45m\): "
                          rf"factory status lists them$", text, re.M)) == 1

    # the watch's own record: it watched, at its poll, and a Ctrl-C stopped it
    inst = landstate.fetch(repo).instances[claims.board_id(home)]
    assert (inst.watching, inst.poll, inst.stop_reason) == (True, 1, "stopped")

    # the PR's comment and label followed the record to the end
    pr = _github(fake_gh)["prs"]["factory/demo-t01"]
    assert pr["labels"] == []
    assert len([c for c in pr["issue_comments"]
                if c["body"].startswith("<!-- factory-land ")]) == 1


def test_prs_stacked_above_one_that_needs_you_are_blocked(handoff_land, home, fake_gh, capsys):
    """A PR whose stack below it holds a `you` record is blocked, naming that task.

    The bottom of the stack is held past land.max_holds, so a person must merge it; both PRs
    stacked above it are `blocked` with `blocked_by` naming it, while its own record names
    everything stacked on it, from the open PRs. The one-shot pass ends with its block.
    """
    repo = handoff_land
    head_bottom, url_bottom = _live_pr(repo, home, fake_gh, "demo-t01")
    open_db(home).update("demo-t01", land_holds=3)
    head_mid, url_mid = _live_pr(repo, home, fake_gh, "demo-t02", base="factory/demo-t01",
                                 stacked_on="demo-t01")
    head_top, url_top = _live_pr(repo, home, fake_gh, "demo-t03", base="factory/demo-t02",
                                 stacked_on="demo-t02")

    assert main(["land", "--no-sandbox"]) == 0
    snap = landstate.fetch(repo)
    assert set(snap.tasks) == {"demo-t01", "demo-t02", "demo-t03"}

    bottom = snap.tasks["demo-t01"]
    why, do = handoff.describe("hold_cap", task_id="demo-t01", head=head_bottom,
                               pr_url=url_bottom, trunk=TRUNK, count=3, limit=2)
    assert (bottom.state, bottom.code, bottom.reason, bottom.next_step) == \
        ("you", "hold_cap", why, do)
    assert bottom.blocks == ("demo-t02", "demo-t03")     # handoff.stack_above over the open PRs

    for tid, head, url in (("demo-t02", head_mid, url_mid), ("demo-t03", head_top, url_top)):
        blocked = snap.tasks[tid]
        assert (blocked.state, blocked.code) == ("blocked", "blocked")
        assert blocked.blocked_by == "demo-t01"
        assert (blocked.reason, blocked.next_step) == ("Stacked on demo-t01, which needs you.",
                                                        None)
        assert (blocked.head, blocked.link) == (head, url)
    assert snap.tasks["demo-t02"].blocks == ("demo-t03",)
    assert snap.tasks["demo-t03"].blocks == ()

    # the one-shot pass ends with the bottom PR's block, naming what it blocks
    out = capsys.readouterr()
    lines = (out.out + out.err).rstrip("\n").splitlines()
    tail = [re.sub(rf"^{STAMP} ", "", line) for line in lines[-4:]]
    assert tail == [f"NEEDS YOU demo-t01 {url_bottom}", f"    why:    {why}", f"    do:     {do}",
                    "    blocks: demo-t02, demo-t03"]


def test_a_one_shot_pass_ends_with_what_needs_you(handoff_land, home, fake_gh, monkeypatch,
                                                 capsys):
    """A one-shot pass ends with the needs-you blocks of its plans' `you` records.

    A pass of a plan with nothing that needs a person ends with `nothing needs you`, and reports
    nothing from the plans it left out — not even the record another land wrote. A pass whose
    plans do need people ends with their blocks, in the order it judged them, and with no block
    for a PR it merged.
    """
    repo = handoff_land
    # human-t01's PR is open, and another land has recorded that it needs a person
    head_risk, url_risk = _live_pr(repo, home, fake_gh, "human-t01")
    _passing_gates(home, "human-t01", head_risk)
    _push_record(repo, _handoff("human-t01", head_risk, "risk_high", url_risk),
                 "refs/factory/land/tasks/human-t01")
    head_solo, _ = _live_pr(repo, home, fake_gh, "solo-t01")
    _sync_head(fake_gh, "solo-t01", head_solo, rollup=_running_ci())

    # a pass of the plan that has nothing needing a person, having left the other plan out
    assert main(["land", "--no-sandbox", "--plan", "solo"]) == 0
    out = capsys.readouterr()
    text = out.out + out.err
    assert text.rstrip("\n").splitlines()[-1].endswith("nothing needs you")
    assert "NEEDS YOU" not in text          # the other land's record is not this plan's to report
    untouched = landstate.fetch(repo)
    assert untouched.tasks["human-t01"].board == "another-land"   # nor its record to write
    assert untouched.tasks["solo-t01"].state == "waits"

    # the demo plan's own pass: one PR merges, three need a person
    head_cap, url_cap = _live_pr(repo, home, fake_gh, "cap-t01")
    open_db(home).update("cap-t01", status="conflict", land_fixes=2,
                         note=f"its PR conflicts with {TRUNK}: `factory run cap-t01` resolves it")
    head_prot, url_prot = _live_pr(repo, home, fake_gh, "prot-t01")
    _passing_gates(home, "prot-t01", head_prot)
    state = _github(fake_gh)
    state["prs"]["factory/prot-t01"]["files"] = [{"path": ".factory/config.yaml"}]
    fake_gh.write_text(json.dumps(state))
    head_ready, _ = _live_pr(repo, home, fake_gh, "ready-t01")
    _passing_gates(home, "ready-t01", head_ready)
    _scripted_lander(monkeypatch, "MERGE")

    assert main(["land", "--no-sandbox", "--plan", "demo"]) == 0
    assert _github(fake_gh)["prs"]["factory/ready-t01"]["state"] == "MERGED"

    # the pass ends with every `you` record's block, in the order it judged them, with the
    # timestamp a watch's blocks carry
    out = capsys.readouterr()
    lines = (out.out + out.err).rstrip("\n").splitlines()
    why_cap, do_cap = handoff.describe("fix_cap", task_id="cap-t01", pr_url=url_cap, trunk=TRUNK,
                                      count=2, limit=2, blocker=f"a conflict with {TRUNK}")
    why_risk, do_risk = handoff.describe("risk_high", task_id="human-t01", head=head_risk,
                                         pr_url=url_risk, trunk=TRUNK)
    why_prot, do_prot = handoff.describe("protected_path", task_id="prot-t01", head=head_prot,
                                        pr_url=url_prot, trunk=TRUNK, path=".factory/config.yaml")
    tail = [re.sub(rf"^{STAMP} ", "", line) for line in lines[-9:]]
    assert tail == [f"NEEDS YOU cap-t01 {url_cap}", f"    why:    {why_cap}", f"    do:     {do_cap}",
                    f"NEEDS YOU human-t01 {url_risk}", f"    why:    {why_risk}",
                    f"    do:     {do_risk}",
                    f"NEEDS YOU prot-t01 {url_prot}", f"    why:    {why_prot}",
                    f"    do:     {do_prot}"]
    text = "\n".join(lines)
    assert "nothing needs you" not in text
    assert "NEEDS YOU ready-t01" not in text      # a PR the pass merged is nobody's to do
    assert "NEEDS YOU solo-t01" not in text       # and a plan left out is not this pass's to report


def test_dry_run_says_what_you_do_and_writes_nothing(handoff_land, home, fake_gh, capsys):
    """The dry run fetches the records, prints what a person does, and writes nothing.

    A PR land would leave to a person gets `needs you:` with the record's reason, then an
    indented `do:` line with the next step; a PR stacked above one that needs a person prints
    `blocked by` that task. The records it fetched are in its checkout, origin is untouched, the
    board is not written and no PR is commented, labelled or merged.
    """
    repo = handoff_land
    head_base, url_base = _live_pr(repo, home, fake_gh, "base-t01", base="release")
    head_bottom, url_bottom = _live_pr(repo, home, fake_gh, "demo-t01")
    open_db(home).update("demo-t01", land_holds=3)
    _, url_mid = _live_pr(repo, home, fake_gh, "demo-t02", base="factory/demo-t01",
                          stacked_on="demo-t01")
    head_risk, _ = _live_pr(repo, home, fake_gh, "human-t01")     # no lander MERGE at its head yet
    head_ready, url_ready = _live_pr(repo, home, fake_gh, "ready-t01")
    head_gone, url_gone = _live_pr(repo, home, fake_gh, "gone-t01")
    _push_record(repo, _handoff("gone-t01", head_gone, "ready", url_gone),
                 "refs/factory/land/tasks/gone-t01")
    before = _land_refs(repo)
    assert before == ["refs/factory/land/tasks/gone-t01"]

    assert main(["land", "--dry-run"]) == 0
    out = capsys.readouterr()
    lines = [line for line in (out.out + out.err).splitlines() if line.strip()]

    def _line(tid):
        return next(line for line in lines if line.startswith(f"{tid:<30} "))

    # a PR land leaves to a person: its reason, then the indented `do:` line with the next step
    why_base, do_base = handoff.describe("other_base", task_id="base-t01", pr_url=url_base,
                                         trunk=TRUNK, base="release")
    line = _line("base-t01")
    assert f"needs you: {why_base}" in line and url_base in line
    after = lines[lines.index(line) + 1]
    assert after.startswith(" ") and "do:" in after and do_base in after

    why_hold, do_hold = handoff.describe("hold_cap", task_id="demo-t01", pr_url=url_bottom,
                                         trunk=TRUNK, count=3, limit=2)
    line = _line("demo-t01")
    assert f"needs you: {why_hold}" in line and url_bottom in line
    after = lines[lines.index(line) + 1]
    assert "do:" in after and do_hold in after and after.startswith(" ")

    # a PR stacked above one that needs a person is blocked by it
    assert "blocked by demo-t01" in _line("demo-t02") and url_mid in _line("demo-t02")

    # a risky PR waits until the lander has reviewed its head: only a person can merge it then
    line = _line("human-t01")
    assert "waits:" in line and "review" in line.lower() and "merge" in line.lower()

    # a ready PR keeps the line it has always had
    assert _line("ready-t01") == f"{'ready-t01':<30} ready {url_ready}"

    # it fetched the records (they are in this checkout's own refs) but wrote nothing: origin is
    # exactly as it was, the board is unwritten and no PR was touched
    local = git(repo, "for-each-ref", "--format=%(refname)", "refs/factory/land")
    assert "refs/factory/land/tasks/gone-t01" in local.splitlines()
    assert _land_refs(repo) == before
    snapshot, fetched_at = landstate.cached(open_db(home))
    assert (snapshot.tasks, snapshot.instances, fetched_at) == ({}, {}, None)
    state = _github(fake_gh)
    assert not [c for c in state["calls"] if c[:2] == ["label", "create"]]
    assert not [pr for pr in state["prs"].values() if pr.get("issue_comments")]
    assert not [pr for pr in state["prs"].values() if pr.get("labels")]
    assert all(pr["state"] == "OPEN" for pr in state["prs"].values())


def test_land_shares_how_it_stopped(handoff_land, home, fake_gh, monkeypatch, capsys):
    """The instance record tells the other lands how this one ended, and a failure to share one
    record never stops the pass.

    An exception mid-pass names itself in the record exactly as land prints it; Ctrl-C and
    SIGTERM both set `stopped`; and a GitHub failure while a pass shares its records is one event,
    stopping neither the pass nor the merge it is making.
    """
    repo = handoff_land
    head, _ = _live_pr(repo, home, fake_gh, "demo-t01")
    _sync_head(fake_gh, "demo-t01", head, rollup=_running_ci())
    land_pid = os.getpid()
    real_run_pass, real_readiness = land.run_pass, land.readiness

    # a pass that dies mid-judgement: what land prints is what its record names
    def explode(*args, **kwargs):
        raise RuntimeError("the lander exploded")

    monkeypatch.setattr(land, "run_pass", explode)
    assert main(["land", "--no-sandbox"]) == 1
    out = capsys.readouterr()
    assert "factory land failed: RuntimeError: the lander exploded" in out.out + out.err
    inst = landstate.fetch(repo).instances[claims.board_id(home)]
    assert (inst.stop_reason, bool(inst.stopped_at)) == ("RuntimeError: the lander exploded", True)
    assert (inst.host, inst.pid, inst.watching) == (socket.gethostname(), land_pid, False)

    # Ctrl-C: the record says the land was stopped, in land's own word for it
    def interrupt(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(land, "run_pass", interrupt)
    assert main(["land", "--no-sandbox"]) == 0
    out = capsys.readouterr()
    assert "factory land stopped" in out.out + out.err
    assert landstate.fetch(repo).instances[claims.board_id(home)].stop_reason == "stopped"

    # SIGTERM mid-pass stops the land the same way
    def term_mid_pass(*args, **kwargs):
        os.kill(os.getpid(), signal.SIGTERM)
        return real_readiness(*args, **kwargs)

    monkeypatch.setattr(land, "run_pass", real_run_pass)
    monkeypatch.setattr(land, "readiness", term_mid_pass)
    assert main(["land", "--no-sandbox"]) == 0
    out = capsys.readouterr()
    assert "factory land stopped" in out.out + out.err
    assert landstate.fetch(repo).instances[claims.board_id(home)].stop_reason == "stopped"

    # a GitHub failure while a pass shares its records is one event, and stops neither the pass
    # nor the merge it is making
    monkeypatch.setattr(land, "readiness", real_readiness)
    head_ready, _ = _live_pr(repo, home, fake_gh, "ready-t01")
    _passing_gates(home, "ready-t01", head_ready)
    _, url_you = _live_pr(repo, home, fake_gh, "base-t01", base="release")
    calls = _scripted_lander(monkeypatch, "MERGE")
    real_sync = landstate.sync_comment

    def failing_sync(root, pr_url, record):
        if pr_url == url_you:
            raise landstate.LandStateError("gh api failed: quota exhausted")
        return real_sync(root, pr_url, record)

    monkeypatch.setattr(landstate, "sync_comment", failing_sync)
    assert main(["land", "--no-sandbox"]) == 0
    out = capsys.readouterr()
    text = out.out + out.err
    assert text.count("quota exhausted") == 1 and "factory land failed" not in text
    assert _github(fake_gh)["prs"]["factory/ready-t01"]["state"] == "MERGED"
    assert [c["head"] for c in calls] == [head_ready]
    you = landstate.fetch(repo).tasks["base-t01"]
    assert (you.state, you.code) == ("you", "other_base")
