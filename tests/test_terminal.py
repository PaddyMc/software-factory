"""factory.terminal renders a Board as the plan's terminal layout (polish-t02).

The five samples of docs/plans/polish.md#terminal are the contract, and each is checked
character for character against a Board built with the values it shows. They are renders for a
terminal — colour, and the pull request number as an OSC 8 link — so the codes are stripped
before the comparison: a markdown sample cannot hold them. The rest of the file pins the plan's
rules for the style, the width, the links and the glyphs.

The interface these tests ask of factory/terminal.py:

    Style(colour, links, columns) and Style.detect(stream, no_color=False)
    status_view(board, style, name=..., now=...)            the status, quiet and narrow samples
    top_view(board, style, name=..., now=..., interval=2)   the top sample
    plan_view(db, board, plan, style)                        the plan sample

`plan_view` takes the database besides the Board: the Board carries each plan's cells and its
totals, but not the builds, costs, dependencies and pull request the plan sample shows per task.
`now` is the moment the ages and the top sample's update time are measured from.
"""

import datetime as dt
import os
import re

import pytest

from factory import board, terminal
from factory.contracts import parse_text
from factory.db import open_db

from conftest import plan_text

NOW = dt.datetime(2026, 12, 30, 12, 0, 0, tzinfo=dt.timezone.utc)
TOP_NOW = dt.datetime(2026, 12, 30, 21, 44, 3, tzinfo=dt.timezone.utc)
PROJECT = "software-factory"
PR = "https://github.test/pr/242"
PLAN_PATH = "docs/plans/security-review.md"
PUSH = "git push failed: Unable to read current working directory: No such file or directory"
PUSH_FULL = ("PipelineError: git push -q origin HEAD:refs/heads/dev: fatal: Unable to read "
             "current working directory: No such file or directory")

# The plan's five samples, transcribed from docs/plans/polish.md#terminal. The fixture
# check compares them with the plan; each is one view's exact output below.

STATUS_SAMPLE = (    # the status sample: 100 columns on a terminal, colour and links on
    "software-factory                               worker ● up 7m   land ✗ stopped   $9.42 of $100 today\n"
    "\n"
    "Needs you  3\n"
    "  ✗ landing               git push failed: Unable to read current working directory: No such f…  45m\n"
    "                          run factory land --watch\n"
    "  ✗ tag-gate-t02          Can't read the claim PR on factory/tag-gate-t02                         5h\n"
    "                          run factory run tag-gate-t02\n"
    "  ≠ evals-t09             Conflicts with dev                                                      6m\n"
    "                          run factory run evals-t09\n"
    "\n"
    "Running  2\n"
    "  ▶ external-evals-t05    Writing tests       ━━━━━━━━━━━━━━━─────   82 of 110           7m    $0.30\n"
    "  ▶ security-review-t05   Building            ━───────────────────    6 of 170           7m    $6.14\n"
    "\n"
    "Landing  1\n"
    "  ◆ security-review-t06   #242  after security-review-t05\n"
    "\n"
    "Next  1\n"
    "    agent-loop-perf-t05\n"
    "\n"
    "Plans  6 open, 25 finished\n"
    "    agent-loop-perf   ■■■■□        4 of 5                                                      $9.07\n"
    "    evals             ■■■■■■■■≠    8 of 9                                                     $41.34\n"
    "    external-evals    ■■■■▶·––––   4 of 10                                                    $17.76\n"
    "    security-review   ■■■■▶◆·      4 of 7                                                     $11.38\n"
    "    tag-gate          ■✗····       1 of 6                                                      $5.03\n"
    "    wiki              ·······      0 of 7\n"
    "\n"
    "factory status PLAN shows one plan, -v every task."
)

QUIET_SAMPLE = (    # the quiet sample: nothing needs you, one review running
    "software-factory                                   worker ● up 3h   land ● on   $41.10 of $100 today\n"
    "\n"
    "Nothing needs you.\n"
    "\n"
    "Running  1\n"
    "  ▶ evals-t09             Reviewing           ━━━━━━──────────────   31 of 110          52m    $1.90\n"
    "\n"
    "Plans  1 open, 30 finished\n"
    "    evals             ■■■■■■■■▶    8 of 9                                                     $41.34\n"
    "\n"
    "factory status PLAN shows one plan, -v every task."
)

