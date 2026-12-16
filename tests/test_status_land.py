"""`factory status`, `factory show` and `--json` once `land:` is configured
(docs/plans/land-handoffs.md#design).

Every board refresh fetches land's shared records into its cache, so plain `factory status` can
say what each land concluded: after the worker's line one line per cached instance that ran in the
last 24 hours, and, when anything needs you, a needs-you section before the plans — the board's
own cases first, then one block per task whose record is `you`, in plan order. A PR task's line
ends with its record's state, `factory show` adds a `## land` section, and `factory status --json`
carries the record in its row. Without `land:` configured nothing changes, even when the board's
cache already holds records. The boards are built like tests/test_web_land.py's boards, their
snapshots cached through `landstate.cache` or fetched from the bare origin the `repo` fixture
pushes to, and read back through `main(["status"|"show", ...])`, as the CLI does.
"""

import dataclasses
import datetime as dt
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from factory import handoff, landstate, worker
from factory.cli import main
from factory.db import open_db

from test_landstate import _push_record
from test_web import _board, _contract, _dead_pid
from test_web_land import (H1, H2, H3, H4, LAND_CONFIG, TRUNK, TRUNK_SHA, _cache, _instance,
                           _now, _record)

PR = {n: f"https://github.test/pr/{n}" for n in range(1, 8)}
H5 = "5e6f708192a3" + "0" * 28
H6 = "6f708192a3b4" + "0" * 28
H7 = "708192a3b4c5" + "0" * 28


@pytest.fixture
def land_repo(repo, monkeypatch):
    """The demo repo with land: configured, and current, so factory status reads its config."""
    (repo / ".factory/config.yaml").write_text(LAND_CONFIG)
    monkeypatch.chdir(repo)
    return repo


def _worker(home, pid=os.getpid()):
    """A live worker.json, so status starts with the worker's line."""
    now = _now()
    (home / "worker.json").write_text(json.dumps(
        {"pid": pid, "started_at": now, "updated_at": now, "budget": 100.0, "state": "idle",
         "detail": "nothing to do"}))


def _open_prs(home, tasks):
    """A board holding one task per (task id, status, PR url, candidate head)."""
    db = _board(home, [_contract(task_id) for task_id, *_ in tasks])
    for task_id, status, pr_url, head in tasks:
        db.update(task_id, status=status, pr_url=pr_url, candidate_sha=head)
    return db


def _task_line(out, task_id):
    """The plan-listing line for one task."""
    return next(l for l in out.splitlines() if l.lstrip().startswith(task_id))


def _land_lines(out):
    """The status output's land-instance lines, in print order."""
    return [l for l in out.splitlines() if l.startswith("land on ")]


# ----------------------------------------------------------------- the refresh, with land:

def test_refresh_caches_every_lands_records(home, land_repo, fake_gh, monkeypatch, capsys):
    """With land: configured, the refresh behind factory status --refresh (and the worker's own
    refresh) fetches land's shared records once and caches them after its other reconciliation;
    a failed fetch prints a warning and leaves the cache as it was."""
    db = _board(home, [_contract("demo-t01"), _contract("demo-t02")])
    db.update("demo-t01", status="pr_open", pr_url=PR[1], candidate_sha=H1)
    db.update("demo-t02", status="building", progress="build#1 step 2/20")
    db.claim("demo-t02", _dead_pid())          # a run the refresh must flag failed before the fetch
    db.close()

    devbox = _instance("devbox", "devbox")
    ready = _record("demo-t01", H1, "ready", reason="Every gate passed. Merging is your approval.",
                    pr_url=PR[1])
    _push_record(land_repo, f"{landstate.BOARD_PREFIX}devbox", devbox)
    _push_record(land_repo, f"{landstate.TASK_PREFIX}demo-t01", ready)

    real_fetch, real_cache = landstate.fetch, landstate.cache
    fetches, caches, states_at_fetch = [], [], []

    def fetch(root, *args, **kwargs):
        fetches.append(root)
        states_at_fetch.append(open_db(home).task("demo-t02")["status"])
        return real_fetch(root, *args, **kwargs)

    def cache(db, snapshot, *args, **kwargs):
        caches.append(snapshot)
        return real_cache(db, snapshot, *args, **kwargs)

    monkeypatch.setattr(landstate, "fetch", fetch)
    monkeypatch.setattr(landstate, "cache", cache)

    assert main(["status", "--refresh"]) == 0
    assert len(fetches) == 1 and len(caches) == 1        # one fetch and one cache per refresh
    assert states_at_fetch == ["failed"]                 # ...after the rest of the reconciliation
    assert "land on devbox" in capsys.readouterr().out   # the cache the status then reads

    def state():
        db = open_db(home)
        try:
            return landstate.cached(db)
        finally:
            db.close()

    snapshot, fetched_at = state()
    assert sorted(snapshot.instances) == ["devbox"]
    assert snapshot.tasks["demo-t01"].reason == ready.reason
    assert fetched_at is not None
    db = open_db(home)
    assert landstate.current(db, snapshot) == {"demo-t01": snapshot.tasks["demo-t01"]}
    db.close()

    # the worker's refresh caches too
    _push_record(land_repo, f"{landstate.BOARD_PREFIX}laptop",
                 dataclasses.replace(_instance("laptop", "laptop", checked=-25), watching=False))
    db = open_db(home)
    worker._refresh_board(land_repo, db)
    db.close()
    assert len(fetches) == 2 and len(caches) == 2
    snapshot, _ = state()
    assert sorted(snapshot.instances) == ["devbox", "laptop"]

    # a failed fetch is a warning, and the cache is left as it was
    before = state()
    subprocess.run(["git", "remote", "set-url", "origin", str(land_repo / "gone-origin")],
                   cwd=land_repo, check=True, capture_output=True)
    assert main(["status", "--refresh"]) == 0
    said = capsys.readouterr()
    assert "warning" in (said.out + said.err).lower()
    assert len(fetches) == 3 and len(caches) == 2       # the cache is not written again
    assert state() == before


