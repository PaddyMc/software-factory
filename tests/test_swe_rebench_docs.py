"""external-evals-t05: the docs take a reader from an empty machine to a re-graded SWE-rebench
run — docs/swe-rebench.md is the runbook, and the architecture, the reference, NEXT.md and the
factory-ops skill describe the SWE-rebench month beside it.

The runbook and the reference have to name every option of `factory bench prepare` and `factory
bench export`, and those options are read from the CLI's own argument parser, so an option added
later has to reach the docs for these tests to stay green."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

import pytest

from factory import cli

PACKAGE = Path(__file__).resolve().parent.parent / "factory"
REPO = PACKAGE.parent


def _doc(name: str) -> str:
    """One of the factory's own docs: they describe what the factory does."""
    return (REPO / "docs" / name).read_text()


def _runbook() -> str:
    """docs/swe-rebench.md: the path from an empty machine to a re-graded run."""
    path = REPO / "docs" / "swe-rebench.md"
    assert path.is_file(), "docs/swe-rebench.md does not exist"
    return path.read_text()


def _section(text: str, heading: str) -> str:
    """A markdown section: the text under `heading`, up to the next heading of the same or higher level."""
    level = len(heading) - len(heading.lstrip("#"))
    _, found, rest = text.partition("\n" + heading + "\n")
    assert found, f"no {heading!r} heading"
    lines = []
    for line in rest.splitlines():
        if line.strip() == "---" or re.match(rf"^#{{1,{level}}} ", line):
            break
        lines.append(line)
    return "\n".join(lines)


def _table(text: str) -> list[str]:
    """The first markdown table in `text`, its header row included."""
    rows = []
    for line in text.splitlines():
        if line.startswith("|"):
            rows.append(line)
        elif rows:
            break
    assert rows, "no markdown table"
    return rows


def _evaluating_flows() -> str:
    """The architecture's bench section, where the factory describes what it measures."""
    return _section(_doc("architecture.md"), "## Evaluating flows (factory bench)")


# The docs name what the CLI's argument parser actually defines, so the options are read from the
# parser `factory.cli.main` builds, not from a hand-copied list of flags.


class _ParserBuilt(Exception):
    """Stops factory.cli.main once its argument parser is built, before anything runs."""


def _cli_parser(monkeypatch) -> argparse.ArgumentParser:
    """The argument parser `factory.cli.main` builds for one invocation."""
    parsers: list[argparse.ArgumentParser] = []

    def capture(self, *args, **kwargs):
        parsers.append(self)
        raise _ParserBuilt

    monkeypatch.setattr(argparse.ArgumentParser, "parse_args", capture)
    with pytest.raises(_ParserBuilt):
        cli.main(["bench"])
    return parsers[0]


def _subcommands(parser: argparse.ArgumentParser) -> dict:
    """A parser's subcommands: name → the subcommand's argument parser."""
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return action.choices
    return {}


def _bench_subparser(monkeypatch, name: str) -> argparse.ArgumentParser:
    """The argument parser of `factory bench NAME`."""
    top = _subcommands(_cli_parser(monkeypatch))
    assert "bench" in top, "the CLI has no `factory bench` command"
    bench = _subcommands(top["bench"])
    assert name in bench, f"`factory bench` has no {name} subcommand"
    return bench[name]


def _argument_names(parser: argparse.ArgumentParser) -> list[str]:
    """Every argument `parser` defines, as its usage line prints it: each flag of an option, the
    metavar of a positional."""
    names = []
    for action in parser._actions:
        if isinstance(action, (argparse._HelpAction, argparse._SubParsersAction)):
            continue                      # --help is on every parser; subcommands aren't options
        names.extend(action.option_strings or [action.metavar or action.dest.upper()])
    return names


