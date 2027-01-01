"""A builder that can't pass a locked test sends it back to the tester, instead of failing the task.

The builder may not edit the tests the test step locked, and ends its report with `RESULT: BLOCKED` when one
contradicts the contract. polish-t07 failed that way: its locked test could pass on no page, both builders said
why, and the run rebuilt against the same test and stopped.
"""

import json

import pytest

from factory import agents, pipeline
from factory.cli import main
from factory.db import open_db
from langchain_core.messages import AIMessage

from conftest import git
from fake_model import E2E, TEST, ScriptedModel, call, scripts
from test_pipeline import SANDBOX, SKIP, _flow_config, _test_flow, factory_repo  # noqa: F401

# The contract says hello; this test, written first and locked, asks for something else.
WRONG = TEST.replace('startswith("hello")', 'startswith("hola")')
FIX = call("edit_file", path="tests/test_greet.py", old='startswith("hola")', new='startswith("hello")')
WROTE = [call("write_file", path="tests/test_greet.py", content=WRONG), AIMessage("Wrote it.\nFIXTURE_CHECK: none")]
CORRECTED = [FIX, AIMessage("The contract says hello, so the test does now.\nFIXTURE_CHECK: none")]
BUILD = [call("write_file", path="src/greet.txt", content="hello\n"),
         call("write_file", path="crates/e2e/tests/greet.rs", content=E2E),
         call("write_file", path="docs/sessions/2026-10-09.md", content="## [12:00] demo-t01\n")]
BLOCKED = AIMessage("src/greet.txt says hello, as the contract asks.\n\n"
                    "RESULT: BLOCKED the locked test expects hola, the contract says hello")


def _run(repo, monkeypatch, tester, builder, *args):
    """Run demo-t01 under strict with one script per tester run and per builder run. Returns the exit code
    and the message each run was given, by role."""
    _test_flow(repo, planner=False, strict=True)
    plays = scripts(review_verdicts=["APPROVE"] * 3)
    runs = {"fake:tester": ("TESTER", iter(tester)), "fake:builder": ("BUILDER", iter(builder))}

    class Resumable(ScriptedModel):
        """The builder resumes its conversation, so its script is read from this run's first message on."""
        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            last = max(i for i, m in enumerate(messages) if m.type == "human")
            system = [m for m in messages if m.type == "system"]
            return super()._generate([*system, *messages[last:]], stop=stop, run_manager=run_manager, **kwargs)

    def model(spec):
        if spec in runs:
            role, script = runs[spec]
            return Resumable(plays={**plays, role: next(script)})
        return ScriptedModel(plays=plays)

    monkeypatch.setattr(agents, "build_model", model)
    return main(["run", "demo-t01", "--skip-gates", SKIP, *args, *SANDBOX])


def _runs(home):
    return [(r["step"], r["attempt"], r["outcome"]) for r in open_db(home).runs("demo-t01")]


def _message(home, step, attempt):
    run = next(r for r in open_db(home).runs("demo-t01") if (r["step"], r["attempt"]) == (step, attempt))
    return next(json.loads(line)["content"] for line in open(run["transcript"]) if json.loads(line)["type"] == "human")


def test_the_tester_corrects_a_test_no_build_can_pass_and_the_build_is_kept(factory_repo, home, fake_gh, monkeypatch):
    assert _run(factory_repo, monkeypatch, [WROTE, CORRECTED], [[*BUILD, BLOCKED]]) == 0

    # One build: it passes the corrected test, so it goes to the gates as it is.
    assert _runs(home) == [("test", 1, "committed"), ("build", 1, "committed"), ("test", 3, "corrected"),
                           ("gates", 1, "pass"), ("review", 1, "APPROVE"), ("verify", 1, "report"), ("pr", 1, "opened")]
    db = open_db(home)
    row, runs = db.task("demo-t01"), db.runs("demo-t01")
    assert row["status"] == "pr_open" and row["attempts"] == 1
    assert row["candidate_sha"] == runs[2]["sha"] != runs[1]["sha"]
    log = git(factory_repo, "log", "--reverse", "--format=%s", f"{row['base_sha']}..{row['candidate_sha']}")
    assert [line.split(": ", 1)[1] for line in log.splitlines()][::2] == ["acceptance tests", "corrected acceptance tests"]
    assert git(factory_repo, "show", f"{row['candidate_sha']}:tests/test_greet.py") == TEST.strip()
    assert git(factory_repo, "show", f"{row['candidate_sha']}:src/greet.txt") == "hello"

    told = _message(home, "test", 3)
    assert "the locked test expects hola, the contract says hello" in told      # the builder's own words
    assert "`tests/test_greet.py`" in told and "# What fails now" in told and "AssertionError" in told
    assert "Judge the report against the contract" in told
    assert "Red commands without the change:\n- `python3 -m unittest tests.test_greet`" in runs[2]["report"]
    body = json.loads(fake_gh.read_text())["prs"]["factory/demo-t01"]["body"]
    assert "Correction 1" in body and "so the test does now" in body            # the human sees it was corrected


