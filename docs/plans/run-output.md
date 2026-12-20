# Plan: Run output agents can recover

**Status:** Planned (2026-12-01). Workstream scoped; awaiting kickoff. Roadmap: [NEXT.md item 26](../../NEXT.md#26-agents-lose-the-output-run-cuts).

## Plan at a Glance

**Problem:** When an agent runs a command that prints more than 200 lines, the factory keeps only the last 200, without saying so. The agent can't tell anything is missing and can't get it back. So it runs the command again, sometimes a whole test suite, and often loses the first test failure, which is printed near the top. The tool that shows a reviewer the change has the same silent cut.

**Goal:** When this work is complete, a long command result shows its beginning and its end and says how much was left out. It names a file holding the whole output, which the agent can search or read in parts instead of running the command again.

**In scope:** the agents' command tool (`run`) and change-viewing tool (`git_diff`) in every flow, where their full output is kept, and a ceiling on how long an agent's command may run.

**Out of scope:** reading files, whose pages already say how to read on; the output of the factory's own checks (gates); and showing the saved output on the web page.

**Approach:**
1. Return the first and last lines of long output, with one line saying what was left out, and cap the result's size.
2. Save the complete output beside the run's transcript, and let the agent read it with the read and search tools it already has.
3. Stop agents from asking for longer command time limits than the gates get.

**First task:** `run-output-t01`. It delivers the whole change, which is small enough for one reviewable PR.

> **Reading guide:** Start here for the purpose and scope. Read **Execution Plan** for sequencing and review boundaries, **Task Contracts** for factory-executable work, and **Design** plus the remaining sections for implementation detail.

---

## Execution Plan

### Locked Decisions

| Decision | Choice |
|---|---|
| Where the full output goes | **Beside the run's transcript.** `$FACTORY_HOME/transcripts/TASK/<run>-<role>-<attempt>.out/`, so a human can open it after the run, and it lives as long as the transcript does |
| Which steps get it | **Every flow, with or without `loop`.** Only output that is already cut changes, so no step sees less than it does today |
| Shape of a cut result | **Head, marker, tail.** The first 50 and last 150 lines, at most 20,000 characters, and one marker line between them saying what was left out and where the whole output is. `git_diff` keeps its first 60,000 characters and gets the same marker |
| Command time limit | **Clamped at 1,800 seconds,** the limit gate commands already get. The result says when a requested timeout was clamped |
| Size | **One contract.** The change is one module plus a few lines of wiring, with five tool tests and one pipeline test |
| Sequencing | **Ready now.** [web-tools](web-tools.md)'s `web-tools-t01` also changes `factory/tools.py` and now waits for this task |

### Milestones

| # | Outcome | Exit criteria | Parallelizable with |
|---|---|---|---|
| **M1** | A cut command result says what it left out, and the agent can read the rest | The t01 tests in `tests/test_tools.py` and `tests/test_pipeline.py` pass, and the existing tool, loop, agent-loop, flow and pipeline suites pass unmodified | — |

**Sequence:** `M1`, then `web-tools-t01`.

### Task Contracts

| Milestone | Task IDs | Coverage |
|---|---|---|
| **M1** | `run-output-t01` | Head, tail, marker and character cap for `run`, and the marker for `git_diff`, in `factory/tools.py`. The per-run output directory in `factory/agents.py` (`Ctx`, `_kit`, `_guard`) and `factory/pipeline.py` (`Pipeline.ctx`). The timeout ceiling. Tests in `tests/test_tools.py` and `tests/test_pipeline.py`. The tool description in `docs/spec/04-spec.txt` and `docs/architecture.md` |

```yaml
- id: run-output-t01
  goal: "When an agent's `run` or `git_diff` output is too long, the result keeps its start and its end around one marker line saying what was left out, the complete output is saved beside the run's transcript where the agent can read and grep it, and an agent's `run` timeout is clamped at 1,800 seconds"
  spec_refs:
    - "docs/plans/run-output.md#design"
    - "docs/spec/04-spec.txt"
    - "factory/tools.py"
  depends_on: []
  non_goals:
    - "Changing read_file, list_dir or grep, or the trim loop's 400-line read cap and result clearing"
    - "Changing how gates or verification commands run or report their output, or how factory/sandbox.py joins stdout and stderr"
    - "Showing saved output on the web page or in `factory transcript`, or deleting old saved output"
    - "Adding a dependency to pyproject.toml"
  acceptance:
    - "`run` output within tools.RUN_HEAD (50) plus tools.RUN_TAIL (150) lines and tools.RUN_CHARS (20,000) characters is returned as today: `exit N`, a newline, then the whole output"
    - "Longer `run` output returns `exit N`, the first RUN_HEAD lines, one marker line, then the last RUN_TAIL lines. The marker gives the lines and characters left out and the output's total line count. It names the saved file and says to grep it or read_file a range, or, when the agent run has no output directory, says the full output was not kept"
    - "The returned output, marker excluded, never exceeds RUN_CHARS characters: when the kept lines are longer, a quarter of RUN_CHARS is kept from their start and the rest from their end, and the marker's counts include what that removed"
    - "An agent run's output directory is its own transcript path with `.jsonl` replaced by `.out`, taken when the agent's tools are built (several steps build their context before their run's transcript exists), so it sits beside that transcript in $FACTORY_HOME/transcripts/TASK/ and in a bench cell's transcripts. A pipeline without a transcript directory gives its agents none. Each cut `run` saves the complete output, as the sandbox returned it, to `run-NNN.txt` in that directory, and each cut `git_diff` saves the complete diff to `diff-NNN.txt`, NNN counting from 001 within the agent run"
    - "read_file, list_dir and grep accept paths inside the agent run's output directory, as they accept dependency sources; write_file and edit_file refuse them"
    - "`git_diff` output over tools.DIFF_CHARS (60,000) characters returns its first DIFF_CHARS characters, then a marker line giving the characters and lines left out, the saved file, and that `path` or `stat=True` narrows the diff. Shorter diffs are returned as today"
    - "`run` clamps a requested timeout above tools.RUN_TIMEOUT_MAX (1,800 seconds) to that ceiling and adds a line after `exit N` saying the timeout was clamped to 1800s. The default timeout stays 900, and the tool's description states the ceiling and how long output is shortened and saved"
    - "Every flow's steps get this, with or without `loop`. The existing tests in tests/test_tools.py, tests/test_loop.py, tests/test_agent_loop.py, tests/test_flows.py and tests/test_pipeline.py pass unmodified"
    - "docs/spec/04-spec.txt section 2.2 and docs/architecture.md describe the head, tail, marker, saved output and timeout ceiling in place of returning only the last 200 output lines, and the spec's `git_diff` paragraph in section 2.1 describes its marker"
    - "docs/sessions/ has this task's session log entry, as the project rules require"
  verification:
    - "uv run pytest -q tests/test_tools.py::test_a_long_run_output_keeps_head_and_tail_and_says_what_was_cut tests/test_tools.py::test_run_output_is_capped_in_characters tests/test_tools.py::test_a_cut_run_output_is_saved_readable_and_not_writable tests/test_tools.py::test_run_timeout_is_clamped_to_the_gate_limit tests/test_tools.py::test_a_cut_git_diff_says_so_and_saves_the_whole_diff"
    - "uv run pytest -q tests/test_pipeline.py::test_a_cut_run_output_is_kept_beside_the_transcript"
    - "uv run pytest -q tests/test_tools.py tests/test_loop.py tests/test_agent_loop.py tests/test_flows.py tests/test_pipeline.py"
  risk: medium
```

Planned test additions, all in `run-output-t01`: five tests in `tests/test_tools.py` and one in `tests/test_pipeline.py`, named in the verification commands and described under [Test Plan](#test-plan). Each filter selects exactly the named test, and every one fails before the change, so strict's red check has something to turn red.

### Risks

1. **An agent reads a large saved file whole and fills its context.** Without `trim`, `read_file` returns a whole file. **Action:** the marker tells the agent to grep the file or read a range, the saved file is only written when output was cut, and under `strict` `read_file` pages it 400 lines at a time.
2. **Saved output piles up in `$FACTORY_HOME`.** **Action:** a file is written only for a cut result (87 of 3,364 `run` calls on this board), beside transcripts that already accumulate. Deleting old runs' files is left to the same future cleanup as transcripts (see Notes).
3. **Conflicts with ready tasks that change the same files.** `security-review-t01` and `t02`, `steer-t02` and `external-evals-t01` also change `factory/agents.py` or `factory/pipeline.py`. **Action:** this task's change there is a few lines (a `Ctx` field, the guard's sources and two tool arguments), so whichever lands second rebases through the factory's conflict rework. `web-tools-t01`, the one other open task that changes `factory/tools.py`, now waits for this one.
4. **The clamp breaks a command that really needs longer.** **Action:** gate commands already stop at 1,800 seconds, so such a command would fail its gate anyway. Only 5 of 3,364 calls on this board asked for more. The result says the timeout was clamped, so the agent can split the command.
5. **Saved output exposes more than the transcript does.** **Action:** the file holds only what the sandboxed command printed, in a sandbox with a cleared environment and an empty `$HOME`. Before this change the same text reached the agent whenever it fit, and the transcript records every tool result.

---

## Background and Evidence

`run` returns `exit N` and the last 200 lines of the command's output (`factory/tools.py:167`, `r.output.splitlines()[-200:]`), with no sign that anything was cut. This has been unchanged since the first commit (`6c13cee`, 2026-10-12). `git_diff` returns `out[:60000]` (`factory/tools.py:113`), also without a sign. `read_file` under `trim` is the contrast: it returns at most 400 lines and ends with how many remain and the `start` to read on from (strict-flow-t01, #67).

The agent has no way to get the rest. Every `run` call starts a new bubblewrap sandbox with an empty `/tmp` (`factory/sandbox.py:70`), so redirecting output to a file in one call and reading it in the next doesn't work. Only the worktree survives, and writing logs there risks committing them.

Measured across this board's 457 transcripts on 2026-11-30:

| What | Count |
|---|---|
| `run` calls | 3,364 |
| Results cut at 200 lines | 87 (2.6%): 37 `git diff`/`show`/`log`, 20 `cat`/`sed`/`head`, 17 pytest, 13 other |
| Result size in characters | median 436, 99th percentile 14,874, largest 54,194, so the line cap doesn't bound size |
| Requested timeouts | 1,161 at 900, 41 at 1,800, 5 above 1,800 (2,400 and 3,600); 9 calls timed out |
| `read_file` calls capped at 400 lines | 414 of 10,093; the agent read on from the given `start` 123 times |

What agents did after a cut:
- **flow-tuning-t03 (build):** reran the failing test into `/tmp/t03-first.log` and printed its FAILURES section with `sed`, in one command, to see the start the tail had dropped.
- **land-t07 (build):** reran a cut test command on one test with `-vv`.
- **agent-flows-t04 (build 2):** read one `git diff` in three passes, `sed -n '60,340p'`, `'340,650p'` and `'650,957p'`, running the diff each time.

pytest prints its first failure, usually the cause, right after the progress line, and the summary at the end. A compiler prints its first error first. A tail keeps the summary and drops the cause. Keeping both ends, and the whole output in a file, serves both.

Gate commands run through the same sandbox with its default timeout, 1,800 seconds (`factory/sandbox.py`, `Bwrap.run`). The agent's `run` defaults to 900 seconds but accepts any value (`factory/tools.py:159`).

## Design

### Cut `run` results

`factory/tools.py` gains the limits `RUN_HEAD = 50`, `RUN_TAIL = 150`, `RUN_CHARS = 20_000`, `DIFF_CHARS = 60_000` and `RUN_TIMEOUT_MAX = 1800`. When output exceeds `RUN_HEAD + RUN_TAIL` lines or `RUN_CHARS` characters, the result is:

```
exit 1
<first 50 lines>
… 1,050 of 1,250 lines (48,210 characters) left out. Full output: /home/u/.local/share/factory/proj/transcripts/demo-t01/00042-build-1.out/run-001.txt. grep it or read_file a range.
<last 150 lines>
```

If the 200 kept lines are still over `RUN_CHARS`, the head keeps its first `RUN_CHARS // 4` characters and the tail its last `RUN_CHARS - RUN_CHARS // 4`, and the marker counts include what that removed. With no output directory, the marker's second sentence becomes `The full output was not kept.` Output within both limits is returned exactly as today.

### Cut `git_diff` results

```
<first 60,000 characters of the diff>
… 41,200 characters (1,130 lines) left out. Full diff: …/00043-review-1.out/diff-001.txt. grep it or read_file a range, or narrow the diff with path= or stat=True.
```

### Where the full output goes

```
$FACTORY_HOME/transcripts/demo-t01/
  00042-build-1.jsonl          the run's transcript (today)
  00042-build-1.out/           new: this agent run's cut output
    run-001.txt
    run-002.txt
  00043-review-1.jsonl
  00043-review-1.out/
    diff-001.txt
```

- `Ctx` gains `outputs: Callable[[], Path | None]`, defaulting to `lambda: None`. It is a callable, not a path, because the test, resolve and build steps build their context before `role()` opens the run's transcript (`factory/pipeline.py:483`, `530`, `570`, `651`). A path taken then would name the previous run's directory. `Ctx.record` reads `Pipeline.transcript` late for the same reason.
- `Pipeline.ctx` passes a method returning `self.transcript.with_suffix(".out")`, or `None` without a transcript.
- `LangChainRoles._kit` runs inside `role()`, so it calls `ctx.outputs()` once and passes the path to `run_tool` and `diff_tool`. Both share one counter, so files number in order within the agent run.
- `_guard` adds the same path to `PathGuard`'s read-only sources, so `read_file`, `list_dir` and `grep` reach the files. `check_write` still allows only the worktree.
- The directory is created on the first save.

The pipeline has no concurrent agent runs, so one `Pipeline.transcript` at a time is safe.

### Timeout ceiling

`run(command, timeout=900)` runs with `min(timeout, RUN_TIMEOUT_MAX)`. When it clamps, the line after `exit N` reads `timeout clamped to 1800s`. The tool description states the ceiling and the output handling, since the model reads it.

## Files Changed

| File | Change |
|---|---|
| `factory/tools.py` | Limits, the head/marker/tail cut, saving to the output directory, the timeout clamp, and both tools' descriptions |
| `factory/agents.py` | `Ctx.outputs`; `_kit` passes it to `run_tool` and `diff_tool`; `_guard` adds it to the readable sources |
| `factory/pipeline.py` | `Pipeline.ctx` sets `outputs` from the current transcript |
| `tests/test_tools.py` | Five new tests (below) |
| `tests/test_pipeline.py` | One new end-to-end test (below) |
| `docs/spec/04-spec.txt` | Sections 2.1 (`git_diff`) and 2.2 (`run`) describe the marker, saved output and ceiling |
| `docs/architecture.md` | The agent loop and sandbox sections describe cut output and where it is saved |
| `docs/sessions/` | The task's dated session log entry |

## Test Plan

### Unit tests

All in `tests/test_tools.py`, using `Unsandboxed` as the existing tests do:

- `test_a_long_run_output_keeps_head_and_tail_and_says_what_was_cut`: `seq 1 1000` returns lines 1–50 and 851–1000. The marker in between gives 800 lines left out of 1,000 and, with no output directory, says the full output was not kept.
- `test_run_output_is_capped_in_characters`: 300 lines of 1,000 characters each return at most `RUN_CHARS` characters besides the `exit` and marker lines, and the marker's character count matches what was removed.
- `test_a_cut_run_output_is_saved_readable_and_not_writable`: with an output directory, a cut result names `run-001.txt` in it, and a second cut names `run-002.txt`. The file holds the complete output, `read_file` and `grep` read it through a `PathGuard` with that directory as a source, and `write_file` to it is refused.
- `test_run_timeout_is_clamped_to_the_gate_limit`: a recording sandbox receives 1,800 for a requested 3,600 and the result says the timeout was clamped, while a requested 120 passes through unchanged with no note.
- `test_a_cut_git_diff_says_so_and_saves_the_whole_diff`: in a temporary git repository, a commit adding a file larger than `DIFF_CHARS` yields a result of the first `DIFF_CHARS` characters plus the marker, which names `diff-001.txt` holding the whole diff. A small diff is returned unchanged.

### End-to-end tests

- `tests/test_pipeline.py::test_a_cut_run_output_is_kept_beside_the_transcript` drives the real CLI with the scripted model. Its builder runs a command printing 1,000 lines. The build run's transcript (from the database) has a sibling `.out` directory with `run-001.txt` holding all 1,000 lines, and the transcript's tool result names that file. No other run's `.out` directory exists, which catches a context that took the plan run's transcript.

## Verification

- The three commands in the contract.
- By hand after merge: on the next factory run with a long test or diff, `factory transcript TASK --role build` shows a marker line, and the named file exists beside the transcript.

## Cross-Workstream Coordination

- **Depends on:** none.
- **Required by:** [web-tools](web-tools.md): `web-tools-t01` now waits for `run-output-t01`, since both change `factory/tools.py`. Its `web_fetch` already pages long pages with a "how to read on" line, matching this plan's marker.
- **Overlaps without ordering:** `security-review-t01`…`t04`, `steer-t02`, `steer-t03` and `external-evals-t01` change `factory/agents.py` or `factory/pipeline.py`. This task's lines there are few, and the factory's conflict rework handles whichever lands second.
- **Related:** [factory-spec](factory-spec.md) wrote `docs/spec/04-spec.txt`, which this task updates in place. [agent-loop-perf](agent-loop-perf.md) times agent runs, and fewer reruns after a cut should show up there.

## Notes / Out of Scope

- **stdout and stderr order.** `sandbox._exec` returns stdout followed by stderr (`factory/sandbox.py:113`), so interleaved output loses its order. Changing that affects how gates parse output, so it needs its own task.
- **Cleanup.** Neither transcripts nor saved output are ever deleted. A retention policy should cover both together.
- **Viewing.** The web page and `factory transcript` could link a marker's file. Leave that until agents and humans show they need it.
- **The default flow's reads.** Without `trim`, `read_file` still returns whole files. That is the trim loop's job, not this plan's.