def _unnamed(text: str, names: list[str]) -> list[str]:
    """The names `text` doesn't name: each must appear as its own token, never inside a longer one."""
    return [name for name in names
            if not re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", text)]


def test_the_runbook_names_every_prepare_and_export_option(monkeypatch):
    """docs/swe-rebench.md is the runbook an operator follows through a SWE-rebench month, so it
    names every option of `factory bench prepare` and `factory bench export` — read from the CLI's
    argument parser, so an option added later has to reach the runbook too."""
    text = _runbook()
    for subcommand in ("prepare", "export"):
        names = _argument_names(_bench_subparser(monkeypatch, subcommand))
        assert names, f"`factory bench {subcommand}` defines no arguments"
        missing = _unnamed(text, names)
        assert not missing, (f"docs/swe-rebench.md doesn't name every `factory bench {subcommand}` "
                             f"option: missing {', '.join(missing)}")


def test_the_reference_names_the_docker_sandbox_keys():
    """A swe-rebench case runs in a Docker container of the image its `sandbox.image` key names, with
    the worktree also mounted at `sandbox.mount`: the reference documents both keys beside the rest
    of the sandbox settings."""
    rows = _table(_section(_doc("reference.md"), "## Configure a project"))
    for key in ("sandbox.image", "sandbox.mount"):
        assert any(re.search(rf"`{re.escape(key)}`", row) for row in rows), \
            f"the settings table has no `{key}` row"


# The runbook's stages, in the order the contract fixes. Each pattern matches only its own stage's
# text, so the first match of each stage has to come after the one before it.
_STAGES = [
    ("what SWE-rebench measures and why it was chosen", r"SWE-rebench"),
    ("the host it needs (x86_64, Docker, the disk the month's images take)", r"x86[-_]64"),
    ("exporting one month of nebius/SWE-rebench-leaderboard to JSONL", r"load_dataset|to_json"),
    ("prepare and reading prepare.json", r"prepare\.json"),
    ("a dry run", r"--dry-run"),
    ("the run with --max-cost", r"--max-cost"),
    ("report", r"bench report"),
    ("export and re-grading the export with SWE-rebench's SWE-bench fork",
     r"SWE-bench[- ]fork|SWE-rebench/SWE-bench|fork of SWE-bench"),
    ("removing the month's images", r"\brmi\b|prune|docker image\s+rm"),
    ("what the number can and can't be compared with",
     r"cannot be compar|can.t be compar|don.t compar|isn.t compar|not compar\w*|what the number"),
]


def test_the_runbook_covers_the_month_in_order():
    """docs/swe-rebench.md takes a reader from an empty machine to a re-graded SWE-rebench run,
    covering — in order — what SWE-rebench measures and why it was chosen; the host it needs
    (x86_64, Docker, the disk the month's images take); exporting one month of
    nebius/SWE-rebench-leaderboard to JSONL with the datasets library; prepare and reading
    prepare.json; a dry run; the run with --max-cost; report; export and re-grading the export with
    SWE-rebench's SWE-bench fork; removing the month's images; and what the number can and can't be
    compared with."""
    text = _runbook()

    # Every stage is covered, and the stages run in the contract's order.
    starts = []
    for stage, pattern in _STAGES:
        found = re.search(pattern, text, re.I)
        assert found, f"docs/swe-rebench.md doesn't cover {stage}"
        starts.append((found.start(), stage))
    for (at, stage), (next_at, next_stage) in zip(starts, starts[1:]):
        assert next_at > at, \
            f"docs/swe-rebench.md covers {next_stage} before {stage}: the stages are out of order"

    # What SWE-rebench measures, and why this benchmark was chosen over the others.
    assert re.search(r"measur\w*|scor\w*|evaluat\w*|resolv\w*|benchmark", text, re.I), \
        "the runbook doesn't say what SWE-rebench measures"
    assert re.search(r"contaminat\w*|training|cutoff|fresh\w*|newest|postdat\w*|leaderboard"
                     r"|real GitHub", text, re.I), \
        "the runbook doesn't say why SWE-rebench was chosen"

    # The host it needs: Docker on x86_64, and the disk a month of images takes.
    assert re.search(r"\bdocker\b", text, re.I), "the runbook doesn't say the host needs Docker"
    assert re.search(r"\d+\s*(?:GB|TB)\b|\bdisk\b|free space|\bstorage\b", text, re.I), \
        "the runbook doesn't say the disk the month's images take"

    # The export of one month of the leaderboard dataset, with the datasets library, as JSONL.
    assert re.search(r"nebius/SWE-rebench-leaderboard", text, re.I), \
        "the runbook doesn't export the nebius/SWE-rebench-leaderboard dataset"
    assert re.search(r"\bdatasets\b", text, re.I), \
        "the runbook doesn't export with the datasets library"
    assert re.search(r"\bjsonl\b", text, re.I), "the runbook doesn't export to JSONL"

    # The commands the runbook runs, and the re-grade of what it exports.
    for command in ("factory bench prepare", "factory bench run", "factory bench report",
                    "factory bench export"):
        assert command in text, f"the runbook doesn't run `{command}`"
    assert re.search(r"re-grad\w*", text, re.I), "the runbook doesn't re-grade its export"
    assert re.search(r"can be compar\w*|comparable", text, re.I), \
        "the runbook doesn't say what the number can be compared with"


def test_the_architecture_describes_swe_rebench_cases():
    """The architecture's Evaluating flows section describes the SWE-rebench month: swe-rebench
    cases (one month of the leaderboard), their grading as SWE-bench grades it, the check that
    drops a case the factory's sandbox can't run, the Docker sandbox the cases run in, and it links
    the runbook."""
    body = _evaluating_flows()

    # Swe-rebench cases: one month of the leaderboard dataset, a case kind of their own.
    assert re.search(r"swe-rebench", body, re.I), "the section doesn't describe swe-rebench cases"
    assert re.search(r"leaderboard|month", body, re.I), \
        "the section doesn't say the cases are one month of the leaderboard"

    # Their grading: as SWE-bench grades, a cell resolved only when every listed test passes.
    assert re.search(r"SWE-bench", body, re.I), \
        "the section doesn't grade swe-rebench cells as SWE-bench grades them"
    assert re.search(r"resolv", body, re.I), "the section doesn't name the resolved grade"

    # Their check: the gold check, which drops a case whose gold patch doesn't resolve.
    assert re.search(r"\bgold\b", body, re.I), "the section doesn't cover the swe-rebench checks"
    assert re.search(r"drop\w*", body, re.I), \
        "the section doesn't say the checks drop unusable cases"

    # The Docker sandbox the cases run in, and the runbook itself.
    assert re.search(r"\bdocker\b", body, re.I), \
        "the section doesn't describe the Docker sandbox the cases run in"
    assert "swe-rebench.md" in body, "the section doesn't link docs/swe-rebench.md"


def test_the_reference_documents_the_swe_rebench_month(monkeypatch):
    """The reference covers the SWE-rebench month: `factory bench prepare` and `factory bench
    export` with every option (read from the CLI's argument parser, as in the runbook), the
    `swe-rebench` kind and the `swe_rebench` case key, and Troubleshooting rows for a missing image,
    an unreachable Docker daemon, a refused row and a dropped case."""
    bench = _section(_doc("reference.md"), "## Bench")

    # prepare and export, each documented with every option its parser defines.
    commands = [line for line in _section(bench, "### Commands").splitlines()
                if line.startswith("|")]
    for subcommand in ("prepare", "export"):
        row = next((r for r in commands if r.startswith(f"| `factory bench {subcommand}")), None)
        assert row, f"the bench Commands table has no `factory bench {subcommand}` row"
        names = _argument_names(_bench_subparser(monkeypatch, subcommand))
        assert names, f"`factory bench {subcommand}` defines no arguments"
        missing = _unnamed(row, names)
        assert not missing, (f"the `factory bench {subcommand}` row doesn't name every option: "
                             f"missing {', '.join(missing)}")

    # The swe-rebench kind, and the swe_rebench case key that carries its instance.
    case_rows = [line for line in _section(bench, "### A case directory").splitlines()
                 if line.startswith("|")]
    kind = next((r for r in case_rows if r.startswith("| `kind` |")), None)
    assert kind, "the case directory's keys table has no `kind` row"
    assert "swe-rebench" in kind, "the `kind` row doesn't list the `swe-rebench` kind"
    assert re.search(r"`swe_rebench`", bench), \
        "the Bench section doesn't cover the `swe_rebench` case key"

    # Troubleshooting: a missing image, an unreachable Docker daemon, a refused row, a dropped case.
    rows = [line for line in _section(_doc("reference.md"), "## Troubleshooting").splitlines()
            if line.startswith("|")]
    assert any(re.search(r"docker pull", r, re.I) and re.search(r"image", r, re.I) for r in rows), \
        "no row for a missing image (pull it with `docker pull` first)"
    assert any(re.search(r"daemon", r, re.I)
               and re.search(r"unreachable|cannot connect|can.t connect|not running|isn.t running",
                             r, re.I)
               for r in rows), "no row for an unreachable Docker daemon"
    assert any(re.search(r"refus", r, re.I)
               and re.search(r"factory bench prepare|prepare\.json|\brows?\b", r, re.I)
               for r in rows), "no row for a row `factory bench prepare` refuses"
    assert any(re.search(r"drop\w*", r, re.I) and re.search(r"check|case", r, re.I)
               for r in rows), "no row for a case the checks drop"


def test_next_marks_item_21_done():
    """NEXT.md's table marks the outside-benchmark item done, linking the SWE-rebench runbook."""
    rows = [line for line in (REPO / "NEXT.md").read_text().splitlines()
            if line.startswith("|") and ("outside benchmark" in line
                                         or re.match(r"\| (?:✓ \| )?21[. |]", line))]
    assert rows, "NEXT.md's table has no item 21 row (nothing measures the factory outside)"
    assert rows[0].startswith("| ✓ |"), "NEXT.md's item 21 isn't marked done in its table"
    assert "docs/swe-rebench.md" in rows[0], \
        "the done item doesn't link docs/swe-rebench.md"


def test_the_factory_ops_skill_covers_a_swe_rebench_month():
    """The factory-ops skill walks an operator through a SWE-rebench month — preparing it, running
    it, reporting it and exporting it — and the changed template is copied into this repository,
    where it stays identical to what the factory ships."""
    skill = (PACKAGE / "templates/skills/factory-ops/SKILL.md").read_text()
    assert re.search(r"swe-rebench", skill, re.I), "the skill doesn't name SWE-rebench"
    for command in ("bench prepare", "bench run", "bench report", "bench export"):
        assert command in skill, f"the skill doesn't cover `{command}`"
    assert re.search(r"\bmonth\b", skill, re.I), \
        "the skill doesn't say the commands prepare and run one month"
    assert (REPO / ".claude/skills/factory-ops/SKILL.md").read_text() == skill, \
        ".claude/skills/factory-ops/SKILL.md is not the shipped factory-ops template"


def test_the_session_log_has_an_entry_for_this_task():
    """The project rules' session log entry for this task: docs/sessions/<today>-external-evals-t05.md."""
    assert sorted((REPO / "docs/sessions").glob("*-external-evals-t05.md")), \
        "docs/sessions/ has no entry for this task (docs/sessions/<today>-external-evals-t05.md)"