NARROW_SAMPLE = (    # the narrow sample: the same board at 64 columns, the lights on their own line
    "software-factory\n"
    "worker ● up 7m   land ✗ stopped   $9.42 of $100 today\n"
    "\n"
    "Needs you  3\n"
    "  ✗ landing               git push failed: Unable to read…   45m\n"
    "                          run factory land --watch\n"
    "  ✗ tag-gate-t02          Can't read the claim PR on factor…  5h\n"
    "                          run factory run tag-gate-t02\n"
    "  ≠ evals-t09             Conflicts with dev                  6m\n"
    "                          run factory run evals-t09\n"
    "\n"
    "Running  2\n"
    "  ▶ external-evals-t05    Writing tests        82 of 110    7m    $0.30\n"
    "  ▶ security-review-t05   Building              6 of 170    7m    $6.14\n"
    "\n"
    "Landing  1\n"
    "  ◆ security-review-t06   #242  after security-review-t05\n"
    "\n"
    "Next  1\n"
    "    agent-loop-perf-t05\n"
    "\n"
    "Plans  6 open, 25 finished\n"
    "    agent-loop-perf   ■■■■□        4 of 5                  $9.07\n"
    "    evals             ■■■■■■■■≠    8 of 9                 $41.34\n"
    "    external-evals    ■■■■▶·––––   4 of 10                $17.76\n"
    "    security-review   ■■■■▶◆·      4 of 7                 $11.38\n"
    "    tag-gate          ■✗····       1 of 6                  $5.03\n"
    "    wiki              ·······      0 of 7"
)

PLAN_SAMPLE = (    # the plan sample: `factory status security-review`
    "security-review  4 of 7 merged                                                                $11.38\n"
    "docs/plans/security-review.md\n"
    "\n"
    "  ■ security-review-t01   merged                                                    1 build    $1.20\n"
    "  ■ security-review-t02   merged                                                    1 build    $1.60\n"
    "  ■ security-review-t03   merged                                                   2 builds    $1.05\n"
    "  ■ security-review-t04   merged                                                    1 build    $0.44\n"
    "  ▶ security-review-t05   building, 6 of 170 steps                                 2 builds    $6.14\n"
    "  ◆ security-review-t06   PR open  #242  after security-review-t05                  1 build    $0.61\n"
    "  · security-review-t07   waits for security-review-t06                                        $0.34\n"
    "\n"
    "■ merged  ▶ running  ◆ PR open  ≠ conflict  ! CI failing  ↺ changes requested\n"
    "✗ failed  □ ready  · waiting  – on hold"
)

TOP_SAMPLE = (    # the top sample: the running section with its agent lines, and the update line
    "Running  2\n"
    "  ▶ external-evals-t05    Writing tests       ━━━━━━━━━━━━━━━─────   82 of 110           7m    $0.30\n"
    "                          Running uv run pytest -q tests/test_external.py\n"
    "  ▶ security-review-t05   Building            ━───────────────────    6 of 170           7m    $6.14\n"
    "                          Thinking, quiet for 4m\n"
    "\n"
    "Updated 21:44:03, every 2s. Ctrl-C to leave."
)


# ---------------------------------------------------------------- styles, and the boards


class _Stream:
    """A stream that is a terminal when the test says so: what Style.detect looks at."""

    def __init__(self, tty=False):
        self._tty = tty

    def isatty(self):
        return self._tty


def on_a_terminal(columns=100):
    """The style of a terminal: colour, links, and that many columns."""
    return terminal.Style(colour=True, links=True, columns=columns)


def through_a_pipe(columns=100):
    """The style of a pipe: no colour, no links, and that many columns."""
    return terminal.Style(colour=False, links=False, columns=columns)


def visible(text):
    """What a terminal shows: the colour and hyperlink codes taken out."""
    return re.sub(r"\x1b\][^\x1b\x07]*(?:\x1b\\|\x07)|\x1b\[[0-9;?]*[A-Za-z]", "", text)


