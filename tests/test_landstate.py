"""landstate: land's shared records on GitHub, cached on the board (docs/plans/land-handoffs.md).

Any number of `factory land` instances — and every board's `factory status --refresh` — read
the same truth: one record per open factory PR on `refs/factory/land/tasks/<TASK_ID>`, one per
land instance on `refs/factory/land/boards/<BOARD_ID>`, each a commit with no parent holding
`record.json`, plus each PR's one land comment and its `factory: needs human in loop` label. The module
fetches every ref in one `git fetch`, writes a PR's record with a leased push (a lost lease
refetches and re-runs the update, so two racing writers both keep their counts), force-pushes
an instance's own record, keeps a PR's land comment and label in step with its record, and
caches what it fetched where a read-only board can read it back. The tests use the bare origin
the `repo` fixture pushes to and the fake gh.
"""

import ast
import dataclasses
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from factory import github, handoff, landstate
from factory.contracts import parse_text
from factory.db import open_db
from conftest import GIT_ENV, git, plan_text

TASK = "demo-t01"
TASK_REF = f"refs/factory/land/tasks/{TASK}"
BOARD = "paddymc-laptop"                       # one land's board id, as claims.board_id names it
PR = "https://github.test/pr/1"
HEAD = "a" * 40                               # a candidate sha, as a board stores it
LABEL = "factory: needs human in loop"
MARKER = "<!-- factory-land "                 # the land comment's hidden first line
NOW = dt.datetime(2026, 12, 14, 12, 0, 0, tzinfo=dt.timezone.utc)


def _at(seconds_before: int = 0) -> str:
    """A record's timestamp, as land writes them everywhere: UTC, to the second."""
    return (NOW - dt.timedelta(seconds=seconds_before)).isoformat(timespec="seconds")


FETCHED_AT = _at(0)
FETCHED_LATER = _at(-90)


# ------------------------------------------------------------------ records, as land writes them

def _counts(**over):
    """Counts with every field set, as a shared record holds them."""
    values = dict(holds=("other-t01",), fixes=1, no_verdict={"b" * 40: 1}, refused=None)
    values.update(over)
    return handoff.Counts(**values)


def _handoff(task=TASK, head=HEAD, state="you", code="review", checked_at=None, counts=None, **over):
    """A Handoff as a land pass records it: the catalogue's fixed words for one case."""
    reason, next_step = handoff.describe(code, task_id=task, head=head, pr_url=PR, trunk="dev",
                                         logins="alice", reason="CI is running (2 of 5 checks pending).")
    values = dict(task_id=task, head=head, state=state, code=code, reason=reason,
                 next_step=next_step, link=PR, blocks=("demo-t02",), blocked_by=None,
                 since=_at(3600), board=BOARD, checked_at=checked_at or _at(60),
                 counts=counts if counts is not None else _counts())
    values.update(over)
    return handoff.Handoff(**values)


def _instance(board=BOARD, checked_at=None, **over):
    """An Instance as a land pass records its own state."""
    values = dict(board=board, host="laptop", pid=1234, watching=True, poll=30,
                  started_at=_at(3600), checked_at=checked_at or _at(30), stopped_at=None,
                  stop_reason=None, trunk="dev", trunk_sha="b" * 40, trunk_state="green",
                  trunk_failed=(("factory / tests", "https://github.test/check/1"),), trunk_since=None,
                  trunk_commit="fix the trunk", promotion_url=None, promotion_tasks=0)
    values.update(over)
    return handoff.Instance(**values)


# ------------------------------------------------------------------ the land refs on origin

def _run(root: Path, *args: str, stdin: str | None = None) -> str:
    """One git plumbing call in `root`, as landstate builds its record commits: no branch, no
    index, no working tree."""
    p = subprocess.run(["git", *args], cwd=root, input=stdin, capture_output=True, text=True,
                       check=True, env={**os.environ, **GIT_ENV})
    return p.stdout.strip()


def _push_record(root: Path, ref: str, record) -> str:
    """Another board's write: one commit with no parent holding record.json, force-pushed to
    `ref` on origin. The commit the module under test produces has exactly this shape, so the
    fixture plays the other side with the same plumbing."""
    text = record if isinstance(record, str) else handoff.to_json(record)
    blob = _run(root, "hash-object", "-w", "--stdin", stdin=text)
    tree = _run(root, "mktree", stdin=f"100644 blob {blob}\trecord.json")
    commit = _run(root, "commit-tree", tree, "-m", "record")
    _run(root, "push", "-q", "origin", f"+{commit}:{ref}")
    return commit


