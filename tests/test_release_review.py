"""The end-to-end test of the release review (docs/plans/release-review.md#the-end-to-end-test).

The `release review` commit status makes the human promotion review enforceable: `factory promote`
sets it on the trunk's head — success, failure, error or pending — and `factory land` ignores it when
it judges whether the trunk is green, so a landing moves the trunk even while the release is held.
This is that story, whole: a plan of two tasks through the real entry points — `factory sync`,
`factory run <plan>`, `factory land`, `factory promote` and `factory status` — against a real origin
with real git (which merges for real), the acceptance `gh` double (which posts the statuses for
real, newest first), and scripted models for every role, the lander and the releaser included: the
lander reviews a real diff with the real prompt, so its script decides each head, and the releaser's
its verdict — held first, promoted after the fix lands.

One seam: each task of `factory run <plan>` runs in this process rather than a child, so the
scripted models play every role (a real child process would import the factory and call a real
model).
"""

from __future__ import annotations

import datetime as dt
import json
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, SystemMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from conftest import git, plan_text
from fake_model import ScriptedModel, call
from test_promote import (_github, _release_report, _release_reviews, _section_lines,
                         _status_posts)

from factory import agents, scheduler
from factory.cli import main
from factory.db import open_db

TRUNK = "dev"                     # the configured trunk: what factory land merges into
RELEASE = "main"                  # land.release: what a promotion PR targets
MODEL = "fake:lifecycle"          # every role's --model, which the fixture's model stands in for
SANDBOX = [] if shutil.which("bwrap") else ["--no-sandbox"]
TODAY = dt.date.today().isoformat()
TASKS = ("demo-t01", "demo-t02")
GREEN = [{"__typename": "CheckRun", "workflowName": "factory", "name": "tests",
          "status": "COMPLETED", "conclusion": "SUCCESS"}]

# The releaser's two reviews, in the report shape the release prompt asks for: release notes, then
# findings as `file:line: problem (task ids) [severity]`, then a VERDICT line. The first head is
# held by one major finding — one blocking finding — and the second is promoted, notes and all.
HOLD_NOTES = ("- `demo-t01` lands its module on its own.",)
HOLD_FINDING = "src/demo-t01.txt:1: the module ships unreviewed as a whole (demo-t01) [major]"
PROMOTE_NOTES = ("- `demo-t01` and `demo-t02` land their modules, one release together.",)
PROMOTE_FINDING = "src/demo-t02.txt:1: the two modules read together fine (demo-t01) [minor]"
HOLD_REPORT = _release_report(notes=HOLD_NOTES, findings=(HOLD_FINDING,), verdict="HOLD")
PROMOTE_REPORT = _release_report(notes=PROMOTE_NOTES, findings=(PROMOTE_FINDING,),
                                 verdict="PROMOTE")

REVIEW_CONFIG = f"""\
name: demo
session_log: docs/sessions
trunk: {TRUNK}
land:
  release: {RELEASE}
  require_checks: true
"""


def _contract(tid: str, goal: str) -> str:
    """One task contract, in the 8-key fenced YAML shape, whose builder writes src/<id>.txt."""
    return (f"- id: {tid}\n"
            f"  goal: \"{goal}\"\n"
            f"  spec_refs: []\n"
            f"  depends_on: []\n"
            f"  non_goals: []\n"
            f"  acceptance: [\"src/{tid}.txt carries the module\"]\n"
            f"  verification: [\"grep -q {tid} src/{tid}.txt\"]\n"
            f"  risk: low\n")


REVIEW_PLAN = (_contract("demo-t01", "Land the first module. The leftover sentence stays off the body.")
               + _contract("demo-t02", "Land the second module. The leftover sentence stays off the body."))