def test_a_tester_that_keeps_its_test_answers_the_builder(factory_repo, home, fake_gh, monkeypatch):
    right = [call("write_file", path="tests/test_greet.py", content=TEST), AIMessage("Wrote it.\nFIXTURE_CHECK: none")]
    bye = [call("write_file", path="src/greet.txt", content="bye\n"), *BUILD[1:],
           AIMessage("RESULT: BLOCKED the locked test expects hello")]
    kept = [call("read_file", path="tests/test_greet.py"), AIMessage("Acceptance 1 says hello. The test is right.")]
    fixed = [BUILD[0], AIMessage("RESULT: DONE")]
    assert _run(factory_repo, monkeypatch, [right, kept], [bye, fixed]) == 0

    assert _runs(home)[:5] == [("test", 1, "committed"), ("build", 1, "committed"), ("test", 3, "kept"),
                               ("build", 2, "committed"), ("gates", 2, "pass")]
    told = _message(home, "build", 2)
    assert "kept them" in told and "Acceptance 1 says hello. The test is right." in told


@pytest.mark.parametrize("change, outcome, reason", [
    (call("write_file", path="tests/test_greet.py", content=TEST.replace(
        'self.assertTrue(Path("src/greet.txt").read_text().startswith("hello"))', "pass")),
     "not-red", "the tests pass before the change"),
    (call("run", command="echo hola > src/greet.txt"), "out-of-scope", "src/greet.txt"),
    (call("run", command="rm tests/test_greet.py"), "deleted-tests", "deleted locked tests: tests/test_greet.py"),
])
def test_a_correction_that_weakens_the_tests_or_touches_the_build_is_discarded(
        factory_repo, home, fake_gh, monkeypatch, change, outcome, reason):
    bad = [change, AIMessage("Changed it.\nFIXTURE_CHECK: none")]
    still = [AIMessage("Nothing to change.\nRESULT: BLOCKED the locked test expects hola")]
    assert _run(factory_repo, monkeypatch, [WROTE, bad, bad], [[*BUILD, BLOCKED], still],
                "--max-attempts", "2") == 1

    runs = _runs(home)
    assert runs[:5] == [("test", 1, "committed"), ("build", 1, "committed"), ("test", 3, outcome),
                        ("test", 4, outcome), ("build", 2, "no-changes")]
    assert sum(step == "test" for step, *_ in runs) == 1 + pipeline.TEST_CORRECTIONS     # then no more
    told = _message(home, "test", 4)
    assert "The previous correction was discarded" in told and reason in told
    assert "the locked test expects hola" in told                          # the builder's report is still there
    assert "The locked tests stay as they are" in _message(home, "build", 2)
    wt, db = home / "worktrees/demo-t01", open_db(home)
    assert git(wt, "show", "HEAD:tests/test_greet.py") == WRONG.strip()
    assert git(wt, "show", "HEAD:src/greet.txt") == "hello" and git(wt, "status", "--porcelain") == ""
    assert db.task("demo-t01")["status"] == "failed"


def test_a_second_fault_behind_the_first_is_corrected_too(factory_repo, home, fake_gh, monkeypatch):
    """polish-t07's test had two faults, and its second only showed once the first was out of the way."""
    extra = '        self.assertEqual(len(Path("src/greet.txt").read_text()), 99)\n'
    first = [call("write_file", path="tests/test_greet.py", content=WRONG + extra),
             AIMessage("Wrote it.\nFIXTURE_CHECK: none")]
    second = [call("edit_file", path="tests/test_greet.py", old=extra, new=""),
              AIMessage("The contract sets no length.\nFIXTURE_CHECK: none")]
    still = [AIMessage("RESULT: BLOCKED the locked test now wants 99 characters")]
    assert _run(factory_repo, monkeypatch, [first, CORRECTED, second], [[*BUILD, BLOCKED], still]) == 0

    assert _runs(home)[:6] == [("test", 1, "committed"), ("build", 1, "committed"), ("test", 3, "corrected"),
                               ("build", 2, "no-changes"), ("test", 4, "corrected"), ("gates", 2, "pass")]
    told = _message(home, "build", 2)
    assert "The tester corrected the locked acceptance tests" in told and "`tests/test_greet.py`" in told
    assert "The corrected tests still fail" in told and "99" in told


