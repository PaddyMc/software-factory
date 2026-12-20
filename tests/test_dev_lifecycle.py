"""The end-to-end test of a plan reaching the release branch through dev
(docs/plans/land.md#the-end-to-end-test-on-dev).

`factory land` merges only while the trunk is green, and CI runs on every push to dev, so a landing
moves dev's head and the next PR waits for the checks CI runs on that new head: one pass lands at
most one PR. This is that story, whole: a plan of four tasks through the real entry points —
`factory sync`, `factory run <plan>`, `factory land`, `factory run <task>`, `factory promote` and
`factory status` — against a real origin with real git, the acceptance `gh` double (which merges for
real), and scripted models playing every role, the lander included: the lander reviews real diffs
with the real prompt, and its script decides each head.

One seam: each task of `factory run <plan>` runs in this process rather than a child, so the
scripted models play every role (a real child process would import the factory and call a real
model). The `test` job runs this file too, as part of the whole suite.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import shutil
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, SystemMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from conftest import git, plan_text
from fake_model import ScriptedModel, call

from factory import agents, scheduler
from factory.cli import main
from factory.db import open_db

TRUNK = "dev"
RELEASE = "main"
MODEL = "fake:lifecycle"
E2E = "end-to-end: a plan to the release branch through dev"
SANDBOX = [] if shutil.which("bwrap") else ["--no-sandbox"]
TODAY = dt.date.today().isoformat()
TASKS = ("demo-t01", "demo-t02", "demo-t03", "demo-t04")
GREEN = [{"__typename": "CheckRun", "workflowName": "factory", "name": "tests",
          "status": "COMPLETED", "conclusion": "SUCCESS"}]


def _contract(tid: str, goal: str, risk: str = "low", depends_on: tuple[str, ...] = ()) -> str:
    """One task contract, in the 8-key fenced YAML shape, whose builder writes src/<id>.txt."""
    return (f"- id: {tid}\n"
            f"  goal: \"{goal}\"\n"
            f"  spec_refs: []\n"
            f"  depends_on: [{', '.join(depends_on)}]\n"
            f"  non_goals: []\n"
            f"  acceptance: [\"src/{tid}.txt carries the module\"]\n"
            f"  verification: [\"grep -q {tid} src/{tid}.txt\"]\n"
            f"  risk: {risk}\n")


DEV_PLAN = (
    _contract("demo-t01", "Land the first module.")
    + _contract("demo-t02", "Land the second module, stacked on the first.", depends_on=("demo-t01",))
    + _contract("demo-t03", "Land the third module.")
    + _contract("demo-t04", "A human lands this change.", risk="high"))

DEV_CONFIG = f"""\
name: demo
session_log: docs/sessions
trunk: {TRUNK}
land:
  release: {RELEASE}
  require_checks: true
