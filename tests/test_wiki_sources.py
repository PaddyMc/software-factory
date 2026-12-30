"""The knowledge crew's task sources (wiki-t04): the brief a merged task's ingest is given, the
ingests the board still owes the wiki when `factory wiki ingest` names no source, and
`factory wiki status`."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from conftest import FAKE_GH, git
from fake_model import AIMessage, call
from factory import agents, contracts
from factory.cli import main
from factory.db import open_db

from test_wiki_ingest import (BASE_ENTRY, PAGES, SCHEMA, TODAY, WIKI, Crew, Ingesting,
                              _crew_model, _events, _page, _runs, _write, _commit)

PLAN = "docs/plans/crew.md"
PR_URL = "https://github.test/pr/3"

# The plan the crew's board reads its task contracts from. Every task a test puts on the board has
# its contract here, with a goal no other task shares, so an ingester's script can be keyed by the
# goal of the brief it answers. The board holds every task of the plan as queued until a test
# promotes it.
GOALS = {
    "alpha-t01": "Add the alpha module that greets in one language",
    "alpha-t02": "Add the bravo module that counts greetings",
    "alpha-t03": "Add the charlie module that logs greetings",
    "beta-t01": "Add the beta module that reads greetings",
    "gamma-t01": "Add the gamma module that saves greetings",
    "delta-t01": "Add the delta module that sends greetings",
    "epsilon-t01": "Add the epsilon module that mutes greetings",
    "omega-t01": "Add the omega module that replays greetings",
}
PLAN_TEXT = ("# The crew's plan\n\n```yaml\n" + "".join(f"""- id: {tid}
  goal: {goal}
  spec_refs: []
  depends_on: []
  non_goals:
  - Do not change the wiki schema
  acceptance:
  - the {tid} page names the module
  - the module greets in one language
  verification:
  - uv run pytest -q tests/test_{tid}.py
  risk: low
""" for tid, goal in GOALS.items()) + "```\n")

# The change the crew's merged tasks made, and the marker its patch carries.
CHANGE = {"src/thing.py": "thing = 2\n", "src/new.py": "NEW = 'new-module-mark'\n"}
PATCH_MARK = "new-module-mark"
# A change whose patch runs past the patch cap, with a marker at each end of it.
BIG_PATCH = "PATCH-HEAD-MARK\n" + ("filler line the patch cap leaves out\n" * 900) + "PATCH-TAIL-MARK\n"


@dataclass
class TaskCrew:
    """The crew's repository, the change its merged tasks made, and the board they live on."""

    crew: Crew
    first: str      # the sources, the plan and the wiki
    base: str       # the wiki's overview page: what a merged task's PR was built on
    tip: str       # the change itself, merged into main and pushed: what the wiki checks against
    log: str        # the log.md the crew starts from, whose entries no ingest may lose
    tasks: dict
    db: object
    home: Path

    def goal(self, tid: str) -> str:
        return self.tasks[tid].goal


def _build_task_crew(where: Path, home: Path, gh: Path, *, log: str = "",
                     change: dict[str, str] | None = None) -> TaskCrew:
    """Build the crew's repository and its board: a plan holding every task a test puts on the
    board, a wiki whose overview page the change makes stale (so the check reports one stale page),
    the change itself merged into main and pushed to the bare origin the standing branch grows
    from, and every plan task waiting on the board as queued."""
    repo, origin = where / "crew", where / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    _write(repo, "src/thing.py", "thing = 1\n")
    _write(repo, "src/other.py", "other = 1\n")
    _write(repo, ".factory/config.yaml", f"wiki: {WIKI}\n")
    _write(repo, PLAN, PLAN_TEXT)
    _write(repo, f"{WIKI}/SCHEMA.md", SCHEMA)
    _write(repo, f"{WIKI}/index.md", "# The repository wiki\n\n- [Overview](overview.md)\n")
    _write(repo, f"{WIKI}/log.md", BASE_ENTRY + log)
    first = _commit(repo, "the sources, the plan and the wiki")
    _write(repo, f"{WIKI}/overview.md",
           _page("Overview", "overview", ["src/thing.py"], first, "What this repository is.\n"))
    base = _commit(repo, "the wiki's overview page")
    for rel, text in (change if change is not None else CHANGE).items():
        _write(repo, rel, text)
    tip = _commit(repo, "the task's change, merged into main")
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-q", "-u", "origin", "main")
    tasks = {t.id: t for t in contracts.parse_text(PLAN_TEXT, PLAN)}
    db = open_db(home)
    for task in tasks.values():
        db.upsert_task(task)
    return TaskCrew(crew=Crew(repo=repo, origin=origin, gh=gh, base=tip), first=first, base=base,
                    tip=tip, log=BASE_ENTRY + log, tasks=tasks, db=db, home=home)