class ReleaseModel(ScriptedModel):
    """The scripted model playing every role, the lander included. Every role but the lander takes
    its script from the `plays` the fixture writes — the builder's per task, swapped by the plan-run
    launcher, the releaser's per review, swapped by the test — and the lander reviews a real diff
    with the real lander prompt, so its script is one verdict per land review, popped in order, with
    each reviewed head recorded in `plays['_landed']`."""

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        system = next(m.content for m in messages if isinstance(m, SystemMessage))
        if "You are the LANDER" not in system:
            return super()._generate(messages, stop, run_manager, **kwargs)
        brief = "\n".join(m.content for m in messages if not isinstance(m, AIMessage))
        head = re.search(r"\b[0-9a-f]{40}\b", brief).group(0)
        verdict = self.plays["_land"].pop(0) if self.plays.get("_land") else "MERGE"
        self.plays.setdefault("_landed", []).append((head, verdict))
        self.plays["_calls"].append(("LANDER", head))
        message = AIMessage(f"## Findings\n\n- [minor] The change matches its contract.\n\n"
                            f"VERDICT: {verdict}")
        return ChatResult(generations=[ChatGeneration(message=message)])


@pytest.fixture
def release_lifecycle(repo, home, fake_gh, monkeypatch):
    """A two-task plan on the dev trunk: a real origin that carries main and dev, a config with a
    land: block that demands green checks, the fake gh, and scripted models for every role, the
    lander and the releaser included, installed."""
    monkeypatch.chdir(repo)
    (repo / ".factory/config.yaml").write_text(REVIEW_CONFIG)
    (repo / "docs/plans/demo/demo.md").write_text(plan_text(REVIEW_PLAN))
    git(repo, "push", "-q", "origin", f"main:refs/heads/{TRUNK}")      # dev starts where main is
    fake_gh.write_text(json.dumps({"calls": [], "prs": {}, "commits": {}}))

    builders = {tid: [call("write_file", path=f"src/{tid}.txt", content=f"{tid}\n"),
                      call("write_file", path=f"docs/sessions/{TODAY}-{tid}.md",
                           content=f"# {tid}\n\nWhat changed, the files, the commands run.\n"),
                      AIMessage(f"Written src/{tid}.txt.\nRESULT: DONE")]
                for tid in TASKS}
    plays = {
        "_calls": [], "_land": ["MERGE", "MERGE"], "_landed": [],
        "PLANNER": [AIMessage("The plan holds: write the module each contract asks for.\nRESULT: DONE")],
        "TESTER": [], "SELECTOR": [],
        "BUILDER": builders["demo-t01"],
        "REVIEWER": [AIMessage("LGTM.\nVERDICT: APPROVE")] * 8,
        "VERIFIER": [AIMessage("RESULT: PASS\n- acceptance: PASS\n- verification: PASS\n- tests: PASS")] * 8,
        "RELEASER": [call("git_diff", stat=True), AIMessage(HOLD_REPORT)],
    }
    model = ReleaseModel(plays=plays)
    monkeypatch.setattr(agents, "build_model", lambda spec: model)
    monkeypatch.setitem(agents.PROVIDER_KEYS, "fake", "FAKE_API_KEY")
    monkeypatch.setenv("FAKE_API_KEY", "1")
    return SimpleNamespace(repo=repo, plays=plays, builders=builders)


@pytest.fixture
def plan_in_process(release_lifecycle, monkeypatch):
    """Run each task of `factory run <plan>` in this process, so the scripted models play every
    role, with the builder script that task's own contract calls for."""
    from factory import cli

    class Child:
        """A finished child run, as `factory run <plan>` polls it."""
        def __init__(self, code: int):
            self.returncode, self.stderr = code, ""
        def poll(self):
            return self.returncode

    def default_launch(root):
        def launch(task_id, args):
            release_lifecycle.plays["BUILDER"] = release_lifecycle.builders[task_id]
            return Child(cli.main(["run", task_id, "--quiet", *args]))
        return launch

    monkeypatch.setattr(scheduler, "default_launch", default_launch)


def _gh(repo: Path, *args: str) -> str:
    """Run the gh double, which keeps its state next to its own script."""
    return subprocess.run(["gh", *args], cwd=repo, capture_output=True, text=True,
                          check=True).stdout.strip()