def test_corrected_tests_are_locked_again(factory_repo, home, fake_gh, monkeypatch):
    extra = '        self.assertEqual(Path("src/greet.txt").read_text(), "hello\\n\\n")\n'
    first = [call("write_file", path="tests/test_greet.py", content=WRONG + extra),
             AIMessage("Wrote it.\nFIXTURE_CHECK: none")]
    cheat = [call("edit_file", path="tests/test_greet.py", old=extra, new=""), AIMessage("RESULT: DONE")]
    honest = [call("edit_file", path="tests/test_greet.py", old="        self.assertTrue",
                   new=extra + "        self.assertTrue"),
              call("write_file", path="src/greet.txt", content="hello\n\n"), AIMessage("RESULT: DONE")]
    _run(factory_repo, monkeypatch, [first, CORRECTED], [[*BUILD, BLOCKED], cheat, honest])

    gates = [r for r in open_db(home).runs("demo-t01") if r["step"] == "gates"]
    assert gates[0]["outcome"] == "fail" and "tests/test_greet.py: 1 lines removed" in gates[0]["report"]


def test_a_builder_blocked_on_something_else_does_not_reopen_passing_tests(factory_repo, home, fake_gh, monkeypatch):
    right = [call("write_file", path="tests/test_greet.py", content=TEST), AIMessage("Wrote it.\nFIXTURE_CHECK: none")]
    other = AIMessage("RESULT: BLOCKED the live check needs a network")
    assert _run(factory_repo, monkeypatch, [right], [[*BUILD, other]]) == 0
    assert _runs(home)[:3] == [("test", 1, "committed"), ("build", 1, "committed"), ("gates", 1, "pass")]


def test_a_blocked_build_that_fails_only_the_gates_still_reaches_the_tester(factory_repo, home, fake_gh, monkeypatch):
    """The contract's commands can pass while the whole suite fails on a locked line."""
    right = [call("write_file", path="tests/test_greet.py", content=TEST), AIMessage("Wrote it.\nFIXTURE_CHECK: none")]
    no_log = [*BUILD[:2], AIMessage("RESULT: BLOCKED a locked test fails in the whole suite")]
    kept = [AIMessage("No locked test fails: the session log is missing.")]
    log = [BUILD[2], AIMessage("RESULT: DONE")]
    assert _run(factory_repo, monkeypatch, [right, kept], [no_log, log]) == 0
    assert _runs(home)[:6] == [("test", 1, "committed"), ("build", 1, "committed"), ("gates", 1, "fail"),
                               ("test", 3, "kept"), ("build", 2, "committed"), ("gates", 2, "pass")]
    assert "session_log" in _message(home, "test", 3)


def test_a_build_that_changed_nothing_can_be_blocked_too(factory_repo, home, fake_gh, monkeypatch):
    """Four of the board's builders stopped before writing anything, because no change could pass the test."""
    nothing = [AIMessage("RESULT: BLOCKED the locked test expects hola, the contract says hello")]
    built = [*BUILD, AIMessage("RESULT: DONE")]
    assert _run(factory_repo, monkeypatch, [WROTE, CORRECTED], [nothing, built]) == 0
    assert _runs(home)[:5] == [("test", 1, "committed"), ("build", 1, "no-changes"), ("test", 3, "corrected"),
                               ("build", 2, "committed"), ("gates", 2, "pass")]


def test_a_blocked_build_without_a_test_step_is_unchanged(factory_repo, home, fake_gh, monkeypatch):
    _flow_config(factory_repo, "flow: plain\nflows:\n  plain: [build, gates]\n")
    plays = scripts(review_verdicts=[])
    plays["BUILDER"] = [*BUILD, BLOCKED]
    monkeypatch.setattr(agents, "build_model", lambda spec: ScriptedModel(plays=plays))
    assert main(["run", "demo-t01", "--skip-gates", SKIP, *SANDBOX]) == 0
    assert _runs(home) == [("build", 1, "committed"), ("gates", 1, "pass"), ("pr", 1, "opened")]