@pytest.fixture
def make_crew(tmp_path, home, fake_gh, monkeypatch) -> TaskCrew:
    """Build the crew on demand: a test names the log entries its wiki already holds and the change
    its merged tasks made, and gets the fake gh on PATH and the fake provider keyed."""
    def make(*, log: str = "", change: dict[str, str] | None = None) -> TaskCrew:
        monkeypatch.setenv("FAKE_API_KEY", "x")
        monkeypatch.setitem(agents.PROVIDER_KEYS, "fake", "FAKE_API_KEY")
        monkeypatch.setenv("OPENROUTER_API_KEY", "x")
        built = _build_task_crew(tmp_path, home, fake_gh, log=log, change=change)
        monkeypatch.chdir(built.crew.repo)
        return built

    return make


def _dt(at: str) -> dt.datetime:
    return dt.datetime.fromisoformat(at)


def _put_task(crew: TaskCrew, tid: str, *, status: str = "merged", at: str = "2026-11-02 09:00:00",
              note: str | None = None) -> None:
    """Leave a task on the board as the pipeline would have: marked with the status the test names,
    holding the change the crew's repository already merged, and stamped when the board marked it."""
    crew.db.update(tid, status=status, base_sha=crew.base, candidate_sha=crew.tip, pr_url=PR_URL,
                   branch=f"task/{tid}")
    if note is not None:
        crew.db.update(tid, note=note)
    with crew.db.conn:
        crew.db.conn.execute("UPDATE tasks SET updated_at = ? WHERE id = ?", (_dt(at), tid))


def _run(crew: TaskCrew, tid: str, role: str, attempt: int, outcome: str, at: str,
         report: str = "", *, step: str = "default", refused: int = 0) -> int:
    """A run on the board, started at `at` and left with its outcome, so the brief can tell the runs
    apart and order them newest first."""
    run = crew.db.start_run(tid, role, attempt, model="fake:one", flow="default", step=step)
    with crew.db.conn:
        crew.db.conn.execute("UPDATE runs SET started_at = ? WHERE id = ?", (_dt(at), run))
    crew.db.finish_run(run, outcome, report)
    with crew.db.conn:
        crew.db.conn.execute("UPDATE runs SET ended_at = ?, refused = ?, cost_usd = ? WHERE id = ?",
                             (_dt(at) + dt.timedelta(minutes=2), refused, 0.02, run))
    return run


def _wiki_run(crew: TaskCrew, source: str, outcome: str, at: str, *, cost: float | None = 0.011) -> None:
    """A wiki run the crew already recorded, so `factory wiki status` has runs to report."""
    run = crew.db.start_wiki_run("ingest", source, "factory-wiki")
    crew.db.update_wiki_run(run, started_at=_dt(at), ended_at=_dt(at) + dt.timedelta(minutes=3),
                            outcome=outcome, attempts=1, report="Filed the page.", steps=6,
                            tokens_in=1000, tokens_out=500, cost_usd=cost)


def _gate_table(detail: str) -> str:
    """A verify run's gate table, in the shape `stats` reads: one FAIL row, the row the brief keeps,
    and a PASS row it must leave out."""
    return ("| Gate | Result | Detail |\n|---|---|---|\n"
            f"| unit_tests | FAIL | {detail} |\n"
            "| session_log | PASS | the entry is there |\n")