def _remote_record(root: Path, ref: str) -> str | None:
    """The record.json origin holds on `ref`: None when the ref is gone."""
    out = git(root, "ls-remote", "origin", ref)
    if not out:
        return None
    sha = out.split()[0]
    _run(root, "fetch", "-q", "origin", ref)
    return _run(root, "show", f"{sha}:record.json")


# ------------------------------------------------------------------ the git calls landstate makes

@pytest.fixture
def git_calls(tmp_path: Path, monkeypatch) -> Path:
    """A log of every git call the test process makes: a `git` earlier on PATH that records its
    arguments, then execs the real git. Nothing changes for the caller."""
    log = tmp_path / "git-calls.log"
    real = shutil.which("git")
    assert real, "git must be on PATH"
    bin_dir = tmp_path / "git-bin"
    bin_dir.mkdir()
    shim = bin_dir / "git"
    shim.write_text(
        f"""#!{sys.executable}
import os, sys
with open({str(log)!r}, "a") as f:
    f.write(repr(sys.argv[1:]) + "\\n")
os.execv({real!r}, ["git", *sys.argv[1:]])
""")
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return log


def _calls(log: Path) -> list[list[str]]:
    """The git calls logged so far, each one's arguments as a list."""
    text = log.read_text() if log.exists() else ""
    return [ast.literal_eval(line) for line in text.splitlines() if line.strip()]


# ------------------------------------------------------------------ the fake gh's state

def _state(fake_gh: Path) -> dict:
    """The fake gh's state, where its answers live: empty until a test seeds it."""
    if not fake_gh.exists():
        return {"prs": {}, "calls": []}
    return json.loads(fake_gh.read_text())


def _say(fake_gh: Path, **changes) -> dict:
    """Change the fake gh's state: how a test seeds a PR or the repository's labels."""
    state = _state(fake_gh)
    state.update(changes)
    fake_gh.write_text(json.dumps(state))
    return state


def _seed_pr(fake_gh: Path, url: str = PR) -> str:
    """One open PR on the fake GitHub, keyed by its own head branch."""
    state = _state(fake_gh)
    head = f"factory/pr-{url.rsplit('/', 1)[-1]}"
    state["prs"] = {**state["prs"], head: {"url": url, "state": "OPEN", "base": "dev",
                                           "title": f"PR {url}", "body": "",
                                           "issue_comments": []}}
    fake_gh.write_text(json.dumps(state))
    return url


def _pr(state: dict, url: str) -> dict:
    """The state's PR with this url."""
    return next(p for p in state["prs"].values() if p["url"] == url)


