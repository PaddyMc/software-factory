"""The factory's own `fix` flow: a `fixer` build step, the gates and a `fix-review` review step
reworking an open PR's blocker, with shipped prompts of their own. It is not a configured flow: a
config holds only the flows under `flows:`, and `--flow fix` resolves it whatever the config says.

Everything is real (CLI, LangGraph, LangChain agents and tools, git, bwrap when present) except
the LLM (ScriptedModel) and GitHub (fake `gh` + a bare `origin`).
"""

import json
import shutil

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from factory import agents
from factory import config as C
from factory import flows as F
from factory.cli import main
from factory.db import open_db

from conftest import DEMO_CONFIG, git
from fake_model import ScriptedModel, call, scripts

SKIP = "unit_tests,e2e_tests"   # the toy repo has no Cargo workspace
SANDBOX = [] if shutil.which("bwrap") else ["--no-sandbox"]

FMT = {"__typename": "CheckRun", "workflowName": "factory", "name": "rust fmt", "status": "COMPLETED",
       "conclusion": "FAILURE", "detailsUrl": "https://github.test/o/r/actions/runs/11/job/22"}
FMT_LOG = ("2026-10-31T10:00:00.0000000Z assertion failed: the greeting is `hello, world`\n"
           "2026-10-31T10:00:01.0000000Z ##[error]Process completed with exit code 101.")