def _wiki_scripts(crew: TaskCrew, sources: list[str]) -> dict[str, list]:
    """One INGESTER script per source, keyed by what its message names: a path source by its path, a
    task source by the goal of the contract its brief carries. Each script files a page grounded in
    its source and verified at the base's tip, links it from the index, and appends the day's log
    entry, keeping every page and entry the ingests before it filed."""
    pages, entries, scripts = [], [], {}
    for source in sources:
        if source.startswith("task:"):
            tid = source[5:]
            page, title, kind, key = f"modules/{tid}.md", tid, "module", crew.goal(tid)
        else:
            page, title, kind, key = *PAGES[source], source
        index = ["# The repository wiki", "", "- [Overview](overview.md)"]
        index += [f"- [{t}]({p})" for p, t in pages] + [f"- [{title}]({page})"]
        log = crew.log + "".join(f"## [{TODAY}] ingest | {s}\n" for s in entries + [source])
        scripts[key] = [call("read_file", path=f"{WIKI}/index.md"),
                        call("write_file", path=f"{WIKI}/{page}",
                             content=_page(title, kind, [source], crew.tip,
                                           f"The {title} module. See [the overview](../overview.md).\n")),
                        call("write_file", path=f"{WIKI}/index.md", content="\n".join(index) + "\n"),
                        call("write_file", path=f"{WIKI}/log.md", content=log),
                        AIMessage(f"Filed {WIKI}/{page} from {source}.")]
        pages.append((page, title))
        entries.append(source)
    return scripts


def _ingest(monkeypatch, scripts: dict[str, list], *args: str) -> int:
    """Run `factory wiki ingest` with the ingester scripted for each source."""
    _crew_model(monkeypatch, scripts)
    return main(["wiki", "ingest", "--model", "fake:ingester", *args])


def _briefs(events: list[dict]) -> list[str]:
    """Every message the ingester was given, in run order: the brief of each task source."""
    briefs = []
    ingester = False
    for event in events:
        if event.get("type") == "system":
            ingester = str(event.get("content", "")).startswith("You are the INGESTER")
        elif event.get("type") == "human" and ingester:
            briefs.append(str(event["content"]))
    return briefs


def _transcripts(home: Path) -> list[Path]:
    directory = home / "transcripts" / "wiki"
    return sorted(p for p in directory.iterdir() if p.is_file()) if directory.is_dir() else []


def _order(text: str, *markers: str) -> None:
    """Every marker is in `text`, in the order named."""
    at = [text.index(marker) for marker in markers]
    assert at == sorted(at), [m for i, m in enumerate(markers[1:], 1) if at[i] < at[i - 1]]


def _printed(capsys) -> str:
    shown = capsys.readouterr()
    return shown.out + shown.err


# The markers of the board's signals, one per item the brief holds.
GOAL = GOALS["alpha-t01"]
NON_GOAL = "Do not change the wiki schema"
ACCEPTANCE = "the alpha-t01 page names the module"
HUMAN_REVIEW_NEW = "HUMAN-REVIEW-NEW: the landing needs a shorter title"
HUMAN_REVIEW_OLD = "HUMAN-REVIEW-OLD: the flag name is vague"
HUMAN_EDIT = "HUMAN-EDIT: the imports were fixed by hand"
REVIEW_CHANGES_NEW = "REVIEW-CHANGES-NEW: the docs page is thin"
REVIEW_CHANGES_OLD = "REVIEW-CHANGES-OLD: the name is vague"
GATE_FAIL_NEW = "GATE-FAIL-NEW: the session log entry is missing"
GATE_FAIL_OLD = "GATE-FAIL-OLD: the e2e test was not run"
GATE_PASS = "GATE-PASS-ROW"
NOTE = "FAILURE-NOTE: the PR still holds 1234, whose CI fails (e2e_tests)."
VERIFIER = "VERIFIER-REPORT-LAST: the PR is ready to merge"
VERIFIER_FIRST = "VERIFIER-REPORT-FIRST: what this PR does"
REVIEW_APPROVE = "REVIEW-APPROVE: looks good now"
MERGE_AS_BUILT = "MERGE-AS-BUILT: merged without edits"
NO_TABLE = "NOT-A-GATE-TABLE: the job failed without a table"