def _ago(minutes, base=NOW):
    """A stored timestamp: `minutes` before the moment the view is given."""
    return (base - dt.timedelta(minutes=minutes)).isoformat(timespec="seconds")


def _section(sample, heading):
    """One section of a sample: its heading and its lines, up to the next blank line."""
    lines = sample.splitlines()
    start = lines.index(heading)
    return lines[start:lines.index("", start)]


def status_board():
    """The Board the plan's status and narrow samples show: three needs, two running, one
    landing, one next, six open plans with the sample's marks, and twenty-five finished."""
    needs = [
        board.Need("landing", "bad", "Landing stopped", PUSH, PUSH_FULL,
                   "Watch the landing: `factory land --watch`.", "factory land --watch",
                   _ago(45), None, ()),
        board.Need("tag-gate-t02", "failed", "Read the claim pull request on factory/tag-gate-t02",
                   "Can't read the claim PR on factory/tag-gate-t02", "",
                   "Read `factory show tag-gate-t02`, then run `factory run tag-gate-t02`.",
                   "factory run tag-gate-t02", _ago(300), None, ()),
        board.Need("evals-t09", "conflict", "Resolve the conflicts with dev",
                   "Conflicts with dev", "",
                   "Run `factory run evals-t09` to resolve the conflict.",
                   "factory run evals-t09", _ago(6), None, ()),
    ]
    running = [
        board.Running("external-evals-t05", "Run the loop benchmarks", "Writing tests", 82, 110,
                      _ago(7), 90, 0.30, "Running uv run pytest -q tests/test_external.py", None),
        board.Running("security-review-t05", "Review the security of the web page", "Building",
                      6, 170, _ago(7), 240, 6.14, "Thinking", None),
    ]
    landing = [board.Landing("security-review-t06", PR, "242", "security-review-t05",
                             "behind dev (land replays it)")]
    plans = [
        board.Plan("agent-loop-perf", "docs/plans/agent-loop-perf.md",
                   tuple((f"agent-loop-perf-t0{n}", "merged") for n in range(1, 5)) +
                   (("agent-loop-perf-t05", "queued"),), 4, 9.07),
        board.Plan("evals", "docs/plans/evals.md",
                   tuple((f"evals-t0{n}", "merged") for n in range(1, 9)) +
                   (("evals-t09", "conflict"),), 8, 41.34),
        board.Plan("external-evals", "docs/plans/external-evals.md",
                   tuple((f"external-evals-t0{n}", "merged") for n in range(1, 5)) +
                   (("external-evals-t05", "building"), ("external-evals-t06", "queued")) +
                   tuple((f"external-evals-t0{n}", "abandoned") for n in range(7, 11)), 4, 17.76),
        board.Plan("security-review", PLAN_PATH,
                   tuple((f"security-review-t0{n}", "merged") for n in range(1, 5)) +
                   (("security-review-t05", "building"), ("security-review-t06", "pr_open"),
                    ("security-review-t07", "queued")), 4, 11.38),
        board.Plan("tag-gate", "docs/plans/tag-gate.md",
                   (("tag-gate-t01", "merged"), ("tag-gate-t02", "failed")) +
                   tuple((f"tag-gate-t0{n}", "queued") for n in range(3, 7)), 1, 5.03),
        board.Plan("wiki", "docs/plans/wiki.md",
                   tuple((f"wiki-t0{n}", "queued") for n in range(1, 8)), 0, 0.0),
    ]
    worker = board.Light("on", "Worker running", "waiting · 3 PRs wait for a merge: #87, #89, #93",
                         _ago(7))
    landing_light = board.Light("bad", "Landing stopped",
                                "devbox: stopped: PipelineError: git push -q …", _ago(45))
    return board.Board(worker, landing_light, 9.42, 100.0, needs, running, landing,
                       ["agent-loop-perf-t05"], plans, [f"finished-{n:02d}" for n in range(1, 26)])


