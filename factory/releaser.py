"""Review one trunk-to-release promotion with the read-only release role."""

from __future__ import annotations

from dataclasses import dataclass
import re
from pathlib import Path

from . import agents, flows, promote
from .config import Config
from .db import DB, now
from .pipeline import Stopped, git, remove_worktree


@dataclass
class Review:
    """The decision and the two pieces of the release report a caller needs."""

    decision: str | None
    notes: str
    report: str
    output: agents.Output | None = None


def _findings(report: str | None) -> str:
    """Only the Findings section: old release notes are not new findings."""
    if not report:
        return ""
    match = re.search(r"(?ms)^## Findings\s*\n(.*?)(?=^## |\Z)", report)
    return match.group(1).strip() if match else ""


def _field(value, name: str, default=None):
    if isinstance(value, dict):
        return value.get(name, default)
    try:
        return value[name]
    except (KeyError, IndexError, TypeError):
        return getattr(value, name, default)


def _task_parts(item) -> dict:
    """Accept the brief dictionaries and the board/PR pairs used by promote."""
    if isinstance(item, (tuple, list)) and len(item) == 2:
        row, pr = item
        item = {**dict(row), **dict(pr)}
    return {
        "id": _field(item, "id", ""),
        "plan": _field(item, "plan", ""),
        "goal": _field(item, "goal", ""),
        "risk": _field(item, "risk", ""),
        "non_goals": _field(item, "non_goals", ()) or (),
        "pr_url": _field(item, "pr_url", "") or _field(item, "url", ""),
        "landed": bool(_field(item, "landed", False)),
        "edited": bool(_field(item, "edited", False)),
    }


def _task_text(item) -> str:
    task = _task_parts(item)
    non_goals = "; ".join(str(goal) for goal in task["non_goals"]) or "(none)"
    arrived = "landed by factory land" if task["landed"] else "merged by a human"
    edited = "edited before merge" if task["edited"] else "unedited"
    return (f"### {task['id']}\n\n"
            f"plan: {task['plan']}\n"
            f"goal: {task['goal']}\n"
            f"risk {task['risk']}\n"
            f"non-goals: {non_goals}\n"
            f"PR URL: {task['pr_url']}\n"
            f"{arrived}; {edited}")


def _subject(commit) -> str:
    if isinstance(commit, (tuple, list)):
        return str(commit[1]) if len(commit) > 1 else str(commit[0])
    return str(_field(commit, "subject", commit))


def message(*, trunk: str, release: str, head: str, base: str, warning: str | None = None,
            tasks=None, other=None, earlier=None, other_commits=None, earlier_findings=None) -> str:
    """Build the release brief, with one independently readable section per input part.

    ``other_commits`` and ``earlier_findings`` are the names used by the promotion PR code;
    ``other`` and ``earlier`` are their shorter equivalents for callers of the brief itself.
    """
    if other is None:
        other = other_commits
    if earlier is None:
        earlier = earlier_findings
    task_text = "\n\n".join(_task_text(task) for task in (tasks or ()))
    other_text = "\n".join(f"- {_subject(commit)}" for commit in (other or ()))
    if earlier is not None and not isinstance(earlier, str):
        earlier = _field(earlier, "report", "") or _field(earlier, "notes", "")
    sections = [
        ("trunk", trunk),
        ("release", release),
        # Keep the branch names and both shas together as well as in their own labelled sections:
        # a reviewer can quote this one section without losing the promotion's coordinates.
        ("head", f"{head}\n\ntrunk: {trunk}\nrelease: {release}\nbase: {base}"),
        ("base", base),
        ("warning", warning or "(none)"),
        ("tasks", task_text or "(none)"),
        ("other commits", other_text or "(none)"),
        ("earlier findings", (earlier or "").strip() or "(none)"),
    ]
    return "\n\n".join(f"## {name}\n\n{text}" for name, text in sections) + "\n"


def _earlier_findings(db: DB, trunk: str, release: str, head: str) -> str:
    row = db.conn.execute(
        "SELECT report FROM release_reviews WHERE trunk=? AND release=? AND head<>? "
        "AND outcome NOT IN ('error', 'stopped') ORDER BY id DESC LIMIT 1",
        (trunk, release, head)).fetchone()
    return _findings(row["report"] if row else "")