def _brief_board(crew: TaskCrew, tid: str = "alpha-t01") -> None:
    """The board a merged task leaves behind: one run of every kind of signal the brief must carry,
    recorded oldest first, with the runs that must stay out of the brief between them."""
    _put_task(crew, tid, note=NOTE)
    _run(crew, tid, "build", 1, "committed (step limit)", "2026-11-02 09:10:00", step="build")
    _run(crew, tid, "review", 1, "CHANGES", "2026-11-02 09:20:00", REVIEW_CHANGES_OLD, step="review")
    _run(crew, tid, "verify", 1, "fail", "2026-11-02 09:30:00", _gate_table(GATE_FAIL_OLD), step="gates")
    _run(crew, tid, "build", 2, "committed", "2026-11-02 09:40:00", step="build", refused=3)
    _run(crew, tid, "verify", 2, "fail", "2026-11-02 09:50:00", f"{NO_TABLE}\n", step="gates")
    _run(crew, tid, "review", 2, "CHANGES", "2026-11-02 10:00:00", REVIEW_CHANGES_NEW, step="review")
    _run(crew, tid, "review", 2, "APPROVE", "2026-11-02 10:05:00", REVIEW_APPROVE, step="review")
    _run(crew, tid, "verify", 3, "fail", "2026-11-02 10:10:00", _gate_table(GATE_FAIL_NEW), step="gates")
    _run(crew, tid, "human_review", 0, "changes_requested", "2026-11-02 10:15:00",
         HUMAN_REVIEW_OLD, step="human_review")
    _run(crew, tid, "verify", 3, "report", "2026-11-02 10:20:00", VERIFIER_FIRST, step="verify")
    _run(crew, tid, "merge", 0, "as_built", "2026-11-02 10:25:00", MERGE_AS_BUILT, step="merge")
    _run(crew, tid, "human_review", 0, "changes_requested", "2026-11-02 10:30:00",
         HUMAN_REVIEW_NEW, step="human_review")
    _run(crew, tid, "merge", 0, "edited", "2026-11-02 10:35:00", HUMAN_EDIT, step="merge")
    _run(crew, tid, "verify", 3, "report", "2026-11-02 10:40:00", VERIFIER, step="verify")


def test_a_task_brief_has_the_contract_change_and_feedback_humans_first(make_crew, monkeypatch):
    crew = make_crew()
    _brief_board(crew)
    assert _ingest(monkeypatch, _wiki_scripts(crew, ["task:alpha-t01"]), "task:alpha-t01") == 0

    briefs = _briefs(_events(crew.home))
    assert briefs, "the ingester was never given the task's brief"
    brief = briefs[0]
    # The contract, with the plan file and the PR, then the change.
    for held in (GOAL, NON_GOAL, ACCEPTANCE, PLAN, PR_URL):
        assert held in brief, held
    assert "src/thing.py" in brief and "src/new.py" in brief      # the change's --stat
    assert PATCH_MARK in brief                                      # and the patch itself
    # The feedback: humans first, newest first within each kind, and the verifier report last.
    _order(brief, GOAL, "src/thing.py", HUMAN_REVIEW_NEW, HUMAN_REVIEW_OLD, HUMAN_EDIT,
           REVIEW_CHANGES_NEW, REVIEW_CHANGES_OLD, GATE_FAIL_NEW, GATE_FAIL_OLD, NOTE, VERIFIER)
    # What the brief must leave out: approvals, a merge without edits, the pass row of a gate table,
    # a failed run without a table, and every verifier report but the last.
    for left_out in (REVIEW_APPROVE, MERGE_AS_BUILT, GATE_PASS, NO_TABLE, VERIFIER_FIRST):
        assert left_out not in brief, left_out
    # A stop at the step limit and refused tool calls are signals the brief carries too.
    assert re.search(r"step[\s-]*limit", brief, re.I), "the step-limit stop is missing from the brief"
    assert re.search(r"refus", brief, re.I), "the refused tool calls are missing from the brief"

    # The ingest itself: one run, one log entry under the task's heading, one page grounded in the
    # task, and the standing PR for it.
    assert [(r["source"], r["outcome"]) for r in _runs(crew.home)] == [("task:alpha-t01", "committed")]
    crew.crew.fetch()
    assert crew.crew.at("origin/factory-wiki", f"{WIKI}/log.md") == \
        crew.log + f"## [{TODAY}] ingest | task:alpha-t01\n"
    page = crew.crew.at("origin/factory-wiki", f"{WIKI}/modules/alpha-t01.md")
    assert "sources: [task:alpha-t01]" in page and f"verified: {crew.tip}" in page
    assert list(crew.crew.prs()) == ["factory-wiki"]


