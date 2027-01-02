"""Scratch (deleted after use): prove the steer-t05 acceptance test passes on a faithful rendering
of the plan's design, by building a fake repo tree and running the test against it.

Run against today's docs it simulates the task; run again once the task is done, every marker is
already gone and the tree it builds is the shipped docs as they are."""
import importlib.util
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("tt", REPO / "tests" / "test_templates.py")
tt = importlib.util.module_from_spec(spec)
sys.modules["tt"] = tt
spec.loader.exec_module(tt)


def once(text, old, new, label):
    """Replace the first occurrence of `old`, or report that the docs already cover it."""
    if old not in text:
        print(f"{label}: marker gone, the docs already describe steering")
        return text
    assert new in text.replace(old, new, 1), label
    print(f"{label}: simulated")
    return text.replace(old, new, 1)


tmp = Path(tempfile.mkdtemp())
(tmp / "docs" / "sessions").mkdir(parents=True)
(tmp / "factory" / "templates" / "skills" / "factory-ops").mkdir(parents=True)
(tmp / ".claude" / "skills" / "factory-ops").mkdir(parents=True)

# ------------------------------------------------------------------ docs/reference.md
ref = (REPO / "docs" / "reference.md").read_text()
say_row = ("| `factory say TASK MESSAGE…` (or `-` for the message on stdin) | Send a message to the "
           "agent of the running task TASK: it is delivered before its next model call, stays in "
           "its conversation for the rest of the run, and every later agent in the run is told. The "
           "message box on a running task's web page runs the same command as a job. `factory say` "
           "refuses a task that isn't running, an empty message and one over 4,000 characters; "
           "`factory show TASK` lists this run's messages and what became of each. See "
           "[Steering a run](architecture.md#steering-a-run) |\n")
ref = once(ref, "| `factory stop TARGET", say_row + "| `factory stop TARGET", "the Commands row")
page_row = ("| `/tasks/TASK` | The next step and note, contract, runs with their reports, and the "
            "last 200 log lines |")
ref = once(ref, page_row, "| `/tasks/TASK` | The next step and note, contract, runs with their "
                          "reports, the last 200 log lines and, while the task runs, a message box "
                          "that sends its agent a message and lists this run's messages with what "
                          "became of each |", "the web page row")
button = "| Stop / Stop this run | `factory stop TASK` or `factory stop PLAN`, after confirmation |"
ref = once(ref, button, button + "\n| Send a message | `factory say TASK MESSAGE`, from the "
                              "message box on a running task's page; a task that isn't running "
                              "gets no box |", "the button row")
(tmp / "docs" / "reference.md").write_text(ref)

# ------------------------------------------------------------------ docs/architecture.md
arch = (REPO / "docs" / "architecture.md").read_text()
task_page = ("- `/tasks/TASK` — the next step and note, contract, runs with reports, and the last "
             "200 log lines;")
arch = once(arch, task_page, "- `/tasks/TASK` — the next step and note, contract, runs with "
                             "reports, the last 200 log lines and, while the task runs, the message "
                             "box that runs `factory say` and this run's messages;",
            "the architecture's task page")
arch = once(arch, "`factory stop` or `factory run`, started detached in its own session.",
            "`factory stop`, `factory say` or `factory run`, started detached in its own session.",
            "the job list")
section = """## Steering a run

While a task runs, `factory say TASK "…"` — or the message box on its web page, which runs the same
command as a job — gets a message to the running agent before its next model call. `factory say`
refuses a task that isn't running, an empty message and one over 4,000 characters.

- **The board.** Each message is a row in the board's `messages` table, tied to the run by the
  task's `started_at`, so `factory show`, the web page and the PR body all read the same rows and a
  message of an earlier run never reaches a later one. `factory show TASK` prints them under
  `## Messages this run` with what became of each.
- **Delivery.** A middleware in every agent step asks the board before each model call, so a model
  call or a tool run in progress is never interrupted: the message arrives before the next model
  call after it, and one sent while no agent can take it waits for the run's next agent. Each
  message is added to the conversation state, so it stays in the conversation for the rest of the
  run — the model sees it on that call and every later one, and a resumed build carries it. The
  transcript records a `said` event and the run log a `you said:` line.
- **Later agents.** Every later agent step in the run gets the run's messages as a section at the
  end of its task message, each with its time, the agent that got it and its text.
- **Scope.** A message is guidance only: the contract still decides what is in scope. The reviewer
  reports work a message asked for outside the contract as a `[minor]` finding that names the
  message; it is not on its own a reason for VERDICT: CHANGES. The verifier mentions under What to
  check any part of the change a message asked for.
- **The PR body.** A run with messages gets a collapsed `Messages during the run (N)` block after
  the task block, quoting each message with its time and fate; under the body limit it is replaced
  by a pointer to `factory show TASK`.
- **The end of the run.** However the run ends short of SIGKILL, every message still waiting is
  dropped and logged as not delivered.

---

"""
arch = once(arch, "\n## Inside one agent: the loop\n",
            "\n" + section + "\n## Inside one agent: the loop\n", "the architecture's section")