@pytest.fixture
def factory_repo(repo, home, fake_gh, monkeypatch):
    """The demo repo with every step kind routed to the scripted fake model, so the fix flow's steps
    see their shipped prompts while the runs stay offline."""
    (repo / ".factory/config.yaml").write_text(
        DEMO_CONFIG
        + "models:\n"
          "  plan: fake:model\n"
          "  build: fake:model\n"
          "  review: fake:model\n"
          "  verify: fake:model\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "config: models")
    git(repo, "push", "-q", "origin", "main")
    monkeypatch.setenv("FAKE_API_KEY", "x")
    monkeypatch.setitem(agents.PROVIDER_KEYS, "fake", "FAKE_API_KEY")
    monkeypatch.chdir(repo)
    return repo


def _use_model(monkeypatch, plays):
    monkeypatch.setattr(agents, "build_model", lambda spec: ScriptedModel(plays=plays))
    return plays["_calls"]


def _ci_says(fake_gh, branch, head, *checks, logs=None):
    """GitHub's checks on the PR's head commit, with a downloadable log per check."""
    state = json.loads(fake_gh.read_text())
    state["prs"][branch].update(commits=[{"oid": "0" * 40}, {"oid": head}], statusCheckRollup=list(checks))
    state.setdefault("logs", {}).update(logs or {})
    fake_gh.write_text(json.dumps(state))


def _review(id, login, state, body=""):
    return {"id": id, "user": {"login": login}, "state": state, "body": body, "commit_id": "a" * 40}


def _reviews_say(fake_gh, branch, head, *reviews):
    """GitHub's reviews on the PR at `head`, checks green."""
    state = json.loads(fake_gh.read_text())
    state["prs"][branch].update(commits=[{"oid": "0" * 40}, {"oid": head}],
                                 statusCheckRollup=[], reviews=list(reviews))
    fake_gh.write_text(json.dumps(state))


def _inline(review_id, path, line, body):
    return {"id": line, "pull_request_review_id": review_id, "path": path, "line": line,
            "original_line": None, "body": body, "user": {"login": "alice"}, "in_reply_to_id": None}


def _inline_comments(fake_gh, branch, *comments):
    state = json.loads(fake_gh.read_text())
    state["prs"][branch]["comments"] = list(comments)
    fake_gh.write_text(json.dumps(state))


def _push_to_main(repo, path, text, message):
    (repo / path).parent.mkdir(parents=True, exist_ok=True)
    (repo / path).write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    git(repo, "push", "-q", "origin", "main")
    return git(repo, "rev-parse", "HEAD")


def _github_says(fake_gh, branch, **fields):
    state = json.loads(fake_gh.read_text())
    state["prs"][branch].update(fields)
    fake_gh.write_text(json.dumps(state))


def test_the_fix_flow_is_the_factorys_own_and_fix_is_no_longer_reserved():
    """The fix flow is the factory's own — fixer -> gates -> fix-review — still run by `factory run
    --flow fix` and by the lander's fix children. But it is not a configured flow any more: a config
    without `flows:` holds only the fallback `default`, and a config may define its own `fix` flow,
    for no flow name is refused for being built in. The fix steps' names stay reserved."""
    assert F.FIX == F.Flow("fix", (
        F.Step("fixer", "build", max_steps=60, loop=("map", "trim", "nudge")),
        F.Step("gates", "gates"),
        F.Step("fix-review", "review", max_steps=40, loop=("trim",)),
    ))
    assert {"fixer", "fix-review"} <= set(F.RESERVED)                 # no config flow may take them
    assert set(C.parse({}).flows) == {"default"}                      # no built-in flows in a config
    cfg = C.parse({"flow": "fix", "flows": {"fix": ["build", "review"]}})   # fix, an ordinary name
    assert set(cfg.flows) == {"fix"}
    assert [s.kind for s in cfg.flows["fix"].steps] == ["build", "review", "gates"]
    for name in ("fixer", "fix-review"):
        with pytest.raises(C.ConfigError) as e:
            C.parse({"flow": "mine", "flows": {"mine": ["build", {"name": name, "kind": "review"}]}})
        assert name in str(e.value) and "reserved step name" in str(e.value)


def test_the_shipped_fix_prompts_ask_for_a_small_fix_and_keep_the_verdict_format(repo):
    """The shipped fixer prompt says the PR is blocked by what its feedback names, asks for the
    smallest change that clears it without touching tests, and can refuse; the fix-review prompt
    keeps the reviewer's VERDICT format and the contract's edges."""
    fixer = agents.load_step(repo, F.Step("fixer", "build"))[1]
    assert fixer.startswith("You are the FIXER")
    lowered = fixer.lower()
    assert "smallest" in lowered                                          # the smallest change that clears it
    for word in ("conflict", "failing", "review"):                        # what the feedback names
        assert word in lowered, word
    assert "acceptance criteria" in lowered                               # keeps the contract
    assert "feature" in lowered and "refactor" in lowered                 # adds neither
    assert "RESULT: BLOCKED" in fixer                                     # a big rework is refused, not forced
    review = agents.load_step(repo, F.Step("fix-review", "review"))[1]
    assert review.startswith("You are the FIX REVIEWER")
    assert "VERDICT: APPROVE" in review and "VERDICT: CHANGES" in review  # the reviewer's format
    lowered = review.lower()
    assert "acceptance criteria" in lowered and "non-goals" in lowered     # the contract stays intact


def test_fix_steps_use_their_shipped_prompts_unless_overridden(repo, monkeypatch, capsys):
    """A fix step takes its own prompt: the repository's override, else the shipped one for its
    name, and only then its kind's. `factory prompt` prints the one in use."""
    monkeypatch.chdir(repo)
    fixer, review = F.Step("fixer", "build"), F.Step("fix-review", "review")
    src = agents.step_prompt_source(repo, fixer)
    assert src.name == "fixer.md" and ".factory" not in str(src)          # the shipped fixer prompt
    assert agents.load_step(repo, fixer)[1].startswith("You are the FIXER")
    src = agents.step_prompt_source(repo, review)
    assert src.name == "fix-review.md" and ".factory" not in str(src)     # the shipped fix-review prompt
    assert agents.load_step(repo, review)[1].startswith("You are the FIX REVIEWER")
    other = agents.step_prompt_source(repo, F.Step("greet-check", "review"))
    assert other.name == "reviewer.md"                                    # nothing shipped: the kind's prompt

    assert main(["prompt", "fixer", "--flow", "fix"]) == 0
    out = capsys.readouterr().out
    assert "You are the FIXER" in out and "fixer.md" in out and "max 60 steps" in out
    assert main(["prompt", "fix-review", "--flow", "fix"]) == 0
    captured = capsys.readouterr()
    assert "You are the FIX REVIEWER" in captured.out and "max 40 steps" in captured.out
    assert "count as CHANGES" not in captured.err     # the fix-review prompt keeps the VERDICT format

    agents_dir = repo / ".factory/agents"                                 # a repository override wins
    agents_dir.mkdir(exist_ok=True)
    override = agents_dir / "fixer.md"
    override.write_text("You are the LOCAL FIXER of this repository.\n")
    assert agents.step_prompt_source(repo, fixer) == override
    assert main(["prompt", "fixer", "--flow", "fix"]) == 0
    assert "You are the LOCAL FIXER of this repository." in capsys.readouterr().out


def test_the_scripted_model_plays_the_fixer_roles():
    """The scripted model reads the fix flow's roles off its prompts, so the real agents run
    unchanged against them."""
    plays = scripts(review_verdicts=["APPROVE"])
    plays["FIXER"] = [AIMessage("the smallest change that clears the blocker\nRESULT: DONE")]
    plays["FIX REVIEWER"] = ["VERDICT"]
    model = ScriptedModel(plays=plays)
    out = model.invoke([SystemMessage(content="You are the FIXER for one PR.\n"),
                        HumanMessage(content="# Fix failing CI\n- rust fmt fails")])
    assert out.content == "the smallest change that clears the blocker\nRESULT: DONE"
    out = model.invoke([SystemMessage(content="You are the FIX REVIEWER for one PR.\n"),
                        HumanMessage(content="Review the fix on the PR.")])
    assert "VERDICT: APPROVE" in out.content
    assert plays["_calls"] == [("FIXER", 0), ("FIX REVIEWER", 0)]


def test_the_fix_flow_refuses_a_task_without_an_open_pr(factory_repo, home, fake_gh, monkeypatch, capsys):
    """`factory run TASK --flow fix` reworks a PR with a blocker: every other status refuses, naming
    the status it refuses."""
    assert main(["sync"]) == 0
    assert main(["run", "demo-t01", "--flow", "fix", *SANDBOX]) == 2      # never built: no PR to rework
    assert "the fix flow reworks an open PR: demo-t01 is queued" in capsys.readouterr().err
    assert open_db(home).task("demo-t01")["status"] == "queued"

    _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0
    assert main(["run", "demo-t01", "--flow", "fix", *SANDBOX]) == 2      # a PR, but nothing blocks it
    assert "the fix flow reworks an open PR: demo-t01 is pr_open" in capsys.readouterr().err
    assert open_db(home).task("demo-t01")["status"] == "pr_open"         # the PR is left alone


def test_a_ci_fix_runs_the_fixer_gates_and_fix_review_and_pushes_the_pr(factory_repo, home, fake_gh,
                                                                        monkeypatch, capsys):
    """`factory run TASK --flow fix` reworks the PR its failing CI blocks: the fixer gets the
    failing checks and their logs, then the gates, then fix-review, and no verifier; the fix lands
    on the same PR, leased on its old head, and the runs record flow fix."""
    _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0  # the PR the fix reworks
    row = open_db(home).task("demo-t01")
    old, base = row["candidate_sha"], row["base_sha"]
    assert row["status"] == "pr_open" and row["pr_url"] == "https://github.test/pr/1"

    _ci_says(fake_gh, "factory/demo-t01", old, FMT, logs={"22": FMT_LOG})  # CI fails on the PR's head
    capsys.readouterr()
    assert main(["status", "--refresh"]) == 0
    assert open_db(home).task("demo-t01")["status"] == "ci_failed"        # the blocker to fix

    plays = scripts(review_verdicts=["APPROVE"])
    plays["FIXER"] = [call("write_file", path="src/greet.txt", content="hello, world\n"),
                      AIMessage("Changed the greeting to what the failing check asks for.\nRESULT: DONE")]
    plays["FIX REVIEWER"] = [call("git_diff", stat=True), "VERDICT"]
    calls = _use_model(monkeypatch, plays)
    capsys.readouterr()
    assert main(["run", "demo-t01", "--flow", "fix", "--skip-gates", SKIP, *SANDBOX]) == 0

    db = open_db(home)
    row = db.task("demo-t01")
    new = row["candidate_sha"]
    assert row["status"] == "pr_open" and row["pr_url"] == "https://github.test/pr/1"
    assert row["base_sha"] == base                                       # the same PR, on the same base
    assert git(factory_repo, "rev-parse", f"{new}^") == old              # leased on the PR's old head
    assert git(factory_repo, "show", f"{new}:src/greet.txt") == "hello, world"
    assert git(factory_repo, "ls-remote", "origin", "refs/heads/factory/demo-t01").split()[0] == new

    rework = [r for r in db.runs("demo-t01") if r["flow"] == "fix"]
    assert [(r["role"], r["step"], r["outcome"]) for r in rework] == [
        ("ci", "ci", "failing"),                                         # the fixer's feedback: the failing checks
        ("build", "fixer", "committed"),
        ("verify", "gates", "pass"),                                     # then the gates
        ("review", "fix-review", "APPROVE"),                             # then fix-review: no verifier
        ("pr", "pr", "opened"),
    ]
    assert {r for r, _ in calls} == {"FIXER", "FIX REVIEWER"}            # the default roles never run
    sent = open(next(r for r in rework if r["step"] == "fixer")["transcript"]).read()
    assert "# Fix failing CI" in sent and "rust fmt" in sent
    assert "the greeting is `hello, world`" in sent                       # the failing check's log
    gh = json.loads(fake_gh.read_text())
    assert sum(c[:2] == ["pr", "create"] for c in gh["calls"]) == 1      # the same PR, not a new one


def test_a_review_fix_runs_the_fixer_gates_and_fix_review_and_pushes_the_pr(factory_repo, home, fake_gh,
                                                                            monkeypatch, capsys):
    """`factory run TASK --flow fix` also reworks a review's requests: the fixer gets the review's
    findings, then the gates, then fix-review; the fix lands on the same PR, leased on its old head."""
    _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0  # the PR the fix reworks
    row = open_db(home).task("demo-t01")
    old, base = row["candidate_sha"], row["base_sha"]

    _reviews_say(fake_gh, "factory/demo-t01", old,
                 _review(1, "alice", "CHANGES_REQUESTED", "Please be careful here."))
    _inline_comments(fake_gh, "factory/demo-t01",
                     _inline(1, "src/greet.txt", 1, "capitalize the greeting"))
    capsys.readouterr()
    assert main(["status", "--refresh"]) == 0
    assert open_db(home).task("demo-t01")["status"] == "changes_requested"   # the blocker to fix

    plays = scripts(review_verdicts=["APPROVE"])
    plays["FIXER"] = [call("write_file", path="src/greet.txt", content="hello, world\n"),
                      AIMessage("Addressed the greeting as requested.\nRESULT: DONE")]
    plays["FIX REVIEWER"] = [call("git_diff", stat=True), "VERDICT"]
    calls = _use_model(monkeypatch, plays)
    capsys.readouterr()
    assert main(["run", "demo-t01", "--flow", "fix", "--skip-gates", SKIP, *SANDBOX]) == 0

    db = open_db(home)
    row = db.task("demo-t01")
    new = row["candidate_sha"]
    assert row["status"] == "pr_open" and row["pr_url"] == "https://github.test/pr/1"
    assert row["base_sha"] == base and git(factory_repo, "rev-parse", f"{new}^") == old
    assert git(factory_repo, "show", f"{new}:src/greet.txt") == "hello, world"

    rework = [r for r in db.runs("demo-t01") if r["flow"] == "fix"]
    assert [(r["role"], r["step"], r["outcome"]) for r in rework] == [
        ("human_review", "human_review", "changes_requested"),          # the fixer's feedback: the requests
        ("build", "fixer", "committed"),
        ("verify", "gates", "pass"),                                     # then the gates
        ("review", "fix-review", "APPROVE"),                            # then fix-review: no verifier
        ("pr", "pr", "opened"),
    ]
    assert {r for r, _ in calls} == {"FIXER", "FIX REVIEWER"}
    sent = open(next(r for r in rework if r["step"] == "fixer")["transcript"]).read()
    assert "# Address review" in sent and "Please be careful here." in sent
    assert "src/greet.txt:1" in sent and "capitalize the greeting" in sent   # the finding reaches the fixer


def test_a_conflict_fix_runs_the_fixer_gates_and_fix_review_and_pushes_the_pr(factory_repo, home, fake_gh,
                                                                              monkeypatch, capsys):
    """`factory run TASK --flow fix` also reworks a conflict: the fixer gets the conflict brief,
    resolves it, then the gates, then fix-review; the fix lands on the same PR, on the new trunk."""
    _use_model(monkeypatch, scripts(review_verdicts=["APPROVE"]))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0  # the PR the fix reworks
    old = open_db(home).task("demo-t01")["candidate_sha"]

    new_main = _push_to_main(factory_repo, "src/greet.txt", "hi there\n", "other work (#7)")
    _github_says(fake_gh, "factory/demo-t01", mergeable="CONFLICTING")
    capsys.readouterr()
    assert main(["status", "--refresh"]) == 0
    assert open_db(home).task("demo-t01")["status"] == "conflict"        # the blocker to fix

    plays = scripts(review_verdicts=["APPROVE"])
    plays["FIXER"] = [call("read_file", path="src/greet.txt"),
                      call("write_file", path="src/greet.txt", content="hi there\nhello\n"),
                      AIMessage("Kept main's line and re-applied the greeting.\nRESULT: DONE")]
    plays["FIX REVIEWER"] = [call("git_diff", stat=True), "VERDICT"]
    calls = _use_model(monkeypatch, plays)
    capsys.readouterr()
    assert main(["run", "demo-t01", "--flow", "fix", "--skip-gates", SKIP, *SANDBOX]) == 0

    db = open_db(home)
    row = db.task("demo-t01")
    new = row["candidate_sha"]
    assert row["status"] == "pr_open" and row["pr_url"] == "https://github.test/pr/1"
    assert row["base_sha"] == new_main and new != old                   # replayed onto the new trunk
    assert git(factory_repo, "show", f"{new}:src/greet.txt") == "hi there\nhello"
    assert git(factory_repo, "ls-remote", "origin", "refs/heads/factory/demo-t01").split()[0] == new

    rework = [r for r in db.runs("demo-t01") if r["flow"] == "fix"]
    assert [(r["role"], r["step"], r["outcome"]) for r in rework] == [
        ("resolve", "fixer", "committed"),                             # the fixer, on the conflict brief
        ("verify", "gates", "pass"),                                    # then the gates
        ("review", "fix-review", "APPROVE"),                            # then fix-review: no verifier
        ("pr", "pr", "opened"),
    ]
    assert {r for r, _ in calls} == {"FIXER", "FIX REVIEWER"}
    sent = open(next(r for r in rework if r["role"] == "resolve")["transcript"]).read()
    assert "Resolve the merge conflicts of task demo-t01" in sent and "- src/greet.txt" in sent
    assert "You are the FIXER" in sent                                  # the fixer's own prompt, resolving
    gh = json.loads(fake_gh.read_text())
    assert sum(c[:2] == ["pr", "create"] for c in gh["calls"]) == 1      # the same PR, not a new one