def test_the_task_brief_is_capped_and_says_what_it_left_out(make_crew, monkeypatch):
    # A change whose patch runs past the patch cap, and a board whose feedback runs past the brief
    # cap, with a marker at each end of every item, so an item cut in half shows up as a half.
    crew = make_crew(change={"src/thing.py": "thing = 2\n", "src/big.py": BIG_PATCH})
    _put_task(crew, "alpha-t01", note=NOTE)
    pairs = []
    for i in range(1, 9):                      # human review briefs, oldest first
        head, tail = f"HR-{i:02d}-HEAD-MARK", f"HR-{i:02d}-TAIL-MARK"
        pairs.append((head, tail))
        _run(crew, "alpha-t01", "human_review", 0, "changes_requested", f"2026-11-02 0{i}:00:00",
             f"{head}\n" + ("the human asked for a clearer name.\n" * 110) + f"{tail}\n",
             step="human_review")
    _run(crew, "alpha-t01", "merge", 0, "edited", "2026-11-02 10:00:00", HUMAN_EDIT, step="merge")
    for i in range(1, 6):                       # reviewer findings
        head, tail = f"REVIEW-{i}-HEAD-MARK", f"REVIEW-{i}-TAIL-MARK"
        pairs.append((head, tail))
        _run(crew, "alpha-t01", "review", i, "CHANGES", f"2026-11-02 1{i}:00:00",
             f"{head}\n" + ("the reviewer wants a clearer name in the module.\n" * 60) + f"{tail}\n",
             step="review")
    for i in range(1, 9):                       # the FAIL rows of failed verify runs
        head, tail = f"GATE-{i}-HEAD-MARK", f"GATE-{i}-TAIL-MARK"
        pairs.append((head, tail))
        _run(crew, "alpha-t01", "verify", i, "fail", f"2026-11-02 {10 + i}:00:00",
             _gate_table(f"{head} the row the brief keeps {tail}"), step="gates")
    _run(crew, "alpha-t01", "build", 1, "committed (step limit)", "2026-11-02 20:00:00", step="build")
    _run(crew, "alpha-t01", "verify", 1, "report", "2026-11-02 21:00:00", VERIFIER, step="verify")

    assert _ingest(monkeypatch, _wiki_scripts(crew, ["task:alpha-t01"]), "task:alpha-t01") == 0
    brief = _briefs(_events(crew.home))[0]
    assert len(brief) <= 60_000, len(brief)
    assert len(brief) >= 45_000, len(brief)     # the cap trims whole items; it clears no section
    # The earliest items are kept, and the last one is the first to be left out.
    assert GOAL in brief and "src/big.py" in brief
    assert VERIFIER not in brief
    # The patch has a cap of its own: the start of the change is in, the end of it is out.
    assert "PATCH-HEAD-MARK" in brief and "PATCH-TAIL-MARK" not in brief
    # Whole items only: every marker of an item is in the brief, or none of it is.
    for head, tail in pairs:
        assert (head in brief) == (tail in brief), f"{head} was cut in half"
    # The newest human review survives whole, and a final line says how many items were left out.
    assert "HR-08-HEAD-MARK" in brief and "HR-08-TAIL-MARK" in brief
    last = [line for line in brief.strip().splitlines() if line.strip()][-1]
    counts = [int(n) for n in re.findall(r"\d+", last)]
    assert counts and counts[0] >= 1, last