def _tip(repo: Path, branch: str) -> str:
    """The bare origin's tip of `branch`, whatever the checkout's own refs say."""
    return git(repo, "ls-remote", git(repo, "remote", "get-url", "origin"),
               f"refs/heads/{branch}").split()[0]


def _ci_green(fake_gh: Path, repo: Path) -> None:
    """CI green on the trunk's head: a finished, passing check run. Added rather than replaced, so
    the statuses factory promote posts on that head stay for the trunk to read."""
    state = _github(fake_gh)
    commit = state.setdefault("commits", {}).setdefault(_tip(repo, TRUNK), {})
    commit["check_runs"] = [{"name": "tests", "status": "COMPLETED", "conclusion": "SUCCESS",
                             "detailsUrl": "", "started_at": "2026-11-30T09:00:00Z", "id": 1}]
    commit.setdefault("statuses", [])
    fake_gh.write_text(json.dumps(state))


def _sync_prs(fake_gh: Path, home: Path) -> None:
    """Every open PR as GitHub has it after a push: its head from the board, its base, green checks
    and its files — what the refresh and a lander's brief read."""
    state = _github(fake_gh)
    for row in open_db(home).tasks():
        pr = state["prs"].get(f"factory/{row['id']}")
        if pr is None or row["status"] not in ("pr_open", "changes_requested") or not row["candidate_sha"]:
            continue
        pr.update({"headRefName": f"factory/{row['id']}", "headRefOid": row["candidate_sha"],
                   "commits": [{"oid": row["candidate_sha"]}], "base": row["base_ref"],
                   "baseRefName": row["base_ref"], "mergeable": "MERGEABLE",
                   "statusCheckRollup": list(GREEN), "reviews": [], "comments": [],
                   "issue_comments": pr.get("issue_comments", []),
                   "files": [{"path": f"src/{row['id']}.txt"},
                             {"path": f"docs/sessions/{TODAY}-{row['id']}.md"}]})
    fake_gh.write_text(json.dumps(state))


def _statuses(repo: Path, sha: str) -> list[dict]:
    """The commit statuses on `sha` as /commits/SHA/status lists them: newest first."""
    return json.loads(_gh(repo, "api", f"repos/{{owner}}/{{repo}}/commits/{sha}/status"))["statuses"]