def quiet_board():
    """The Board the plan's quiet sample shows: nothing needs you, one review running."""
    worker = board.Light("on", "Worker running", "waiting", _ago(180))
    landing_light = board.Light("on", "Landing on", "devbox: watching, last pass 40s ago", _ago(3600))
    running = [board.Running("evals-t09", "Run the evals", "Reviewing", 31, 110, _ago(52), 30,
                             1.90, "", None)]
    plan = board.Plan("evals", "docs/plans/evals.md",
                      tuple((f"evals-t0{n}", "merged") for n in range(1, 9)) +
                      (("evals-t09", "building"),), 8, 41.34)
    return board.Board(worker, landing_light, 41.10, 100.0, [], running, [], [],
                       [plan], [f"finished-{n:02d}" for n in range(1, 31)])


def top_board():
    """The Board the plan's top sample shows: only the two running tasks."""
    worker = board.Light("on", "Worker running", "waiting", _ago(7, TOP_NOW))
    running = [
        board.Running("external-evals-t05", "Run the loop benchmarks", "Writing tests", 82, 110,
                      _ago(7, TOP_NOW), 90, 0.30,
                      "Running uv run pytest -q tests/test_external.py", None),
        board.Running("security-review-t05", "Review the security of the web page", "Building",
                      6, 170, _ago(7, TOP_NOW), 240, 6.14, "Thinking", None),
    ]
    return board.Board(worker, None, 9.42, 100.0, [], running, [], [], [], [])


def _contract(task_id, deps=()):
    """One contract, as a plan's yaml block writes it."""
    return (f"- id: {task_id}\n"
            "  goal: \"Do the thing\"\n"
            "  spec_refs: []\n"
            f"  depends_on: [{', '.join(deps)}]\n"
            "  non_goals: []\n"
            "  acceptance: [\"done\"]\n"
            "  verification: [\"true\"]\n"
            "  risk: low\n")


def plan_db(home):
    """The security-review plan's stored tasks, with the builds, costs and pull request the
    plan sample shows: seven tasks, four merged, one building, one PR open, one waiting."""
    contracts = "".join(_contract(f"security-review-t0{n}",
                                 deps=["security-review-t06"] if n == 7 else [])
                        for n in range(1, 8))
    db = open_db(home)
    db.sync({t.id: t for t in parse_text(plan_text(contracts), PLAN_PATH)})
    for n, status, attempts, cost in (
            (1, "merged", 1, 1.20), (2, "merged", 1, 1.60), (3, "merged", 2, 1.05),
            (4, "merged", 1, 0.44), (5, "building", 2, 6.14), (6, "pr_open", 1, 0.61),
            (7, "queued", 0, 0.34)):
        db.update(f"security-review-t0{n}", status=status, attempts=attempts, cost_usd=cost)
    db.update("security-review-t05", progress="build#2 step 6/170", pid=os.getpid(),
              started_at=_ago(7))
    db.update("security-review-t06", pr_url=PR, stacked_on="security-review-t05")
    return db


def plan_board():
    """The Board the plan sample's heading and running task come from."""
    cells = tuple((f"security-review-t0{n}", status) for n, status in (
        (1, "merged"), (2, "merged"), (3, "merged"), (4, "merged"), (5, "building"),
        (6, "pr_open"), (7, "queued")))
    plan = board.Plan("security-review", PLAN_PATH, cells, 4, 11.38)
    running = [board.Running("security-review-t05", "Review the security of the web page",
                             "Building", 6, 170, _ago(7), 240, 6.14, "Thinking", None)]
    worker = board.Light("on", "Worker running", "waiting", _ago(7))
    return board.Board(worker, None, 11.38, 100.0, [], running, [], [], [plan], [])


def _colour_env(monkeypatch, **changes):
    """Only the colour variables the test sets, nothing inherited from the shell."""
    for name in ("NO_COLOR", "COLUMNS", "TERM", "CLICOLOR", "CLICOLOR_FORCE"):
        monkeypatch.delenv(name, raising=False)
    for name, value in changes.items():
        monkeypatch.setenv(name, value)


# ---------------------------------------------------------------- the plan's samples


def test_status_view_prints_the_plan_s_status_sample():
    out = terminal.status_view(status_board(), on_a_terminal(100), name=PROJECT, now=NOW)
    assert "\x1b" in out                      # a terminal has colour, and the number is a link
    assert visible(out) == STATUS_SAMPLE