def test_ingest_with_no_source_takes_merged_tasks_missing_from_the_log(make_crew, monkeypatch):
    # The wiki's log already names beta-t01, so the merged tasks it owes are the other five.
    crew = make_crew(log="## [2026-11-06] ingest | task:beta-t01\n")
    _put_task(crew, "beta-t01", at="2026-11-01 09:00:00")          # merged, and already logged
    _put_task(crew, "alpha-t02", at="2026-11-06 09:00:00")         # the oldest merge run
    _put_task(crew, "alpha-t01", at="2026-11-05 09:00:00")
    _put_task(crew, "alpha-t03", at="2026-11-04 09:00:00")
    _put_task(crew, "gamma-t01", at="2026-11-07 09:00:00")         # no merge run: by updated_at
    _put_task(crew, "omega-t01", at="2026-11-08 09:00:00")
    for tid, at in (("alpha-t02", "2026-11-02 09:00:00"), ("alpha-t01", "2026-11-03 09:00:00"),
                    ("alpha-t03", "2026-11-04 09:00:00"), ("beta-t01", "2026-11-01 09:00:00")):
        _run(crew, tid, "merge", 0, "as_built", at, "Merged as built.", step="merge")
    # delta-t01 stays queued, so no ingest is owed for it.

    assert _ingest(monkeypatch, _wiki_scripts(crew, ["task:alpha-t02", "task:alpha-t01"]),
                   "--limit", "2") == 0
    assert [(r["source"], r["outcome"]) for r in _runs(crew.home)] == [
        ("task:alpha-t02", "committed"), ("task:alpha-t01", "committed")]

    # The standing PR is open now, so the log the pending set is read from is the standing branch's.
    order = ["alpha-t02", "alpha-t01", "alpha-t03", "gamma-t01", "omega-t01"]
    scripts = _wiki_scripts(crew, [f"task:{t}" for t in order])
    assert _ingest(monkeypatch, scripts) == 0
    assert [(r["source"], r["outcome"]) for r in _runs(crew.home)] == [
        (f"task:{t}", "committed") for t in order]
    crew.crew.fetch()
    assert crew.crew.at("origin/factory-wiki", f"{WIKI}/log.md") == \
        crew.log + "".join(f"## [{TODAY}] ingest | task:{t}\n" for t in order)
    assert len(crew.crew.prs()) == 1


def test_ingesting_an_unmerged_task_is_refused(make_crew, monkeypatch, capsys):
    crew = make_crew()
    _put_task(crew, "delta-t01", status="pr_open")
    assert _ingest(monkeypatch, {}, "task:delta-t01") != 0
    shown = _printed(capsys)
    assert "delta-t01" in shown, shown
    assert re.search(r"merge", shown, re.I), "the refusal must say the task is not merged"
    assert _ingest(monkeypatch, {}, "task:zeta-t01") != 0        # a task no board holds at all
    assert "zeta-t01" in _printed(capsys)
    assert _runs(crew.home) == []
    assert _transcripts(crew.home) == []
    assert crew.crew.prs() == {} and not crew.crew.calls()