def _pr_url(selection: promote.Selection) -> str | None:
    pr = next((pr for pr in selection.prs if pr.get("state") == "OPEN"
               and pr.get("headRefName") == selection.trunk
               and pr.get("baseRefName") == selection.release), None)
    return pr.get("url") if pr else None


def review(root: Path, home: Path | DB | None = None, db: DB | Config | None = None,
           model: str | None = None, cfg: Config | None = None,
           selection: promote.Selection | None = None) -> Review:
    """Review the current promotion and record its outcome on its exact trunk head.

    The usual call is ``review(root, home, db)``. ``review(root, db=db, cfg=cfg)`` is also accepted
    for the factory's older callers; in either form the board and configuration are explicit and
    the worktree always lives below the factory home. A caller that already selected the promotion
    can pass that selection so the brief and PR describe the same head.
    """
    root = Path(root)
    # The pre-release API used review(root, db, cfg). Keep it harmlessly compatible while the
    # promotion caller moves to the explicit-home form.
    if isinstance(home, DB):
        old_db, old_cfg = home, db if isinstance(db, Config) else cfg
        home, db, cfg = None, old_db, old_cfg
    if not isinstance(db, DB):
        raise TypeError("review needs a board database")
    cfg = cfg or Config.load(root)
    home_path = Path(home) if home is not None else db.path.parent

    if selection is None:
        # An empty board has no task PRs to resolve. Avoid a needless GitHub call in that case; a real
        # selection with merged board tasks still uses exactly promote's PR listing and matching rules.
        has_task_prs = any(row["status"] == "merged" and row["pr_url"] for row in db.tasks())
        selection = promote.select(root, cfg, db, prs=None if has_task_prs else [])
    if selection.nothing:
        return Review(None, "", "")

    earlier = _earlier_findings(db, selection.trunk, selection.release, selection.head)
    brief = message(trunk=selection.trunk, release=selection.release, head=selection.head,
                    base=selection.base, warning=selection.warning, tasks=selection.brief_tasks,
                    other=selection.other_commits, earlier=earlier)
    model_spec = agents.role_model(root, "release", cfg, model)
    meta, _ = agents.load_role(root, "release")
    limit = agents.step_limit(flows.Step("release", "release"), cfg, meta)
    prompt_version = ""
    started_at = now()
    wt = home_path / "review" / f"release-{selection.head[:12]}"
    wt.parent.mkdir(parents=True, exist_ok=True)
    if wt.exists():
        remove_worktree(wt, root)
    git(root, "worktree", "add", "-q", "--detach", str(wt), selection.head)

    def record(outcome: str, notes: str, report: str, output: agents.Output | None = None) -> None:
        db.record_release_review(
            selection.trunk, selection.release, selection.head, selection.base, outcome,
            notes=notes, report=report,
            model=(getattr(output, "model", None) or model_spec) if output is not None else model_spec,
            prompt_version=(getattr(output, "prompt_version", None) or prompt_version)
            if output is not None else prompt_version,
            pr_url=_pr_url(selection), steps=getattr(output, "steps", 0) if output is not None else 0,
            tokens_in=getattr(output, "tokens_in", 0) if output is not None else 0,
            tokens_out=getattr(output, "tokens_out", 0) if output is not None else 0,
            cost_usd=getattr(output, "cost_usd", None) if output is not None else None,
            started_at=started_at, ended_at=now())

    try:
        output = agents.run(
            cwd=wt, wt=wt, root=root, home=home_path,
            flow=flows.Flow("release", (flows.Step("release", "review"),)),
            model=model_spec, sandbox=None, cfg=cfg, task=None, skip_gates=False,
            log=agents.NullLog(), base_ref="", max_attempts=1, message=brief,
            base_sha=selection.base, run_id=None, step_limit=limit, on_step=None, session=None,
            test_sha=selection.head)
        report = output.text
        verdict = getattr(output, "verdict", None) or agents.parse_release_verdict(report)
        decision = verdict if verdict in ("PROMOTE", "HOLD") else None
        notes = agents.parse_release_notes(report)
        record(decision.lower() if decision else "no_verdict", notes, report, output)
        return Review(decision, notes, report, output)
    except (KeyboardInterrupt, Stopped) as e:
        detail = str(e) or "release review stopped"
        record("stopped", detail, detail)
        raise
    except Exception as e:
        detail = str(e) or type(e).__name__
        record("error", detail, detail)
        raise
    finally:
        remove_worktree(wt, root)