def test_status_view_prints_the_plan_s_quiet_sample():
    out = terminal.status_view(quiet_board(), on_a_terminal(100), name=PROJECT, now=NOW)
    assert "\x1b" in out
    assert visible(out) == QUIET_SAMPLE


def test_status_view_prints_the_plan_s_narrow_sample_at_64_columns():
    out = terminal.status_view(status_board(), on_a_terminal(64), name=PROJECT, now=NOW)
    assert visible(out) == NARROW_SAMPLE


def test_top_view_prints_the_plan_s_top_sample():
    out = terminal.top_view(top_board(), on_a_terminal(100), name=PROJECT, now=TOP_NOW)
    assert "\x1b" in out
    text = visible(out)
    running = TOP_SAMPLE[:TOP_SAMPLE.index("\n\nUpdated")]
    assert running in text                # the two tasks, each with its agent's line under it
    assert text.endswith("\n\nUpdated 21:44:03, every 2s. Ctrl-C to leave.")


def test_top_view_is_the_same_view_with_one_more_line_per_running_task():
    out = terminal.top_view(status_board(), on_a_terminal(100), name=PROJECT, now=NOW)
    text = visible(out)
    assert "\n".join(_section(STATUS_SAMPLE, "Needs you  3")) in text
    for line in _section(STATUS_SAMPLE, "Running  2")[1:]:
        assert line in text          # the same task lines, with one more line under each
    assert "Running uv run pytest -q tests/test_external.py" in text
    assert "Thinking, quiet for 4m" in text


def test_plan_view_prints_the_plan_s_plan_sample(home):
    out = terminal.plan_view(plan_db(home), plan_board(), "security-review", on_a_terminal(100))
    assert "\x1b" in out                      # the pull request number is a link
    assert visible(out) == PLAN_SAMPLE


# ---------------------------------------------------------------- Style.detect


def test_style_detect_reads_the_stream_the_environment_and_no_color(monkeypatch):
    _colour_env(monkeypatch, TERM="xterm-256color", COLUMNS="200")
    style = terminal.Style.detect(_Stream(tty=True))
    assert (style.colour, style.links) == (True, True)
    assert style.columns == 110                     # the terminal's columns, capped at 110
    _colour_env(monkeypatch, TERM="xterm-256color", COLUMNS="64")
    assert terminal.Style.detect(_Stream(tty=True)).columns == 64
    _colour_env(monkeypatch, TERM="xterm-256color", COLUMNS="12")
    assert terminal.Style.detect(_Stream(tty=True)).columns == 40   # and 40 at least

    _colour_env(monkeypatch, TERM="xterm-256color", COLUMNS="200")
    piped = terminal.Style.detect(_Stream())        # not a terminal: no colour, no links, 100 wide
    assert piped == terminal.Style(colour=False, links=False, columns=100)

    for env, no_color in (
            ({"NO_COLOR": "1"}, False),     # NO_COLOR, set and not empty
            ({"TERM": "dumb"}, False),     # a dumb terminal has no colour
            ({}, True),                     # --no-color
    ):
        _colour_env(monkeypatch, COLUMNS="80", **{"TERM": "xterm-256color", **env})
        style = terminal.Style.detect(_Stream(tty=True), no_color=no_color)
        assert (style.colour, style.links, style.columns) == (False, False, 80)

    _colour_env(monkeypatch, TERM="xterm-256color", NO_COLOR="", COLUMNS="80")
    style = terminal.Style.detect(_Stream(tty=True))    # an empty NO_COLOR keeps colour
    assert (style.colour, style.links, style.columns) == (True, True, 80)


def test_a_style_without_colour_prints_no_escape_byte(monkeypatch):
    """Colour off means no escape byte at all: colour, dim and hyperlink alike."""
    _colour_env(monkeypatch, TERM="xterm-256color", COLUMNS="80")
    styles = [terminal.Style.detect(_Stream()),                       # piped
              terminal.Style.detect(_Stream(tty=True), no_color=True)]
    _colour_env(monkeypatch, TERM="xterm-256color", NO_COLOR="1", COLUMNS="80")
    styles.append(terminal.Style.detect(_Stream(tty=True)))
    _colour_env(monkeypatch, TERM="dumb", COLUMNS="80")
    styles.append(terminal.Style.detect(_Stream(tty=True)))
    for style in styles:
        assert not style.colour and not style.links
        out = terminal.status_view(status_board(), style, name=PROJECT, now=NOW)
        assert "\x1b" not in out
        assert f"#242 {PR}" in out           # the number is followed by its address instead