def _comments(root: Path, url: str) -> list[dict]:
    """A PR's issue comments, as the fake gh answers the listing: with their ids."""
    out = subprocess.run(["gh", "api", f"repos/demo/demo/issues/{url.rsplit('/', 1)[-1]}/comments"],
                         cwd=root, capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def _pr_labels(state: dict, url: str) -> list[str]:
    """The names of the labels a PR carries."""
    return [l["name"] for l in _pr(state, url).get("labels", [])]


def _repo_labels(state: dict) -> list[str]:
    """The names of the labels the repository has."""
    return [l["name"] for l in state.get("labels", [])]


def _land_plan():
    """Seven contracted tasks, for a board that holds some of their records."""
    ids = ("land-t01", "land-t02", "land-t03", "land-t04", "land-t05", "land-t06", "land-t07")
    body = "\n".join(f"""\
- id: {tid}
  goal: "Keep land's shared record for {tid}"
  spec_refs: []
  depends_on: []
  non_goals: []
  acceptance: ["Its record is shared"]
  verification: ["true"]
  risk: low
""" for tid in ids)
    return {t.id: t for t in parse_text(plan_text(body), "docs/plans/demo/land.md")}


# ------------------------------------------------------------------ the tests

def test_one_fetch_reads_every_task_and_instance_record(repo, git_calls, monkeypatch, capsys):
    """One fetch reads every task and instance record, and only that.

    `fetch` runs one `git fetch` of `+refs/factory/land/*:refs/factory/land/*` (pruning refs
    deleted on origin), every git call carrying `github.git_options`' flags. Each ref's commit
    holds its record.json — a task's Handoff, an instance's Instance — and a ref whose file
    does not parse is skipped with a warning on stderr. `write_board` force-pushes the
    instance's own record to `refs/factory/land/boards/BOARD_ID`.
    """
    monkeypatch.setenv("GH_TOKEN", "fake-token")   # git_options carries its flags when a token is set
    you = _handoff(state="you", code="review")
    waits = _handoff(task="demo-t02", state="waits", code="waits", checked_at=_at(120))
    instance = _instance()
    _push_record(repo, f"refs/factory/land/tasks/{you.task_id}", you)
    _push_record(repo, f"refs/factory/land/tasks/{waits.task_id}", waits)
    _push_record(repo, "refs/factory/land/tasks/broken-t01", "not the json a record is")
    before = len(_calls(git_calls))                # the fixture's own pushes, not the module's
    landstate.write_board(repo, instance)          # the instance's own ref, by the module itself

    snapshot = landstate.fetch(repo)
    calls = _calls(git_calls)[before:]             # every git call the module made

    # every task and instance record, read from each ref's record.json
    assert snapshot.tasks == {you.task_id: you, waits.task_id: waits}
    assert "broken-t01" not in snapshot.tasks       # a ref whose file does not parse is skipped
    err = capsys.readouterr().err
    assert "broken-t01" in err                      # ... with a warning on stderr naming it

    # one fetch of the whole land namespace, pruning, and nothing else
    fetches = [c for c in calls if "fetch" in c]
    assert len(fetches) == 1
    assert "+refs/factory/land/*:refs/factory/land/*" in fetches[0]
    assert "--prune" in fetches[0] or "-p" in fetches[0]
    assert "origin" in fetches[0]
    # every git call the module makes carries github.git_options' flags
    options = github.git_options(os.environ)
    assert options and all(option in c for c in calls for option in options)
    # and none of them touches a branch, the working tree or the index
    assert not [c for c in calls if set(c) & {"checkout", "branch", "reset", "clean", "stash",
                                              "worktree", "rebase", "merge", "add", "commit",
                                              "cherry-pick", "revert", "restore", "switch"}]

    # write_board's record is read back by that one fetch, and a second, unrelated record
    # replaces it: two no-parent commits only land with a force push
    assert snapshot.instances == {instance.board: instance}
    newer = dataclasses.replace(instance, checked_at=_at(10), trunk_state="red")
    landstate.write_board(repo, newer)
    assert landstate.fetch(repo).instances == {newer.board: newer}

    # a ref deleted on origin is gone from the next fetch: the fetch prunes
    git(repo, "push", "-q", "origin", "--delete", f"refs/factory/land/tasks/{you.task_id}")
    assert landstate.fetch(repo).tasks == {waits.task_id: waits}


def test_a_leased_write_retries_and_keeps_both_writers_counts(repo, git_calls):
    """A leased write: the lease is on the value read, a lost lease retries on the fetched
    record, and two writers racing on one ref both keep their counts.

    Writer two reads a record and, while it holds it, writer one pushes its own count to the
    same ref. Writer two's leased push loses, the module fetches and calls the update again on
    writer one's record, and both writers' counts end up kept: writer one's fix and writer
    two's hold. A lease that never holds gives up after three tries with LandStateError. The
    pushed record is one commit with no parent holding record.json.
    """
    start = _handoff(state="you", code="review", counts=handoff.Counts((), 0, {}, None))

    def one_more_fix(record):
        """Writer one's count: one more fix than the record it was handed."""
        return handoff.Counts(record.counts.holds, record.counts.fixes + 1,
                              record.counts.no_verdict, record.counts.refused)

    def one_more_hold(record):
        """Writer two's count: one more hold than the record it was handed."""
        return handoff.Counts(record.counts.holds + ("other-t02",), record.counts.fixes,
                              record.counts.no_verdict, record.counts.refused)

    read = _push_record(repo, TASK_REF, start)
    seen = []

    def writer_two(record):
        seen.append(record)
        if len(seen) == 1:                  # the race: another board wins while this one holds
            landstate.write_task(repo, TASK,
                                 lambda old: dataclasses.replace(old, counts=one_more_fix(old)))
        return dataclasses.replace(record, counts=one_more_hold(record))

    before = len(_calls(git_calls))                # the fixture's push, not the module's
    landstate.write_task(repo, TASK, writer_two)
    calls = _calls(git_calls)[before:]

    # the update ran on the record as it was read, then again on the record that won the race
    assert [r.counts.fixes for r in seen] == [0, 1]
    # both writers' counts are kept on the ref: writer one's fix, writer two's hold
    final = handoff.from_json(_remote_record(repo, TASK_REF))
    assert final.counts.fixes == 1
    assert final.counts.holds == ("other-t02",)

    # three leased pushes: writer one's, writer two's lost one, and its retried one
    pushes = [c for c in calls if "push" in c and any(TASK_REF in arg for arg in c)]
    assert len(pushes) == 3
    for c in pushes:
        assert any(arg.startswith(f"--force-with-lease={TASK_REF}:") for arg in c)
    assert any(arg == f"--force-with-lease={TASK_REF}:{read}" for arg in pushes[0])   # leased on
    assert any(arg == f"--force-with-lease={TASK_REF}:{read}" for arg in pushes[1])   # the value read

    # the pushed record is one commit with no parent, holding record.json and nothing else
    sha = git(repo, "ls-remote", "origin", TASK_REF).split()[0]
    assert not [l for l in git(repo, "cat-file", "-p", sha).splitlines() if l.startswith("parent ")]
    assert [l.split("\t")[-1] for l in git(repo, "ls-tree", sha).splitlines()] == ["record.json"]
    assert handoff.from_json(git(repo, "show", f"{sha}:record.json")) == final

    # a lease that never holds: three tries, then LandStateError, and none of the writer's record
    tries = []

    def never_wins(record):
        tries.append(record)
        _push_record(repo, TASK_REF, _handoff(checked_at=f"2020-01-0{len(tries)}T00:00:00+00:00"))
        return dataclasses.replace(record, reason="only mine")

    with pytest.raises(landstate.LandStateError):
        landstate.write_task(repo, TASK, never_wins)
    assert len(tries) == 3
    assert "only mine" not in _remote_record(repo, TASK_REF)


def test_an_unchanged_record_is_not_pushed(repo, git_calls):
    """An unchanged record writes nothing; a changed one is pushed once.

    A task with no record yet: the update sees None and what it returns is written to the
    task's ref. An update that returns the record it was given — even with only checked_at
    moved — writes nothing at all. A changed record is pushed once, leased on the value read.
    """
    seen = []
    made = _handoff(state="you", code="review")

    before = len(_calls(git_calls))
    landstate.write_task(repo, TASK, lambda old: (seen.append(old), made)[1])
    first = _calls(git_calls)[before:]
    assert seen == [None]                              # a task with no record: update sees None
    writes = [c for c in first if "push" in c]
    assert len(writes) == 1 and any(TASK_REF in arg for arg in writes[0])
    assert all(any(arg.startswith(f"--force-with-lease={TASK_REF}") for arg in c) for c in writes)
    sha = git(repo, "ls-remote", "origin", TASK_REF).split()[0]
    assert handoff.from_json(_remote_record(repo, TASK_REF)) == made

    # update returning the record it was given: nothing is written
    git_calls.write_text("")
    landstate.write_task(repo, TASK, lambda old: (seen.append(old), old)[1])
    assert seen[1] == made                             # the update saw the current record
    assert not [c for c in _calls(git_calls) if "push" in c]
    assert git(repo, "ls-remote", "origin", TASK_REF).split()[0] == sha

    # only checked_at moved: still nothing to write
    landstate.write_task(repo, TASK, lambda old: (seen.append(old),
                                                  dataclasses.replace(made, checked_at=_at(0)))[1])
    assert not [c for c in _calls(git_calls) if "push" in c]
    assert git(repo, "ls-remote", "origin", TASK_REF).split()[0] == sha

    # a changed record is pushed once, leased on the value read
    changed = dataclasses.replace(made, state="waits", code="ready", reason="Ready.", blocks=())
    landstate.write_task(repo, TASK, lambda old: (seen.append(old), changed)[1])
    pushes = [c for c in _calls(git_calls) if "push" in c]
    assert len(pushes) == 1
    assert any(arg == f"--force-with-lease={TASK_REF}:{sha}" for arg in pushes[0])
    assert handoff.from_json(_remote_record(repo, TASK_REF)) == changed
    assert seen == [None, made, made, made]


def test_deleting_a_task_record_is_leased(repo, git_calls):
    """Deleting a task's record is a leased delete of that ref; a task with no record deletes
    nothing.

    The delete carries `--force-with-lease` on the value the ref held, and no git call touches
    a branch, the working tree or the index.
    """
    read = _push_record(repo, TASK_REF, _handoff())
    git_calls.write_text("")

    landstate.delete_task(repo, TASK)

    assert git(repo, "ls-remote", "origin", TASK_REF) == ""       # the ref is gone
    calls = _calls(git_calls)
    pushes = [c for c in calls if "push" in c]
    assert len(pushes) == 1
    assert any(arg == f"--force-with-lease={TASK_REF}:{read}" for arg in pushes[0])   # leased on
    assert any(TASK_REF in arg for arg in pushes[0])               # the value it read
    # nothing touches a branch, the working tree or the index
    assert not [c for c in calls if set(c) & {"checkout", "branch", "reset", "clean", "stash",
                                              "worktree", "rebase", "merge", "add", "commit",
                                              "cherry-pick", "revert", "restore", "switch"}]
    assert not any("refs/heads" in arg for c in calls for arg in c)
    assert git(repo, "status", "--porcelain") == ""                # index and working tree untouched
    assert git(repo, "for-each-ref", "--format=%(refname)", "refs/heads") == "refs/heads/main"

    # a task with no record: nothing to delete, nothing pushed, no error
    git_calls.write_text("")
    landstate.delete_task(repo, "demo-t09")
    assert not [c for c in _calls(git_calls) if "push" in c]


def test_the_land_comment_is_posted_once_and_edited_in_place(repo, fake_gh):
    """One land comment per PR, edited in place when the record changes, left alone when it
    has not.

    The first `you` record posts handoff.comment_body as the PR's one land comment (its hidden
    first line is the marker). A changed record edits that same comment by its id, through
    `gh api -X PATCH repos/{owner}/{repo}/issues/comments/ID`; an unchanged record makes no
    write. A PR with no land comment whose record is not `you` gets no comment, and a person's
    comment is never touched.
    """
    url = _seed_pr(fake_gh)
    state = _state(fake_gh)
    _pr(state, url)["issue_comments"] = [{"body": "Please answer the conversation",
                                          "user": {"login": "alice"}}]
    fake_gh.write_text(json.dumps(state))

    you = _handoff(state="you", code="review")
    landstate.sync_comment(repo, url, you)

    listed = _comments(repo, url)                       # the listing answers each comment's id
    lands = [c for c in listed if c["body"].startswith(MARKER)]
    assert len(listed) == 2 and len(lands) == 1        # posted once, beside the person's comment
    assert lands[0]["body"] == handoff.comment_body(you, url)
    first_id = lands[0]["id"]

    # the record changes: the same comment is edited in place, not posted again
    later = dataclasses.replace(you, reason="alice requested changes again.", checked_at=_at(30))
    landstate.sync_comment(repo, url, later)
    listed = _comments(repo, url)
    lands = [c for c in listed if c["body"].startswith(MARKER)]
    assert len(listed) == 2 and len(lands) == 1 and lands[0]["id"] == first_id
    assert lands[0]["body"] == handoff.comment_body(later, url)

    # the edit was the pinned PATCH call, on that comment's id
    patch = [c for c in _state(fake_gh)["calls"] if "PATCH" in c and "/labels/" not in " ".join(c)]
    assert len(patch) == 1 and f"issues/comments/{first_id}" in " ".join(patch[0])

    # an unchanged record: no comment is written
    mark = len(_state(fake_gh)["calls"])
    landstate.sync_comment(repo, url, later)
    writes = [c for c in _state(fake_gh)["calls"][mark:] if "/labels/" not in " ".join(c)
              and c[:1] == ["api"] and ("PATCH" in c or any(arg.startswith("body=") for arg in c))]
    assert not writes
    assert len(_comments(repo, url)) == 2               # still the person's comment and one land comment

    # the record stops needing you: the same comment is edited again, to the new body
    stops = dataclasses.replace(you, state="waits", code="waits", reason="CI is running.",
                                checked_at=_at(15))
    landstate.sync_comment(repo, url, stops)
    listed = _comments(repo, url)
    lands = [c for c in listed if c["body"].startswith(MARKER)]
    assert len(lands) == 1 and lands[0]["id"] == first_id
    assert lands[0]["body"] == handoff.comment_body(stops, url)

    # a PR with no land comment whose record is not `you` gets no comment
    other = _seed_pr(fake_gh, "https://github.test/pr/2")
    landstate.sync_comment(repo, other, stops)
    assert not [c for c in _comments(repo, other) if c["body"].startswith(MARKER)]

    # a person's comment is never touched
    assert [c["body"] for c in _comments(repo, url) if not c["body"].startswith(MARKER)] \
        == ["Please answer the conversation"]


def test_the_label_marks_exactly_the_prs_that_need_you(repo, fake_gh):
    """The `factory: needs human in loop` label follows the record: on a PR that needs you, off when it
    stops, created in the repository on first use, and never on a PR that does not.

    A repository that already has the label answers a sync's creation with GitHub's
    already_exists, which the sync accepts.
    """
    one = _seed_pr(fake_gh)
    two = _seed_pr(fake_gh, "https://github.test/pr/2")
    you = _handoff(state="you", code="review")
    waits = dataclasses.replace(you, state="waits", code="waits", reason="CI is running.")

    # a PR that does not need you: no label
    landstate.sync_comment(repo, two, waits)
    assert _pr_labels(_state(fake_gh), two) == []

    landstate.sync_comment(repo, one, you)
    state = _state(fake_gh)
    assert _pr_labels(state, one) == [LABEL]           # you: labelled
    assert _repo_labels(state) == [LABEL]              # created in the repository on first use
    assert _pr_labels(state, two) == []                 # exactly the PRs that need you

    # the label is already in the repository: a sync accepts GitHub's already_exists answer
    landstate.sync_comment(repo, one, dataclasses.replace(you, reason="alice again.",
                                                          checked_at=_at(30)))
    state = _state(fake_gh)
    assert _pr_labels(state, one) == [LABEL] and _repo_labels(state) == [LABEL]

    # the record stops needing you: the label comes off the PR, but stays in the repository
    landstate.sync_comment(repo, one, waits)
    state = _state(fake_gh)
    assert _pr_labels(state, one) == [] and _repo_labels(state) == [LABEL]

    # a repository that starts with the label: accepted from the first use on
    _say(fake_gh, labels=[{"name": LABEL, "color": "ededed", "description": ""}])
    three = _seed_pr(fake_gh, "https://github.test/pr/3")
    landstate.sync_comment(repo, three, you)
    state = _state(fake_gh)
    assert _pr_labels(state, three) == [LABEL] and _repo_labels(state) == [LABEL]
    assert _pr_labels(state, one) == []                # only the PRs that need you are labelled


def test_a_label_with_the_old_name_is_renamed(repo, fake_gh):
    """A repository labelled before the rename: every PR keeps one label, under its new name, and a PR
    that stopped needing a person loses it, whichever of the two land reaches first."""
    old = {"name": "factory: needs you", "color": "ededed", "description": ""}
    you = _handoff(state="you", code="review")
    waits = dataclasses.replace(you, state="waits", code="waits", reason="CI is running.")
    for first in ("you", "waits"):
        one, two = _seed_pr(fake_gh), _seed_pr(fake_gh, "https://github.test/pr/2")
        state = _state(fake_gh)
        for pr in state["prs"].values():
            pr["labels"] = [dict(old)]
        state["labels"] = [dict(old)]
        fake_gh.write_text(json.dumps(state))

        for url, record in ((one, you), (two, waits)) if first == "you" else ((two, waits), (one, you)):
            landstate.sync_comment(repo, url, record)
        state = _state(fake_gh)
        assert _repo_labels(state) == [LABEL]
        assert _pr_labels(state, one) == [LABEL] and _pr_labels(state, two) == []


def test_a_comment_is_edited_only_when_its_text_changes(repo, fake_gh):
    """Checking a PR again, with nothing new to say, leaves its comment alone."""
    url = _seed_pr(fake_gh)
    you = _handoff(state="you", code="review")
    landstate.sync_comment(repo, url, you)
    before = _comments(repo, url)
    landstate.sync_comment(repo, url, dataclasses.replace(you, checked_at=_at(30)))
    assert _comments(repo, url) == before
    landstate.sync_comment(repo, url, dataclasses.replace(you, reason="Something else.", checked_at=_at(30)))
    after = _comments(repo, url)
    assert len(after) == 1 and "Something else." in after[0]["body"]


def test_a_label_github_refuses_is_an_error(repo, fake_gh):
    """Taking the label off a PR that lacks it is fine; any other refusal is reported."""
    waits = _handoff(state="waits", code="waits", reason="CI is running.")
    landstate.sync_comment(repo, _seed_pr(fake_gh), waits)      # never labelled: nothing to take off

    with pytest.raises(landstate.LandStateError, match="PR #404"):
        landstate._sync_label(repo, "404", needed=False)
    with pytest.raises(landstate.LandStateError, match="PR #404"):
        landstate._sync_label(repo, "404", needed=True)


def test_the_cache_reads_back_through_a_read_only_board(repo, home):
    """The board's cache: fetch once, cache, read back through a read-only connection.

    `land_tasks` and `land_instances` exist in factory/db.py's schema, so opening a board
    creates them. `cache` replaces both tables' rows and records fetched_at; `cached` reads the
    snapshot and fetched_at back — through a read-only connection too — or an empty snapshot
    and None before any cache. `current` keeps only the records that still apply: the task on
    the board, at the record's head, in a status that still means something.
    """
    tasks = _land_plan()
    for tid in tasks:
        _push_record(repo, f"refs/factory/land/tasks/{tid}", _handoff(task=tid, state="you",
                                                                       code="review"))
    instance = _instance()
    landstate.write_board(repo, instance)
    snapshot = landstate.fetch(repo)

    # the cache tables exist as soon as a board opens
    db = open_db(home)
    tables = {row["name"] for row in db.conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"land_tasks", "land_instances"} <= tables

    # before any cache: an empty snapshot and no fetched_at, writable or read-only
    empty, at = landstate.cached(db)
    assert empty.tasks == {} and empty.instances == {} and at is None
    db.close()
    ro = open_db(home, readonly=True)                  # a reader's connection
    empty, at = landstate.cached(ro)
    assert empty.tasks == {} and empty.instances == {} and at is None
    ro.close()

    # cache, then read back through the read-only board
    db = open_db(home)
    landstate.cache(db, snapshot, FETCHED_AT)
    db.close()
    ro = open_db(home, readonly=True)
    cached, at = landstate.cached(ro)
    assert cached.tasks == snapshot.tasks
    assert cached.instances == snapshot.instances
    assert at == FETCHED_AT
    ro.close()

    # cache replaces both tables' rows: a record deleted on origin leaves the next cache
    git(repo, "push", "-q", "origin", "--delete", "refs/factory/land/tasks/land-t01")
    db = open_db(home)
    landstate.cache(db, landstate.fetch(repo), FETCHED_LATER)
    db.close()
    ro = open_db(home, readonly=True)
    cached, at = landstate.cached(ro)
    assert set(cached.tasks) == set(snapshot.tasks) - {"land-t01"}
    assert cached.instances == snapshot.instances
    assert at == FETCHED_LATER
    ro.close()

    # current keeps the records that still apply: on the board, at the record's head, in a
    # status that still means something
    db = open_db(home)
    for task in tasks.values():
        db.upsert_task(task)
    db.update("land-t01", status="pr_open", candidate_sha=HEAD, pr_url=PR)           # still open
    db.update("land-t02", status="conflict", candidate_sha=HEAD, pr_url=PR)          # conflicting
    db.update("land-t03", status="building", candidate_sha=HEAD, pr_url=PR)          # an active run
    db.update("land-t04", status="pr_open", candidate_sha="0" * 40, pr_url=PR)  # head moved on
    db.update("land-t05", status="merged", candidate_sha=HEAD)                  # already landed
    db.update("land-t07", status="queued", candidate_sha=HEAD)                   # waiting to run
    records = landstate.current(db, snapshot)                   # land-t06 is not on the board
    kept = records.tasks if hasattr(records, "tasks") else records
    assert set(kept) == {"land-t01", "land-t02", "land-t03"}
    assert kept["land-t01"] == snapshot.tasks["land-t01"]
    db.close()