def test_nothing_pending_runs_no_agent(make_crew, monkeypatch, capsys):
    crew = make_crew(log="## [2026-11-06] ingest | task:beta-t01\n")
    _put_task(crew, "beta-t01")                 # merged, and the wiki's log already names it

    def forbidden(spec):
        raise AssertionError("no agent may run when nothing is pending")

    monkeypatch.setattr(agents, "build_model", forbidden)   # build_model is only called in a run
    assert main(["wiki", "ingest", "--model", "fake:ingester"]) == 0
    assert "nothing to ingest" in _printed(capsys)
    assert _runs(crew.home) == []
    assert _transcripts(crew.home) == []
    assert crew.crew.prs() == {} and not crew.crew.calls()


def test_wiki_status_shows_the_standing_pr_pending_tasks_and_runs(make_crew, capsys):
    # The standing branch holds the crew's wiki: it already ingested beta-t01, the base didn't.
    crew = make_crew()
    _put_task(crew, "alpha-t01")
    _put_task(crew, "beta-t01")
    git(crew.crew.repo, "checkout", "-q", "-b", "factory-wiki")
    _write(crew.crew.repo, f"{WIKI}/log.md", crew.log + "## [2026-11-06] ingest | task:beta-t01\n")
    standing = _commit(crew.crew.repo, "wiki: ingest task:beta-t01")
    git(crew.crew.repo, "push", "-q", "origin", "factory-wiki")
    git(crew.crew.repo, "checkout", "-q", "main")
    for i in range(1, 13):                       # twelve runs: the report keeps the last ten
        _wiki_run(crew, f"src/r{i:02d}.py", "committed" if i == 12 else "no_change",
                  f"2026-11-{i:02d} 10:00:00", cost=0.1234 if i == 12 else 0.011)
    url = "https://github.test/pr/77"

    # No PR is open, so the log read is the base's, which names no task: both are owed an ingest.
    assert main(["wiki", "status"]) == 0
    shown = _printed(capsys)
    assert url not in shown
    assert "alpha-t01" in shown and "beta-t01" in shown and "delta-t01" not in shown
    assert "src/r01.py" not in shown and "src/r02.py" not in shown
    assert "src/r03.py" in shown and "src/r12.py" in shown
    assert re.search(r"stale[^\n]*\b1\b|\b1\b[^\n]*stale", shown, re.I), "the stale page count"

    # With the PR open, the log read is the standing branch's, which already names beta-t01.
    state = json.loads(crew.crew.gh.read_text()) if crew.crew.gh.exists() else {"calls": []}
    state.setdefault("prs", {})["factory-wiki"] = {
        "url": url, "state": "OPEN", "base": "main", "title": "factory wiki", "body": "",
        "headRefOid": standing}
    crew.crew.gh.write_text(json.dumps(state))
    assert main(["wiki", "status"]) == 0
    shown = _printed(capsys)
    assert url in shown
    assert "alpha-t01" in shown and "beta-t01" not in shown
    assert "committed" in shown and "0.12" in shown    # the newest run's outcome and its cost


def test_path_and_task_sources_can_be_mixed_in_one_command(make_crew, monkeypatch):
    crew = make_crew()
    _put_task(crew, "alpha-t01")
    sources = ["src/other.py", "task:alpha-t01"]
    assert _ingest(monkeypatch, _wiki_scripts(crew, sources), *sources) == 0
    assert [(r["source"], r["outcome"]) for r in _runs(crew.home)] == [
        ("src/other.py", "committed"), ("task:alpha-t01", "committed")]
    briefs = _briefs(_events(crew.home))
    assert len(briefs) == 2
    assert "src/other.py" in briefs[0] and crew.tip in briefs[0] and GOAL not in briefs[0]
    assert GOAL in briefs[1] and "src/other.py" not in briefs[1]
    crew.crew.fetch()
    assert crew.crew.at("origin/factory-wiki", f"{WIKI}/log.md") == crew.log + (
        f"## [{TODAY}] ingest | src/other.py\n## [{TODAY}] ingest | task:alpha-t01\n")
    assert len(crew.crew.prs()) == 1