def test_a_release_review_holds_then_promotes(release_lifecycle, plan_in_process, home, fake_gh, capsys):
    """The whole story (release-review-t04): a task lands and its promote marks the new head not
    reviewed; `factory promote` reviews it and holds the release on one major finding — the PR body
    carries the HOLD and the finding, and the head carries the failure. CI still green, `factory
    land` lands a second task — a held release stops no landing, for the release review status never
    counts when the trunk is judged — and its promote leaves the new head pending and its body
    saying it was not reviewed. `factory promote` reviews that head and promotes it, notes and all,
    and a further promote at the same head reuses the review: the releaser runs no more, having run
    exactly twice."""
    repo = release_lifecycle.repo
    plays = release_lifecycle.plays

    # factory sync: the board loads the plan's two tasks
    assert main(["sync"]) == 0
    assert {t["id"] for t in open_db(home).tasks()} == set(TASKS)

    # factory run demo: two PRs on dev, their heads on the board
    assert main(["run", "demo", *SANDBOX, "--model", MODEL]) == 0
    assert set(_github(fake_gh)["prs"]) == {f"factory/{tid}" for tid in TASKS}

    # CI green on dev's head: factory land lands demo-t01 — one pass, one PR per trunk CI run — and
    # its promote opens the promotion PR, marking the trunk's new head not reviewed
    _ci_green(fake_gh, repo)
    _sync_prs(fake_gh, home)

    assert main(["land", *SANDBOX, "--model", MODEL]) == 0

    state = _github(fake_gh)
    assert state["prs"]["factory/demo-t01"]["state"] == "MERGED"
    assert state["prs"]["factory/demo-t02"]["state"] == "OPEN"
    held = _tip(repo, TRUNK)
    promotion = state["prs"][TRUNK]
    assert promotion["base"] == RELEASE
    pending = {"state": "pending", "context": "release review",
               "description": "not reviewed: run factory promote", "target_url": promotion["url"]}
    assert _status_posts(state, held) == [pending]
    assert _section_lines(promotion["body"], "Release review") == \
        ["Not reviewed yet: run factory promote."]

    # factory promote: the releaser reviews that head and holds the release — the PR body carries
    # the HOLD and the finding, and the head carries the failure
    assert main(["promote", "--model", MODEL]) == 0

    state = _github(fake_gh)
    body = state["prs"][TRUNK]["body"]
    assert _section_lines(body, "Release review")[0].startswith(f"**HOLD** at {held[:12]}")
    assert HOLD_FINDING in body
    assert _status_posts(state, held) == [pending, {
        "state": "failure", "context": "release review",
        "description": "HOLD: 1 blocking findings, see the promotion PR",
        "target_url": promotion["url"]}]
    # the gh double keeps the newest status first, as GitHub lists them, so /commits/SHA/status
    # returns the review's own failure
    assert [(s["state"], s["description"]) for s in _statuses(repo, held)] == [
        ("failure", "HOLD: 1 blocking findings, see the promotion PR"),
        ("pending", "not reviewed: run factory promote")]
    assert all(s["context"] == "release review" and s["target_url"] == promotion["url"]
               for s in _statuses(repo, held))

    # CI green on that held head — and factory land still lands demo-t02: the release review status
    # never counts when the trunk is judged, so a held release stops no landing
    _ci_green(fake_gh, repo)
    _sync_prs(fake_gh, home)

    assert main(["land", *SANDBOX, "--model", MODEL]) == 0

    state = _github(fake_gh)
    assert state["prs"]["factory/demo-t02"]["state"] == "MERGED"
    landed = _tip(repo, TRUNK)
    assert landed != held
    # ... and land's promote leaves the new head pending, its PR body saying what it lacks
    promotion = state["prs"][TRUNK]
    assert _status_posts(state, landed) == [pending]
    assert _section_lines(promotion["body"], "Release review") == [
        f"Not reviewed at {landed[:12]}: the last review was of {held[:12]}. "
        "Run factory promote to review this head."]

    # factory promote: the releaser reviews the new head and promotes it — the body carries the
    # release notes, and the head carries the success
    plays["RELEASER"] = [call("git_diff", stat=True), AIMessage(PROMOTE_REPORT)]

    assert main(["promote", "--model", MODEL]) == 0

    state = _github(fake_gh)
    body = state["prs"][TRUNK]["body"]
    assert _section_lines(body, "Release notes") == [f"- {note}" for note in PROMOTE_NOTES]
    assert _section_lines(body, "Release review")[0].startswith(f"**PROMOTE** at {landed[:12]}")
    for tid in TASKS:                                  # the promoted PR still names what it lands
        assert tid in body
    success = {"state": "success", "context": "release review",
               "description": "PROMOTE: no blocking findings", "target_url": promotion["url"]}
    assert _status_posts(state, landed) == [pending, success]
    assert _statuses(repo, landed)[0] == success

    # a further factory promote at the same head reuses the review: no releaser runs, and the
    # status is posted again
    assert main(["promote"]) == 0

    assert _status_posts(_github(fake_gh), landed) == [pending, success, success]
    assert [(r["head"], r["outcome"]) for r in _release_reviews(home)] == [
        (held, "hold"), (landed, "promote")]
    # the releaser ran exactly twice: one review per head, one tool call and one report each
    assert [c for c in plays["_calls"] if c[0] == "RELEASER"] == \
        [("RELEASER", 0), ("RELEASER", 1), ("RELEASER", 0), ("RELEASER", 1)]

    # factory status: both modules merged, the trunk one promotion PR away from main
    capsys.readouterr()
    assert main(["status", "-v"]) == 0
    text = capsys.readouterr()
    for tid in TASKS:
        assert re.search(rf"^\s+{tid}\s+merged\b", text.out + text.err, re.M), text