def test_a_pull_request_number_is_an_osc8_link_on_a_terminal(home):
    link = f"\x1b]8;;{PR}\x1b\\#242\x1b]8;;\x1b\\"
    out = terminal.status_view(status_board(), on_a_terminal(100), name=PROJECT, now=NOW)
    assert link in out
    assert link in terminal.plan_view(plan_db(home), plan_board(), "security-review",
                                      on_a_terminal(100))
    plain = terminal.plan_view(plan_db(home), plan_board(), "security-review", through_a_pipe())
    assert f"#242 {PR}" in plain and "\x1b" not in plain


# ---------------------------------------------------------------- width


@pytest.mark.parametrize("columns", range(40, 201))
def test_the_layout_fits_the_terminal_s_columns_capped_at_110(monkeypatch, columns):
    """On a terminal, its columns up to 110 and 40 at least: the cut text sits at the right
    edge, and no line runs wider than the plan's own narrow layout, whose id, command, count
    and cost columns are never cut."""
    _colour_env(monkeypatch, TERM="xterm-256color", COLUMNS=str(columns))
    style = terminal.Style.detect(_Stream(tty=True))
    edge = min(max(columns, 40), 110)
    assert style.columns == edge
    out = terminal.status_view(status_board(), style, name=PROJECT, now=NOW)
    lines = [visible(line) for line in out.splitlines()]
    widest = max(len(line) for line in NARROW_SAMPLE.splitlines())
    assert max(len(line) for line in lines) <= max(edge, widest)
    assert any(len(line) == edge for line in lines)   # the layout is really this wide


def test_a_pipe_lays_out_100_columns_and_cuts_nothing(monkeypatch):
    _colour_env(monkeypatch, TERM="xterm-256color", COLUMNS="200")   # a pipe ignores the terminal
    style = terminal.Style.detect(_Stream())
    assert style == terminal.Style(colour=False, links=False, columns=100)
    out = terminal.status_view(status_board(), style, name=PROJECT, now=NOW)
    lines = out.splitlines()
    assert "\x1b" not in out
    assert all(len(line) <= 100 for line in lines)
    assert any(len(line) == 100 for line in lines)      # the layout is 100 wide
    assert f"#242 {PR}" in out                          # the address, in full
    assert " ".join(PUSH.split()) in " ".join(out.split())   # no reason is cut
    for command in ("run factory land --watch", "run factory run tag-gate-t02",
                   "run factory run evals-t09"):
        assert command in out                            # and no command is cut


def test_running_tasks_have_a_progress_bar_only_when_the_columns_allow_it():
    wide = terminal.status_view(status_board(), on_a_terminal(100), name=PROJECT, now=NOW)
    narrow = terminal.status_view(status_board(), on_a_terminal(64), name=PROJECT, now=NOW)
    bar = [line for line in visible(wide).splitlines() if "external-evals-t05" in line][0]
    assert "━" in bar and "─" in bar                      # the bar is drawn on a wide terminal
    assert "━" not in narrow                              # and goes when the columns run out


# ---------------------------------------------------------------- glyphs


def test_every_task_state_has_its_own_glyph():
    """One glyph per state, in the plan's table, so the board reads without colour."""
    cells = (("g-t01", "merged"), ("g-t02", "building"), ("g-t03", "pr_open"),
             ("g-t04", "conflict"), ("g-t05", "ci_failed"), ("g-t06", "changes_requested"),
             ("g-t07", "failed"), ("g-t08", "queued"), ("g-t09", "queued"), ("g-t10", "abandoned"))
    plan = board.Plan("glyphs", "docs/plans/glyphs.md", cells, 1, 0.0)
    worker = board.Light("on", "Worker running", "", _ago(7))
    b = board.Board(worker, None, 9.42, 100.0, [], [], [], ["g-t08"], [plan], [])
    marks = "■▶◆≠!↺✗□·–"
    for style in (on_a_terminal(100), through_a_pipe(100)):
        out = terminal.status_view(b, style, name=PROJECT, now=NOW)
        line = [line for line in visible(out).splitlines() if line.startswith("    glyphs ")][0]
        assert line[22:32] == marks     # merged, running, PR open, conflict, CI, review, failed,
                                        # ready, waiting, on hold — with colour and without