# ----------------------------------------------------------------- status's land lines

def test_status_starts_with_a_line_per_land(home, land_repo, capsys):
    """With land: configured, status prints after the worker's line one line per cached instance
    that ran in the last 24 hours — watching, one pass, or stopped, each with the trunk and how
    long ago the board fetched — and says no land has shared before any fetch."""
    db = _board(home, [_contract("demo-t01"), _contract("demo-t02")])
    db.close()
    _worker(home)

    assert main(["status"]) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0].startswith("worker: pid")                        # the worker's line, when there is one
    assert lines[1] == "land: no land has shared its state with this board"
    assert next(i for i, l in enumerate(lines) if l.startswith("demo ")) > 1   # the plans come later

    watching = _instance("devbox", "devbox", checked=-30)
    one_pass = dataclasses.replace(_instance("laptop", "laptop", checked=-120), watching=False)
    stopped = _instance("board", "board", checked=-1800, stopped_at=_now(-1800),
                        stop_reason="PipelineError: git worktree add failed")
    ancient = _instance("ancient", "ancient", checked=-3 * 24 * 3600)
    db = open_db(home)
    _cache(db, instances=[("devbox", watching), ("laptop", one_pass), ("board", stopped),
                          ("ancient", ancient)], fetched=-30)
    db.close()

    assert main(["status"]) == 0
    out = capsys.readouterr().out
    land = _land_lines(out)
    assert len(land) == 3 and "ancient" not in out    # an instance that last ran 3 days ago gets no line
    lines = out.splitlines()
    assert lines[0].startswith("worker: pid")
    assert land == lines[1:4]                         # right after the worker's line
    assert next(i for i, l in enumerate(lines) if l.startswith("demo ")) > 3
    trunk_and_fresh = rf" · {TRUNK} green at {TRUNK_SHA[:7]}\S* · fetched \S+ ago$"
    assert re.fullmatch(rf"land on devbox: watching, last pass \d+s ago" + trunk_and_fresh,
                        next(l for l in land if l.startswith("land on devbox")))
    assert re.fullmatch(r"land on laptop: one pass 2m\d*s? ago" + trunk_and_fresh,
                        next(l for l in land if l.startswith("land on laptop")))
    stopped_line = next(l for l in land if l.startswith("land on board"))
    assert (f"land on board: stopped " in stopped_line
            and stopped.stopped_at[11:16] in stopped_line
            and "PipelineError: git worktree add failed" in stopped_line)
    assert re.search(trunk_and_fresh, stopped_line)


# ----------------------------------------------------------------- the needs-you section

