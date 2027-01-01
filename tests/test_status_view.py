"""Plain `factory status` prints the board's view: the worker and land lights with the spend,
then what needs you with the command to run, running, landing, next and one line per open plan
(docs/plans/polish.md#terminal)."""

import datetime as dt
import json
import os
import re
import sys

from factory import board, claims, terminal
from factory.cli import main
from factory.db import open_db

from test_status import _claim
from test_status_land import PR, _open_prs, _worker, land_repo
from test_web import _board, _contract
from test_web_land import H1, H2, _cache, _instance, _now, _record

# the style a pipe gets: no colour, no links, 100 columns
PIPE = terminal.Style(colour=False, links=False, columns=100)
LAST_LINE = "factory status PLAN shows one plan, -v every task."


def _view(home, land):
    """The view of the board under FACTORY_HOME, as the renderer prints it when piped."""
    now = dt.datetime.now(dt.timezone.utc)
    return terminal.status_view(board.load(open_db(home), home, land, now), PIPE)


def _body(out):
    """Everything the view prints after its header, whatever name the project carries."""
    return out.split("\n\n", 1)[1]


def _needs_a_run_board(home):
    """Two pull requests land holds records for, a queued task, and a landing that stopped."""
    db = _open_prs(home, [("demo-t01", "pr_open", PR[1], H1),
                          ("demo-t02", "pr_open", PR[2], H2),
                          ("demo-t03", "queued", None, None)])
    you = _record("demo-t01", H1, "you", "review", pr_url=PR[1], logins="alice")
    ready = _record("demo-t02", H2, "ready", reason="Every gate passed. Merging is your approval.",
                    pr_url=PR[2])
    stopped = _instance("laptop", "laptop", checked=-7230, stopped_at=_now(-7200),
                        stop_reason="PipelineError: git worktree add failed\n"
                                    "fatal: could not lock config file .git/config: File exists\n"
                                    "and a third line nobody asked for")
    _cache(db, tasks=[("demo-t01", you), ("demo-t02", ready)], instances=[("laptop", stopped)])
    _worker(home)
    db.close()


def test_plain_status_prints_the_boards_view(home, land_repo, capsys):
    """Plain `factory status` prints terminal.status_view of the board, with land: configured."""
    _needs_a_run_board(home)

    assert main(["status"]) == 0
    out = capsys.readouterr().out
    view = _view(home, True)
    assert _body(out) == _body(view) + "\n"
    header = out.splitlines()[0]
    assert re.search(r"worker ● up \d+[smhd]   land ✗ stopped   \$0\.00 of \$100 today$", header)
    assert out.splitlines()[-1] == LAST_LINE


def test_plain_status_prints_the_view_without_land(home, tmp_path, monkeypatch, capsys):
    """The same board without land: configured prints the same view, and no land light."""
    db = _open_prs(home, [("demo-t01", "pr_open", PR[1], H1),
                          ("demo-t02", "pr_open", PR[2], H2),
                          ("demo-t03", "queued", None, None)])
    _worker(home)
    db.close()
    monkeypatch.chdir(tmp_path)      # no .factory/config.yaml here: land is not configured

    assert main(["status"]) == 0
    out = capsys.readouterr().out
    view = _view(home, False)
    assert _body(out) == _body(view) + "\n"
    header = out.splitlines()[0]
    assert re.search(r"worker ● up \d+[smhd]   \$0\.00 of \$100 today$", header)
    assert "land" not in header


def test_a_stopped_landing_is_one_entry_of_two_lines(home, land_repo, capsys):
    """A stopped landing is one Needs you entry — its reason, then the command to run — however
    many lines its recorded error has."""
    db = _open_prs(home, [("demo-t01", "queued", None, None)])
    stopped = _instance("laptop", "laptop", checked=-7230, stopped_at=_now(-7200),
                        stop_reason="PipelineError: git worktree add failed\n"
                                    "fatal: could not lock config file .git/config: File exists\n"
                                    "and a third line nobody asked for")
    _cache(db, instances=[("laptop", stopped)])
    _worker(home)
    db.close()

    assert main(["status"]) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    start = lines.index("Needs you  1")
    key = f"  ✗ {'landing':<22}"
    width = PIPE.columns - len(key) - len("  2h")
    assert lines[start + 1] == key + "git worktree add failed".ljust(width) + "  2h"
    assert lines[start + 2] == " " * 26 + "run factory land --watch"
    assert out.count("run factory land --watch") == 1          # the entry appears once
    assert "fatal: could not lock config file" not in out     # only the error's first line
    assert "and a third line nobody asked for" not in out
    assert out.splitlines()[-1] == LAST_LINE