def test_every_need_has_its_own_glyph():
    needs = [
        board.Need("trunk", "bad", "The trunk is red", "The trunk is red at dev", "",
                   "Open the failed checks.", "", _ago(90), PR, ()),
        board.Need("landing", "bad", "Landing stopped", PUSH, PUSH_FULL,
                   "Watch the landing: `factory land --watch`.", "factory land --watch",
                   _ago(45), None, ()),
        board.Need("failed-t01", "failed", "Do the thing", "The build failed", "",
                   "Run `factory run failed-t01`.", "factory run failed-t01", _ago(30), None, ()),
        board.Need("gone-t01", "gone", "Do the thing", "Its process ended without a result", "",
                   "Run `factory status --refresh`.", "factory status --refresh", _ago(25), None, ()),
        board.Need("conflict-t01", "conflict", "Do the thing", "Conflicts with dev", "",
                   "Run `factory run conflict-t01`.", "factory run conflict-t01", _ago(20), None, ()),
        board.Need("ci-t01", "ci_failed", "Do the thing", "Unit tests failed", "",
                   "Run `factory run ci-t01`.", "factory run ci-t01", _ago(15), None, ()),
        board.Need("review-t01", "changes_requested", "Do the thing", "A review asked for changes",
                   "", "Run `factory run review-t01`.", "factory run review-t01", _ago(10), None, ()),
        board.Need("pr-t01", "you", "Do the thing", "Every gate passed. Merging is your approval.",
                   "", "Review and merge pull request #9.", "", _ago(5), PR, ("stacked-t09",)),
        board.Need("pr-t02", "pr_open", "Do the thing", "Every gate passed. Merging is your approval.",
                   "", "Review and merge pull request #8.", "", _ago(4), PR, ()),
    ]
    worker = board.Light("on", "Worker running", "", _ago(7))
    b = board.Board(worker, None, 9.42, 100.0, needs, [], [], [], [], [])
    out = terminal.status_view(b, through_a_pipe(100), name=PROJECT, now=NOW)
    marks = {match.group(2): match.group(1) for match in
             (re.match(r"  (\S) (\S+)", line) for line in out.splitlines()) if match}
    assert marks == {"trunk": "✗", "landing": "✗", "failed-t01": "✗", "gone-t01": "✗",
                     "conflict-t01": "≠", "ci-t01": "!", "review-t01": "↺",
                     "pr-t01": "◆", "pr-t02": "◆"}


def test_a_light_that_is_off_is_a_dim_ring():
    b = board.Board(board.Light("off", "Worker off", "", None),
                    board.Light("off", "Landing off", "", None), 9.42, 100.0, [], [], [], [], [], [])
    out = terminal.status_view(b, through_a_pipe(100), name=PROJECT, now=NOW)
    assert "worker ○ off   land ○ off   $9.42 of $100 today" in out


def test_a_next_step_that_is_not_a_command_is_its_sentence():
    """A pull request that needs a person: its sentence under the reason, and what it holds
    up after it."""
    need = board.Need("pr-t01", "you", "Do the thing", "Every gate passed. Merging is your approval.",
                      "", "Review and merge pull request #9.", "", _ago(5), PR, ("stacked-t09",))
    b = board.Board(board.Light("on", "Worker running", "", _ago(7)), None, 9.42, 100.0,
                    [need], [], [], [], [], [])
    out = terminal.status_view(b, through_a_pipe(100), name=PROJECT, now=NOW)
    assert "\n" + " " * 26 + "Review and merge pull request #9." in out
    assert "Holds up: stacked-t09" in out