def test_status_lists_what_needs_you_before_the_plans(home, land_repo, capsys):
    """When anything needs you, the land lines are followed by `needs you:` — the board's own
    cases first, then one block per task whose record is `you`, in plan order — and nothing extra
    is printed when nothing needs you."""
    you1 = _record("demo-t01", H1, "you", "protected_path", pr_url=PR[1],
                   path=".github/workflows/ci.yml", blocks=("demo-t03",))
    you2 = _record("demo-t02", H2, "you", "review", pr_url=PR[2], logins="alice")
    waits3 = _record("demo-t03", H3, "waits", reason="CI is running (2 of 5 checks pending).")
    red = _instance("devbox", "devbox", trunk_state="red",
                    failed=(("fmt", "https://github.test/checks/11"),),
                    commit="HEAD is #166 (demo-t01), landed by factory land")
    stopped = _instance("laptop", "laptop", checked=-3 * 3600 + 30, stopped_at=_now(-3 * 3600),
                       stop_reason="PipelineError: git worktree add failed")
    db = _open_prs(home, [("demo-t01", "pr_open", PR[1], H1),
                          ("demo-t02", "pr_open", PR[2], H2),
                          ("demo-t03", "pr_open", PR[3], H3)])
    _cache(db, tasks=[("demo-t01", you1), ("demo-t02", you2), ("demo-t03", waits3)],
           instances=[("devbox", red), ("laptop", stopped)])
    db.close()

    assert main(["status"]) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    land_at = [i for i, l in enumerate(lines) if l.startswith("land on ")]
    assert land_at, "status prints one line per cached land instance"
    assert lines[land_at[-1] + 1] == "needs you:"             # the land lines are followed by it
    plans_at = next(i for i, l in enumerate(lines) if i > land_at[-1] and l.startswith("demo "))
    section = "\n".join(lines[land_at[-1] + 1:plans_at])
    cases = handoff.board_cases([red, stopped], 3, dt.datetime.now(dt.timezone.utc))
    assert [c[0] for c in cases] == ["trunk_red", "land_stopped"]   # the fixture, as the board sees it
    at_task = section.index("NEEDS YOU demo-t01")
    for code, reason, next_step in cases:                     # the board's own cases come first
        assert reason in section and next_step in section
        assert section.index(reason) < at_task
    for you, pr in ((you1, PR[1]), (you2, PR[2])):             # the blocks handoff.render returns
        for line in handoff.render(you, pr):
            assert re.search(rf"^\s*{re.escape(line)}$", out, re.M)
    assert (section.index("NEEDS YOU demo-t01") < section.index("NEEDS YOU demo-t02"))  # in plan order
    assert waits3.reason not in section     # a PR land is handling is not a need-you row

    # nothing needs you: a green land and no `you` records, and no section is printed at all
    db = open_db(home)
    _cache(db, tasks=[("demo-t01", _record("demo-t01", H1, "ready", pr_url=PR[1],
                                           reason="Every gate passed. Merging is your approval.")),
                      ("demo-t02", _record("demo-t02", H2, "waits",
                                           reason="CI is running (1 of 2 checks pending)."))],
           instances=[("devbox", _instance("devbox", "devbox"))])
    db.close()
    assert main(["status"]) == 0
    out = capsys.readouterr().out
    assert "needs you:" not in out and "NEEDS YOU" not in out


# ----------------------------------------------------------------- PR task lines

def test_pr_task_lines_show_their_record(home, land_repo, capsys):
    """A pr_open, conflict, ci_failed or changes_requested task's line ends with its PR URL and
    its record's state — needs you: REASON, blocked by TASK_ID, land: fixing…, land: ready or
    land: REASON — and a task without a current record keeps today's line."""
    you = _record("demo-t01", H1, "you", "protected_path", pr_url=PR[1],
                  path=".github/workflows/ci.yml")
    blocked = _record("demo-t02", H2, "blocked", "blocked", pr_url=PR[2],
                      blocked_by="demo-t01", blocker="demo-t01")
    fixing = _record("demo-t03", H3, "fixing", pr_url=PR[3],
                     reason="Factory land is fixing CI on this PR.")
    ready = _record("demo-t04", H4, "ready", pr_url=PR[4],
                    reason="Every gate passed. Merging is your approval.")
    waits = _record("demo-t05", H5, "waits", pr_url=PR[5],
                    reason="CI is running (2 of 5 checks pending).")
    stale = _record("demo-t07", "e" * 40, "you", "risk_high", pr_url=PR[7])
    db = _open_prs(home, [("demo-t01", "pr_open", PR[1], H1),
                          ("demo-t02", "pr_open", PR[2], H2),
                          ("demo-t03", "conflict", PR[3], H3),
                          ("demo-t04", "ci_failed", PR[4], H4),
                          ("demo-t05", "changes_requested", PR[5], H5),
                          ("demo-t06", "pr_open", PR[6], H6),
                          ("demo-t07", "pr_open", PR[7], H7)])
    _cache(db, tasks=[("demo-t01", you), ("demo-t02", blocked), ("demo-t03", fixing),
                      ("demo-t04", ready), ("demo-t05", waits), ("demo-t07", stale)],
           instances=[("devbox", _instance("devbox", "devbox"))])
    db.close()

    assert main(["status"]) == 0
    out = capsys.readouterr().out
    assert _task_line(out, "demo-t01").endswith(f"{PR[1]} · needs you: {you.reason}")
    assert _task_line(out, "demo-t02").endswith(f"{PR[2]} · blocked by demo-t01")
    line = _task_line(out, "demo-t03")
    assert line.endswith(f"{PR[3]} · land: {fixing.reason}") or f"{PR[3]} · land: fixing" in line
    line = _task_line(out, "demo-t04")
    assert line.endswith(f"{PR[4]} · land: ready") or line.endswith(f"{PR[4]} · land: {ready.reason}")
    assert _task_line(out, "demo-t05").endswith(f"{PR[5]} · land: {waits.reason}")
    assert _task_line(out, "demo-t06").endswith(PR[6])   # no record: the line is as today's
    assert _task_line(out, "demo-t07").endswith(PR[7])   # a record for another head is not current