"""


class LifecycleModel(ScriptedModel):
    """The scripted model playing every role, the lander included.

    Every role but the lander takes its script from the `plays` the fixture writes — the builder's
    per task, swapped in by the plan-run launcher before each task. The lander reviews a real diff
    with the real lander prompt, so its script is one verdict per land review, taken from
    `plays['_land']` in order, with each reviewed head recorded in `plays['_landed']`.
    """

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        system = next(m.content for m in messages if isinstance(m, SystemMessage))
        if "You are the LANDER" not in system:
            result = super()._generate(messages, stop, run_manager, **kwargs)
            # `_calls` is role-run evidence here: a verifier's read is not another verification.
            if "You are the VERIFIER" in system and result.generations[0].message.tool_calls:
                self.plays["_calls"].pop()
            return result
        brief = "\n".join(m.content for m in messages if not isinstance(m, AIMessage))
        head = re.search(r"\b[0-9a-f]{40}\b", brief).group(0)
        verdict = self.plays["_land"].pop(0) if self.plays.get("_land") else "MERGE"
        self.plays.setdefault("_landed", []).append((head, verdict))
        self.plays["_calls"].append(("LANDER", head))
        finding = ("- [minor] The change matches its contract." if verdict == "MERGE" else
                   "- [major] src/demo-t03.txt:1: this module needs rework before it lands.")
        message = AIMessage(f"## Findings\n\n{finding}\n\nVERDICT: {verdict}")
        return ChatResult(generations=[ChatGeneration(message=message)])


@pytest.fixture
def dev_lifecycle(repo, home, fake_gh, monkeypatch):
    """A four-task plan on the dev trunk: a real origin that carries main and dev, a config with a
    land: block, the fake gh, and scripted models for every role installed."""
    monkeypatch.chdir(repo)
    (repo / ".factory/config.yaml").write_text(DEV_CONFIG)
    (repo / "docs/plans/demo/demo.md").write_text(plan_text(DEV_PLAN))
    git(repo, "push", "-q", "origin", f"main:refs/heads/{TRUNK}")      # dev starts where main is
    fake_gh.write_text(json.dumps({"calls": [], "prs": {}, "commits": {}}))

    builders = {tid: [call("write_file", path=f"src/{tid}.txt", content=f"{tid}\n"),
                      call("write_file", path=f"docs/sessions/{TODAY}-{tid}.md",
                           content=f"# {tid}\n\nWhat changed, the files, the commands run.\n"),
                      AIMessage(f"Written src/{tid}.txt.\nRESULT: DONE")]
                for tid in TASKS}
    plays = {
        "_calls": [], "_land": ["MERGE", "MERGE", "HOLD", "MERGE"], "_landed": [],
        "PLANNER": [AIMessage("The plan holds: write the module each contract asks for.\nRESULT: DONE")],
        "TESTER": [], "SELECTOR": [],
        "BUILDER": builders["demo-t01"],
        "REVIEWER": [AIMessage("LGTM.\nVERDICT: APPROVE")] * 24,
        "VERIFIER": [AIMessage("RESULT: PASS\n- acceptance: PASS\n- verification: PASS\n- tests: PASS")] * 24,
    }
    model = LifecycleModel(plays=plays)
    monkeypatch.setattr(agents, "build_model", lambda spec: model)
    monkeypatch.setitem(agents.PROVIDER_KEYS, "fake", "FAKE_API_KEY")
    monkeypatch.setenv("FAKE_API_KEY", "1")
    return SimpleNamespace(repo=repo, plays=plays, builders=builders)


@pytest.fixture
def plan_in_process(dev_lifecycle, monkeypatch):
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
            dev_lifecycle.plays["BUILDER"] = dev_lifecycle.builders[task_id]
            return Child(cli.main(["run", task_id, "--quiet", *args]))
        return launch

    monkeypatch.setattr(scheduler, "default_launch", default_launch)


def _github(fake_gh: Path) -> dict:
    """The fake gh's state, as the CLI left it."""
    return json.loads(fake_gh.read_text())


def _tip(repo: Path, branch: str) -> str:
    """The bare origin's tip of `branch`, whatever the checkout's own refs say."""
    return git(repo, "ls-remote", git(repo, "remote", "get-url", "origin"),
               f"refs/heads/{branch}").split()[0]


def _check(name: str, conclusion: str = "SUCCESS", status: str = "COMPLETED") -> dict:
    """One check run as `repos/{owner}/{repo}/commits/SHA/check-runs` lists it."""
    return {"name": name, "status": status, "conclusion": conclusion, "detailsUrl": "",
            "started_at": "2026-11-30T09:00:00Z", "id": 1}


def _status(context: str, state: str = "success") -> dict:
    """One commit status as `repos/{owner}/{repo}/commits/SHA/status` lists it."""
    return {"context": context, "state": state, "description": "", "targetUrl": ""}


def _commit_checks(fake_gh: Path, sha: str, runs: tuple[dict, ...] = (),
                   statuses: tuple[dict, ...] = ()) -> None:
    """A commit's checks on the fake gh, as CI on that commit reports them: the check runs
    /commits/SHA/check-runs lists and the statuses /commits/SHA/status lists."""
    state = _github(fake_gh)
    state.setdefault("commits", {})[sha] = {"check_runs": list(runs), "statuses": list(statuses)}
    fake_gh.write_text(json.dumps(state))


def _green_trunk(fake_gh: Path, repo: Path) -> None:
    """CI is green on the trunk's head, with a finished check run and a passing status."""
    _commit_checks(fake_gh, _tip(repo, TRUNK), runs=[_check("tests")], statuses=[_status("coverage")])


def _red_trunk(fake_gh: Path, repo: Path, name: str = E2E) -> None:
    """CI is red on the trunk's head, with the end-to-end job failed."""
    _commit_checks(fake_gh, _tip(repo, TRUNK), runs=[_check("tests"), _check(name, conclusion="FAILURE")])


def _sync_prs(fake_gh: Path, home: Path) -> None:
    """Every open PR as GitHub has it after a push: its head from the board, its base, green checks.

    A test sets each PR head's checks as it sets a trunk head's — the fake gh answers both from its
    state file, and a restack or a rework moves a PR's head the same way a landing moves the
    trunk's."""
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


def _merge_calls(fake_gh: Path) -> list[list[str]]:
    """The merge calls the fake gh received: `gh api .../pulls/N/merge -X PUT ...`."""
    return [c for c in _github(fake_gh)["calls"]
            if c[0] == "api" and c[1].endswith("/merge") and "PUT" in c]