def test_a_failed_task_without_a_pr_needs_a_run(home, tmp_path, monkeypatch, capsys):
    """A failed task with no pull request appears under Needs you with `factory run` and its id."""
    db = _board(home, [_contract("demo-t01")])
    db.update("demo-t01", status="failed", note="gates failed\nsee the report")
    db.close()
    monkeypatch.chdir(tmp_path)

    assert main(["status"]) == 0
    lines = capsys.readouterr().out.splitlines()
    start = lines.index("Needs you  1")
    assert lines[start + 1].rstrip() == f"  ✗ {'demo-t01':<22}Gates failed"
    assert lines[start + 2] == " " * 26 + "run factory run demo-t01"
    assert "Review and merge" not in "\n".join(lines)     # it has no pull request to point at


def test_plain_status_prints_no_colour_unless_the_terminal_wants_it(home, land_repo, capsys, monkeypatch):
    """A terminal is painted; --no-color, NO_COLOR and a pipe print no escape byte."""
    db = _open_prs(home, [("demo-t01", "queued", None, None)])
    _worker(home)
    db.close()
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("COLUMNS", "100")

    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    assert main(["status"]) == 0
    assert "\x1b" in capsys.readouterr().out                # a terminal gets colour

    assert main(["status", "--no-color"]) == 0
    assert "\x1b" not in capsys.readouterr().out

    monkeypatch.setenv("NO_COLOR", "1")
    assert main(["status"]) == 0
    assert "\x1b" not in capsys.readouterr().out

    monkeypatch.delenv("NO_COLOR")
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)
    assert main(["status"]) == 0
    assert "\x1b" not in capsys.readouterr().out           # a pipe never gets colour


def test_an_empty_board_says_no_tasks_yet(home, tmp_path, monkeypatch, capsys):
    """A board with no tasks says so, and names `factory sync`."""
    open_db(home).close()
    monkeypatch.chdir(tmp_path)

    assert main(["status"]) == 0
    out = capsys.readouterr().out
    assert "No tasks yet." in out
    assert "factory sync" in out


def test_json_rows_keep_their_fields(home, land_repo, capsys):
    """`factory status --json` keeps its rows and fields, including detail and land."""
    db = _open_prs(home, [("demo-t01", "pr_open", PR[1], H1), ("demo-t02", "queued", None, None)])
    you = _record("demo-t01", H1, "you", "review", pr_url=PR[1], logins="alice")
    _cache(db, tasks=[("demo-t01", you)], instances=[("devbox", _instance("devbox", "devbox"))])
    db.close()

    assert main(["status", "--json"]) == 0
    rows = {row["id"]: row for row in json.loads(capsys.readouterr().out)}
    assert set(rows) == {"demo-t01", "demo-t02"}
    assert all("detail" in row for row in rows.values())
    assert rows["demo-t01"]["pr_url"] == PR[1]
    assert rows["demo-t01"]["land"]["state"] == "you"
    assert rows["demo-t01"]["land"]["head"] == H1
    assert "land" not in rows["demo-t02"]


def _fixture_check():
    """Run outside pytest: the boards these tests build render the lines the tests assert on."""
    import tempfile
    from pathlib import Path

    root = Path(tempfile.mkdtemp(prefix="status-view-"))
    os.environ["FACTORY_HOME"] = str(root / "home")
    (root / "home").mkdir()
    os.chdir(root)

    _needs_a_run_board(root / "home")
    view = _view(root / "home", True)
    assert "Needs you  2" in view
    key = f"  ✗ {'landing':<22}"
    assert key + "git worktree add failed" in view
    assert view.count("run factory land --watch") == 1
    assert "fatal: could not lock config file" not in view

    root = Path(tempfile.mkdtemp(prefix="status-view-"))
    os.environ["FACTORY_HOME"] = str(root / "home")
    (root / "home").mkdir()
    db = _board(root / "home", [_contract("demo-t01")])
    db.update("demo-t01", status="failed", note="gates failed\nsee the report")
    db.close()
    view = _view(root / "home", False)
    assert f"  ✗ {'demo-t01':<22}Gates failed" in view
    assert " " * 26 + "run factory run demo-t01" in view

    root = Path(tempfile.mkdtemp(prefix="status-view-"))
    os.environ["FACTORY_HOME"] = str(root / "home")
    (root / "home").mkdir()
    db = _board(root / "home", [_contract("demo-t01")])
    db.update("demo-t01", status="queued", claim=_claim())
    db.close()
    view = _view(root / "home", False)
    assert "Running  1" in view and "  ▶ demo-t01" in view
    print("status-view fixtures render the needs, the landing stop and the claims")