# ----------------------------------------------------------------- factory show

def test_show_prints_the_land_record(home, land_repo, capsys):
    """factory show TASK_ID prints a `## land` section after the task's fields and before its
    runs — the record's state, reason, next step, since, blocks, counts, the board that wrote it
    and checked_at — for a task with a current record only."""
    checked, since = _now(-60), _now(-7200)
    you = dataclasses.replace(
        _record("demo-t01", H1, "you", "review", pr_url=PR[1], blocks=("demo-t02",), logins="alice"),
        checked_at=checked, since=since,
        counts=handoff.Counts(holds=("demo-t09",), fixes=2, no_verdict={}, refused="flaky tests"))
    stale = _record("demo-t03", "e" * 40, "you", "risk_high", pr_url=PR[3])
    db = _open_prs(home, [("demo-t01", "pr_open", PR[1], H1),
                          ("demo-t02", "queued", None, None),
                          ("demo-t03", "pr_open", PR[3], H3)])
    run = db.start_run("demo-t01", "build", 1)
    db.finish_run(run, "success", "the gates passed")
    _cache(db, tasks=[("demo-t01", you), ("demo-t03", stale)],
           instances=[("devbox", _instance("devbox", "devbox"))])
    db.close()

    assert main(["show", "demo-t01"]) == 0
    out = capsys.readouterr().out
    assert re.search(r"^## land$", out, re.M)
    assert out.index(f"- pr_url: {PR[1]}") < out.index("## land")    # after the task's fields
    section = out[out.index("## land"):out.index("## build #1 —")]   # and before its runs
    assert re.search(r"state[^\n]*\byou\b|^\s*you\b", section, re.M)
    assert you.reason in section and you.next_step in section
    assert "demo-t02" in section                              # blocks
    assert "demo-t09" in section and "devbox" in section      # counts, the board that wrote it
    assert "flaky tests" in section or "refused" in section
    assert since[11:16] in section or re.search(r"\b2h", section)    # since, as land records it
    assert checked[11:16] in section and checked[:10] in section     # checked_at

    assert main(["show", "demo-t02"]) == 0
    assert "## land" not in capsys.readouterr().out     # a task without a record
    assert main(["show", "demo-t03"]) == 0
    assert "## land" not in capsys.readouterr().out     # a record for another head is not current


# ----------------------------------------------------------------- factory status --json

def test_json_rows_carry_the_land_record(home, land_repo, capsys):
    """factory status --json adds a `land` object holding the record's fields to each row with a
    current record; rows without one have no `land` key."""
    you = _record("demo-t01", H1, "you", "review", pr_url=PR[1], blocks=("demo-t02",), logins="alice")
    stale = _record("demo-t03", "e" * 40, "you", "risk_high", pr_url=PR[3])
    db = _open_prs(home, [("demo-t01", "pr_open", PR[1], H1),
                          ("demo-t02", "queued", None, None),
                          ("demo-t03", "pr_open", PR[3], H3)])
    _cache(db, tasks=[("demo-t01", you), ("demo-t03", stale)],
           instances=[("devbox", _instance("devbox", "devbox"))])
    db.close()

    assert main(["status", "--json"]) == 0
    rows = {r["id"]: r for r in json.loads(capsys.readouterr().out)}
    assert set(rows) == {"demo-t01", "demo-t02", "demo-t03"}
    land = rows["demo-t01"]["land"]
    assert land["task_id"] == "demo-t01" and land["head"] == H1 and land["state"] == "you"
    assert land["code"] == you.code and land["reason"] == you.reason
    assert land["next_step"] == you.next_step and land["board"] == you.board
    assert land["blocks"] == ["demo-t02"]
    assert "land" not in rows["demo-t02"]          # a task with no record at all
    assert "land" not in rows["demo-t03"]          # a record for another head is not current