def test_a_plan_reaches_the_release_branch_through_dev(
        dev_lifecycle, plan_in_process, home, fake_gh, capsys):
    repo = dev_lifecycle.repo
    plays = dev_lifecycle.plays

    # factory sync: the board loads the plan's four tasks
    assert main(["sync"]) == 0
    assert {t["id"] for t in open_db(home).tasks()} == set(TASKS)

    # factory run demo: four PRs — demo-t02's stacked on demo-t01's, the rest on dev
    assert main(["run", "demo", *SANDBOX, "--model", MODEL]) == 0
    prs = _github(fake_gh)["prs"]
    assert set(prs) == {f"factory/{t}" for t in TASKS}
    assert prs["factory/demo-t02"]["base"] == "factory/demo-t01"
    assert [prs[f"factory/{t}"]["base"] for t in TASKS if t != "demo-t02"] == [TRUNK] * 3
    rows = {t["id"]: dict(t) for t in open_db(home).tasks()}
    assert rows["demo-t02"]["stacked_on"] == "demo-t01"

    # CI is green on dev's head and on every PR head: the first pass starts landing
    _green_trunk(fake_gh, repo)
    _sync_prs(fake_gh, home)
    demo_t01 = rows["demo-t01"]["candidate_sha"]

    assert main(["land", *SANDBOX, "--model", MODEL]) == 0
    # ... and lands demo-t01 alone, because dev's new head has no checks yet, then restacks demo-t02
    assert [h for h, _ in plays["_landed"]] == [demo_t01]
    prs = _github(fake_gh)["prs"]
    assert prs["factory/demo-t01"]["state"] == "MERGED"
    assert [prs[f"factory/{t}"]["state"] for t in ("demo-t02", "demo-t03", "demo-t04")] == ["OPEN"] * 3
    assert len(_merge_calls(fake_gh)) == 1
    out = capsys.readouterr()
    new_head = _tip(repo, TRUNK)
    assert re.search(rf"{TRUNK} has no checks at {new_head[:7]}\w* yet: "
                     rf"factory land waits \(CI must run on pushes to {TRUNK}\)", out.out + out.err), out
    row2 = open_db(home).task("demo-t02")
    assert (row2["base_ref"], row2["stacked_on"]) == (TRUNK, None)
    assert row2["candidate_sha"] != rows["demo-t02"]["candidate_sha"]

    # CI is green on dev's new head and on demo-t02's restacked head: the next pass gates it
    _green_trunk(fake_gh, repo)
    _sync_prs(fake_gh, home)
    restacked = open_db(home).task("demo-t02")["candidate_sha"]

    assert main(["land", *SANDBOX, "--model", MODEL]) == 0
    assert [h for h, _ in plays["_landed"]] == [demo_t01, restacked]
    assert _github(fake_gh)["prs"]["factory/demo-t02"]["state"] == "MERGED"
    gated = open_db(home).conn.execute(
        "SELECT sha FROM runs WHERE role='verify' AND step='gates' AND outcome='pass' AND task_id=? "
        "ORDER BY id", ("demo-t02",)).fetchall()
    assert [r["sha"] for r in gated][-1] == restacked        # no gate run existed at that head

    # CI is green on dev's head again: the lander holds demo-t03, and a human merges demo-t04
    _green_trunk(fake_gh, repo)
    _sync_prs(fake_gh, home)
    demo_t03 = open_db(home).task("demo-t03")["candidate_sha"]

    assert main(["land", *SANDBOX, "--model", MODEL]) == 0
    assert [(h, v) for h, v in plays["_landed"] if h == demo_t03] == [(demo_t03, "HOLD")]
    row3 = open_db(home).task("demo-t03")
    assert (row3["status"], row3["land_hold"] is not None, row3["land_holds"]) == (
        "changes_requested", True, 1)
    pr3 = _github(fake_gh)["prs"]["factory/demo-t03"]
    assert pr3["state"] == "OPEN"
    assert any(c["body"].startswith(f"The lander holds this PR at {demo_t03}")
               for c in pr3["issue_comments"])
    pr4 = _github(fake_gh)["prs"]["factory/demo-t04"]
    assert pr4["state"] == "OPEN"                          # a human-only PR never lands
    assert any("a human merges it" in c["body"] for c in pr4["issue_comments"])
    assert len(_merge_calls(fake_gh)) == 2
    # The human-only review produces a notification, not a landing verdict in this sequence.
    plays["_landed"] = [(h, v) for h, v in plays["_landed"] if h != rows["demo-t04"]["candidate_sha"]]

    # factory run demo-t03: the rework answers the hold and pushes a new head
    dev_lifecycle.builders["demo-t03"] = [
        call("write_file", path="src/demo-t03.txt", content="demo-t03 reworked\n"),
        call("write_file", path=f"docs/sessions/{TODAY}-demo-t03.md",
             content=f"# demo-t03\n\nReworked the hold.\n"),
        AIMessage("Reworked the module.\nRESULT: DONE")]
    plays["BUILDER"] = dev_lifecycle.builders["demo-t03"]
    assert main(["run", "demo-t03", *SANDBOX, "--model", MODEL]) == 0
    row3 = open_db(home).task("demo-t03")
    assert (row3["status"], row3["land_hold"], row3["land_holds"]) == ("pr_open", None, 1)
    reworked = row3["candidate_sha"]
    assert reworked != demo_t03

    # dev's head is red: a pass reviews, gates and merges nothing, and the lander is not called
    _red_trunk(fake_gh, repo)
    _sync_prs(fake_gh, home)
    board = {t["id"]: dict(t) for t in open_db(home).tasks()}
    prs = _github(fake_gh)["prs"]
    land_runs = open_db(home).conn.execute("SELECT COUNT(*) FROM runs WHERE role='land'").fetchone()[0]
    landed = list(plays["_landed"])

    assert main(["land", *SANDBOX, "--model", MODEL]) == 0
    out = capsys.readouterr()
    assert re.search(rf"{TRUNK} is red at {_tip(repo, TRUNK)[:7]}\w* \({re.escape(E2E)} failed\): "
                     rf"factory land merges nothing until it is green", out.out + out.err), out
    assert plays["_landed"] == landed
    assert _github(fake_gh)["prs"] == prs
    assert {t["id"]: dict(t) for t in open_db(home).tasks()} == board
    assert open_db(home).conn.execute("SELECT COUNT(*) FROM runs WHERE role='land'").fetchone()[0] \
        == land_runs
    assert len(_merge_calls(fake_gh)) == 2

    # CI is green on dev's head again: the pass lands the reworked head
    _green_trunk(fake_gh, repo)
    _sync_prs(fake_gh, home)
    assert main(["land", *SANDBOX, "--model", MODEL]) == 0
    assert [v for _, v in plays["_landed"]] == ["MERGE", "MERGE", "HOLD", "MERGE"]
    assert _github(fake_gh)["prs"]["factory/demo-t03"]["state"] == "MERGED"
    assert len(_merge_calls(fake_gh)) == 3

    # exactly one PR from dev to main, and after the last landing its body lists what landed
    state = _github(fake_gh)
    promotions = {head: pr for head, pr in state["prs"].items() if pr["base"] == RELEASE}
    assert list(promotions) == [TRUNK]
    lines = [l for l in promotions[TRUNK]["body"].splitlines() if l.startswith("- `demo-")]
    assert [re.match(r"- `([a-z0-9-]+)`", l).group(1) for l in lines] == [
        "demo-t01", "demo-t02", "demo-t03"]
    assert all("landed by factory land" in l for l in lines)
    assert "demo-t04" not in promotions[TRUNK]["body"]

    # a human merges that promotion PR into main, with a merge commit
    origin = git(repo, "remote", "get-url", "origin")
    with tempfile.TemporaryDirectory() as tmp:
        human = Path(tmp) / "human"
        git(Path(tmp), "clone", "-q", "--no-tags", origin, str(human))
        git(human, "fetch", "-q", "origin", TRUNK, RELEASE)
        git(human, "checkout", "-q", "-B", RELEASE, f"origin/{RELEASE}")
        git(human, "merge", "--no-ff", "-m", f"Promote {TRUNK} to {RELEASE}", f"origin/{TRUNK}")
        git(human, "push", "-q", "origin", f"HEAD:refs/heads/{RELEASE}")

    # factory promote: nothing left to promote, and no warning about commits main has
    assert main(["promote", "--no-review"]) == 0
    out = capsys.readouterr()
    assert "nothing to promote" in out.out + out.err
    assert not re.search(r"WARNING|lacks", out.out + out.err), out

    # factory status: three modules merged, the human-only one still open
    assert main(["status", "-v"]) == 0
    out = capsys.readouterr()
    text = out.out + out.err
    for tid in ("demo-t01", "demo-t02", "demo-t03"):
        assert re.search(rf"^\s+{tid}\s+merged\b", text, re.M), text
    assert re.search(r"^\s+demo-t04\s+pr_open\b", text, re.M), text

    # every merge the land pass asked for carried the head the lander reviewed, and targeted dev
    merges = _merge_calls(fake_gh)
    assert len(merges) == 3
    reviewed = {h for h, _ in plays["_landed"]}
    for c in merges:
        number = c[1].strip("/").split("/")[-2]
        sha = next(a.split("=", 1)[1] for a in c if a.startswith("sha="))
        pr = next(p for p in state["prs"].values() if p["url"].endswith(f"/{number}"))
        assert pr["base"] == TRUNK, pr                     # never the release branch
        assert sha == pr["headRefOid"] and sha in reviewed
    assert state["prs"][TRUNK]["state"] == "OPEN"           # the promotion PR was never merged