def _self_check() -> None:
    """Check this module's fixture on its own, without the wiki-t04 feature: the crew's repository
    is a wiki `factory wiki check` accepts with one stale page, the change is where the tests say it
    is, the board holds the rows the tests write, and the crew can ingest a path source from that
    repository (wiki-t03 behaviour) with the scripted model."""
    import contextlib
    import io
    import tempfile

    where, home = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp()) / "factory-home"
    gh = where / "bin" / "gh-state.json"
    gh.parent.mkdir(parents=True)
    home.mkdir(parents=True)
    os.environ.update(FACTORY_HOME=str(home), FAKE_API_KEY="x", OPENROUTER_API_KEY="x",
                      PATH=f"{gh.parent}{os.pathsep}{os.environ['PATH']}",
                      GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                      GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    (gh.parent / "gh").write_text(FAKE_GH)
    (gh.parent / "gh").chmod(0o755)
    agents.PROVIDER_KEYS["fake"] = "FAKE_API_KEY"
    crew = _build_task_crew(where, home, gh, log="## [2026-11-06] ingest | task:beta-t01\n")

    os.chdir(crew.crew.repo)
    with contextlib.redirect_stdout(io.StringIO()) as seen:
        assert main(["wiki", "check"]) == 0
    assert "stale: docs/wiki/overview.md" in seen.getvalue(), seen.getvalue()
    assert "error:" not in seen.getvalue(), seen.getvalue()
    assert git(crew.crew.repo, "show", f"{crew.tip}:{PLAN}") == PLAN_TEXT.strip()
    stat = git(crew.crew.repo, "diff", "--stat", crew.base, crew.tip)
    assert "src/thing.py" in stat and "src/new.py" in stat, stat
    assert PATCH_MARK in git(crew.crew.repo, "diff", crew.base, crew.tip)

    other = Path(tempfile.mkdtemp())
    big = _build_task_crew(other, other / "factory-home", gh, change={"src/thing.py": "thing = 2\n",
                                                                     "src/big.py": BIG_PATCH})
    patch = git(big.crew.repo, "diff", big.base, big.tip)
    assert len(patch) > 30_000, len(patch)        # past the patch cap, with a marker at each end
    assert "PATCH-HEAD-MARK" in patch and "PATCH-TAIL-MARK" in patch

    row = crew.db.task("alpha-t01")
    assert row["status"] == "queued" and row["plan"] == PLAN
    assert crew.db.contract("alpha-t01").goal == GOAL
    _brief_board(crew)
    row = crew.db.task("alpha-t01")
    assert (row["status"], row["base_sha"], row["candidate_sha"], row["pr_url"], row["note"]) == \
        ("merged", crew.base, crew.tip, PR_URL, NOTE)
    runs = crew.db.runs("alpha-t01")
    assert [r["outcome"] for r in runs if r["role"] == "human_review"] == \
        ["changes_requested", "changes_requested"]
    assert [(r["outcome"], r["refused"]) for r in runs if r["role"] == "build"] == \
        [("committed (step limit)", 0), ("committed", 3)]
    assert [r["outcome"] for r in runs if r["role"] == "merge"] == ["as_built", "edited"]
    assert len([r for r in runs if r["role"] == "verify" and r["outcome"] == "fail"]) == 3
    assert all(r["started_at"] < r["ended_at"] for r in runs)

    # A path source ingests from that repository with the scripted model (wiki-t03 behaviour), so
    # the scripts this module writes — the page, the index, the log — pass the wiki's check.
    plays = {"_scripts": list(_wiki_scripts(crew, ["src/other.py"]).items()), "_calls": []}
    agents.build_model = lambda spec: Ingesting(plays=plays)
    with contextlib.redirect_stdout(io.StringIO()):
        assert main(["wiki", "ingest", "--model", "fake:ingester", "src/other.py"]) == 0
    crew.crew.fetch()
    assert crew.crew.at("origin/factory-wiki", f"{WIKI}/log.md") == \
        crew.log + f"## [{TODAY}] ingest | src/other.py\n"
    assert list(crew.crew.prs()) == ["factory-wiki"]
    print("wiki-t04 fixture check: ok")