# ----------------------------------------------------------------- without land: configured

def test_status_without_land_is_unchanged(home, repo, monkeypatch, capsys):
    """Without land: configured, status, show and --json stay exactly today's output, even when
    the board's cache already holds records that would be current."""
    you = _record("demo-t01", H1, "you", "protected_path", pr_url=PR[1],
                  path=".github/workflows/ci.yml")
    db = _open_prs(home, [("demo-t01", "pr_open", PR[1], H1), ("demo-t02", "queued", None, None)])
    _cache(db, tasks=[("demo-t01", you)], instances=[("devbox", _instance("devbox", "devbox"))])
    db.close()

    db = open_db(home)
    snapshot, _ = landstate.cached(db)
    record = snapshot.tasks["demo-t01"]
    assert (record.state, record.head) == ("you", H1)
    assert landstate.current(db, snapshot) == {"demo-t01": record}   # the fixture: a current record
    db.close()
    monkeypatch.chdir(repo)                              # a project without land: configured

    assert main(["status"]) == 0
    out = capsys.readouterr().out
    assert "land on " not in out and "no land has shared" not in out
    assert "needs you:" not in out and "NEEDS YOU" not in out and "devbox" not in out
    assert _task_line(out, "demo-t01").endswith(PR[1])   # the PR line is as today's

    assert main(["show", "demo-t01"]) == 0
    out = capsys.readouterr().out
    assert "## land" not in out and you.reason not in out

    assert main(["status", "--json"]) == 0
    assert all("land" not in r for r in json.loads(capsys.readouterr().out))


# ----------------------------------------------------------------- the fixtures, outside pytest

def _fixture_check() -> None:
    """Run outside pytest: prove the two fixtures these tests lean on — records pushed to a bare
    origin that a fetch reads back, and a snapshot cached where a board reads it — work as
    written, on today's code."""
    import tempfile
    from conftest import GIT_ENV, plan_text
    from factory.contracts import parse_text
    tmp = Path(tempfile.mkdtemp())

    def git(*args, cwd, stdin=None):
        p = subprocess.run(["git", *args], cwd=cwd, input=stdin, capture_output=True, text=True,
                           check=True, env={**os.environ, **GIT_ENV})
        return p.stdout.strip()

    origin, repo = tmp / "origin", tmp / "repo"
    git("init", "--bare", str(origin), cwd=tmp)
    git("init", str(repo), cwd=tmp)
    git("remote", "add", "origin", str(origin), cwd=repo)
    devbox = _instance("devbox", "devbox")
    you = _record("demo-t01", H1, "you", "protected_path", pr_url=PR[1],
                  path=".github/workflows/ci.yml")
    for ref, record in ((f"{landstate.BOARD_PREFIX}devbox", devbox),
                        (f"{landstate.TASK_PREFIX}demo-t01", you)):
        blob = git("hash-object", "-w", "--stdin", cwd=repo, stdin=handoff.to_json(record))
        tree = git("mktree", cwd=repo, stdin=f"100644 blob {blob}\trecord.json\n")
        commit = git("commit-tree", tree, "-m", "record", cwd=repo)
        git("push", "-q", "origin", f"+{commit}:{ref}", cwd=repo)

    fetched = landstate.fetch(repo)
    assert list(fetched.instances) == ["devbox"]
    assert fetched.tasks["demo-t01"].reason == you.reason

    board = tmp / "home"
    db = open_db(board)
    tasks = parse_text(plan_text(_contract("demo-t01")), "docs/plans/demo/demo.md")
    db.sync({t.id: t for t in tasks})
    db.update("demo-t01", status="pr_open", pr_url=PR[1], candidate_sha=H1)
    landstate.cache(db, fetched, _now(-45))
    db.close()

    db = open_db(board)
    snapshot, fetched_at = landstate.cached(db)
    assert list(snapshot.instances) == ["devbox"] and fetched_at is not None
    assert landstate.current(db, snapshot) == {"demo-t01": snapshot.tasks["demo-t01"]}
    db.close()
    print("fixture check ok: fetch read the pushed records; the cache round-trips; current keeps them")