(tmp / "docs" / "architecture.md").write_text(arch)

# ------------------------------------------------------------------------- NEXT.md
nxt = (REPO / "NEXT.md").read_text()
old5 = "| 5 | Steer a running agent. Planned: [steer](docs/plans/steer.md) | small | flow-tuning |"
nxt = once(nxt, old5, "| ✓ | 5. Steer a running agent. Done: "
                      "[Steering a run](docs/architecture.md#steering-a-run) | — | — |",
           "NEXT.md's item 5 row")
last = ("- `factory say` refuses a task that isn't running. A running task's web page has a box "
        "that runs it.")
nxt = once(nxt, last, last + "\n\n**Done.** [Steering a run](docs/architecture.md#steering-a-run) "
                            "describes the shipped behaviour from the [steer plan]"
                            "(docs/plans/steer.md): messages live in the board's `messages` table, "
                            "`factory say TASK \"…\"` or the box on a running task's web page "
                            "delivers one before the agent's next model call, it stays in its "
                            "conversation, later agents in the run are told, the PR body lists "
                            "them, and a message is guidance only.", "NEXT.md's item 5 section")
(tmp / "NEXT.md").write_text(nxt)

# ------------------------------------------------------------------ factory-ops skill
skill = (REPO / "factory" / "templates" / "skills" / "factory-ops" / "SKILL.md").read_text()
answer = ("| Steer a running task / The builder is going the wrong way | `factory say TASK \"…\"`, "
          "or the message box on the task's web page, reaches the running agent before its next "
          "model call and stays in its conversation for the rest of the run. Steer it rather than "
          "stopping the task and starting another: a rerun builds from scratch and throws the work "
          "away. `factory say` refuses a task that isn't running; see "
          "`docs/architecture.md#steering-a-run` |\n")
skill = once(skill, "\n| What's happening |", "\n" + answer + "| What's happening |",
             "the factory-ops answer")
for path in (tmp / "factory" / "templates" / "skills" / "factory-ops" / "SKILL.md",
             tmp / ".claude" / "skills" / "factory-ops" / "SKILL.md"):
    path.write_text(skill)

# ------------------------------------------------------------------ the session log
(tmp / "docs" / "sessions" / "2026-12-28-steer-t05.md").write_text(
    "# steer-t05: the docs describe steering\n\n- Documented `factory say`, the message box and the "
    "`## Steering a run` section, and marked NEXT.md item 5 done.\n")

# -------------------------------------------- the simulated edits changed the intended bytes
for path, needle in (
        (tmp / "docs" / "reference.md", "factory say TASK MESSAGE"),
        (tmp / "docs" / "reference.md", "message box"),
        (tmp / "docs" / "architecture.md", "## Steering a run"),
        (tmp / "docs" / "architecture.md", "`factory say` or `factory run`"),
        (tmp / "NEXT.md", "| ✓ | 5. Steer a running agent"),
        (tmp / "factory" / "templates" / "skills" / "factory-ops" / "SKILL.md", "factory say TASK"),
        (tmp / ".claude" / "skills" / "factory-ops" / "SKILL.md", "factory say TASK"),
        (tmp / "docs" / "sessions" / "2026-12-28-steer-t05.md", "steer-t05")):
    assert needle in path.read_text(), f"the simulated edit of {path.name} didn't change its bytes"

# ------------------------------------------------------------------ run the test against the tree
tt.PACKAGE = tmp / "factory"
tt.test_the_docs_describe_steering()
print("PASS on simulated docs: test_the_docs_describe_steering")
