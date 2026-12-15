"""The shared wording and value records for factory land's human handoffs."""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import re
from dataclasses import dataclass
from typing import Mapping


CASES = {
    "risk_high": "you",
    "protected_path": "you",
    "pushed": "you",
    "other_base": "you",
    "hold_cap": "you",
    "fix_cap": "you",
    "review": "you",
    "no_verdict": "you",
    "refused": "you",
    "no_checks": "you",
    "failed": "you",
    "gone": "you",
    "blocked": "blocked",
    "fixing": "fixing",
    "waits": "waits",
    "ready": "ready",
}
BOARD_CASES = ["trunk_red", "trunk_no_checks", "land_stopped", "land_not_running"]


@dataclass(frozen=True)
class Counts:
    """Cross-instance rework counts for one task."""

    holds: tuple[str, ...]
    fixes: int
    no_verdict: dict[str, int]
    refused: dict[str, object] | None


@dataclass(frozen=True)
class Handoff:
    """The last judgement one land pass recorded for a pull request."""

    task_id: str
    head: str
    state: str
    code: str
    reason: str
    next_step: str | None
    link: str | None
    blocks: tuple[str, ...]
    blocked_by: str | None
    since: str
    board: str
    checked_at: str
    counts: Counts


@dataclass(frozen=True)
class Instance:
    """The last state one factory land process recorded about itself."""

    board: str
    host: str
    pid: int
    watching: bool
    poll: int
    started_at: str
    checked_at: str
    stopped_at: str | None
    stop_reason: str | None
    trunk: str
    trunk_sha: str
    trunk_state: str
    trunk_failed: tuple[tuple[str, str], ...]
    trunk_since: str | None
    trunk_commit: str
    promotion_url: str | None
    promotion_tasks: int


_REASONS = {
    "risk_high": "Its contract is risk: high, so land never merges it. The lander passed {head}.",
    "protected_path": ("It changes {path}, and land never merges changes to .factory/, .github/ "
                       "or guidance files. The lander passed {head}."),
    "pushed": ("Its head {head} isn't the factory's candidate: someone pushed to it, "
               "and land merges only heads it reviewed."),
    "other_base": "It targets {base}, not {trunk}.",
    "hold_cap": "The lander held it {count} times (land.max_holds is {limit}).",
    "fix_cap": ("Land started {count} fixes for {blocker} (land.max_fixes is {limit}), "
                "and it is still blocked."),
    "review": "{logins} requested changes.",
    "no_verdict": "The lander gave no verdict twice at {head}, so land won't review this head again.",
    "refused": "GitHub refused to merge {head} twice: {message}",
    "no_checks": ("No CI checks have appeared on {head} in {minutes} minutes, "
                  "and land.require_checks is on."),
    "failed": "Its last factory run failed: {note}",
    "gone": "Its factory run (pid {pid}) is gone.",
    "blocked": "Stacked on {blocker}, which needs you.",
    "fixing": "Land is fixing {blocker} (fix {count} of {limit}).",
    "ready": "Ready: land reviews and merges it on its next pass while {trunk} is green.",
    "trunk_red": "{trunk} is red at {head}: {checks} failed. {commit}",
    "trunk_no_checks": "{trunk}'s head {head} has had no checks for {minutes} minutes.",
    "land_stopped": "factory land on {host} stopped at {stopped_at}: {stop_reason}",
    "land_not_running": "No factory land is running, and {count} factory PRs are open.",
}

_NEXT_STEPS = {
    "risk_high": "Review {pr} and merge it on GitHub, or close it.",
    "protected_path": "Review {pr} and merge it on GitHub, or close it.",
    "pushed": ("Merge or close {pr} yourself, or `factory run {task_id} --force` to rebuild it "
               "(that replaces the pushed commits)."),
    "other_base": "Change {pr}'s base to {trunk} on GitHub, or merge it yourself.",
    "hold_cap": ("Read the last hold with `factory show {task_id} --role land --step review`, then merge "
                 "or close {pr}, or `factory run {task_id} --force`."),
    "fix_cap": ("Fix it on factory/{task_id} by hand, run `factory run {task_id}`, or rebuild with "
                "`factory run {task_id} --force`."),
    "review": "Run `factory run {task_id}` to address the review, or answer it on {pr}.",
    "no_verdict": ("Read `factory show {task_id} --role land --step review`, then merge {pr} yourself or "
                   "`factory run {task_id} --force` for a new head."),
    "refused": ("Check {pr} and {trunk}'s branch protection on GitHub, and merge it yourself once GitHub "
                "allows it."),
    "no_checks": "Make CI run on pull requests into {trunk}, or re-run CI on {pr}.",
    "failed": "Read `factory show {task_id}`, then run `factory run {task_id}`.",
    "gone": "Run `factory status --refresh`, then `factory run {task_id}`.",
    "trunk_red": ("Fix {trunk}, or re-run the failed checks if they are flaky. "
                  "Land merges nothing until {trunk} is green."),
    "trunk_no_checks": "Make CI run on pushes to {trunk}.",
    "land_stopped": "Start it again with `factory land --watch` on {host}.",
    "land_not_running": "Start `factory land --watch`.",
}


def _pr_name(url: str | None) -> str:
    if url:
        match = re.search(r"/pull/(\d+)(?:[/?#]|$)", url) or re.search(r"/(\d+)/?$", url)
        if match:
            return f"#{match.group(1)}"
    return "#N"


def _sentence(text: object) -> str:
    sentence = str(text or "").strip()
    if sentence and not sentence.endswith((".", "!", "?")):
        sentence += "."
    return sentence


def describe(code: str, **facts) -> tuple[str, str | None]:
    """Fill the catalogue's fixed reason and next step for one case."""
    values = dict(facts)
    values["head"] = str(facts.get("head") or facts.get("trunk_sha") or "")[:12]
    values["pr"] = _pr_name(facts.get("pr_url"))
    values.setdefault("trunk", "")
    values["checks"] = facts.get("checks") or ", ".join(
        name for name, _link in facts.get("trunk_failed") or ())
    values["commit"] = facts.get("commit") or facts.get("trunk_commit") or ""

    if code == "waits":
        reason = next((facts.get(key) for key in ("reason", "note", "message", "why")
                       if facts.get(key)), "")
        return _sentence(reason), None
    reason = _REASONS[code].format_map(values)
    next_step = _NEXT_STEPS[code].format_map(values) if code in _NEXT_STEPS else None
    return reason, next_step


def to_json(record: Counts | Handoff | Instance) -> str:
    """Encode a shared record without a type-specific envelope."""
    return json.dumps(dataclasses.asdict(record), sort_keys=True, separators=(",", ":"))


def _fields(record_type, data: dict) -> dict:
    return {field.name: data[field.name] for field in dataclasses.fields(record_type) if field.name in data}


def _counts_from_json(data: dict) -> Counts:
    values = _fields(Counts, data)
    if "holds" in values:
        values["holds"] = tuple(values["holds"])
    if values.get("refused") is not None:
        values["refused"] = {key: values["refused"][key] for key in ("head", "passes", "message")
                             if key in values["refused"]}
    return Counts(**values)


def from_json(text: str) -> Counts | Handoff | Instance:
    """Decode any shared record, ignoring fields a newer land may have added."""
    data = json.loads(text)
    if "task_id" in data:
        values = _fields(Handoff, data)
        values["blocks"] = tuple(values["blocks"])
        values["counts"] = _counts_from_json(values["counts"])
        return Handoff(**values)
    if "host" in data or "trunk_state" in data:
        values = _fields(Instance, data)
        values["trunk_failed"] = tuple(tuple(pair) for pair in values["trunk_failed"])
        return Instance(**values)
    return _counts_from_json(data)


def _carried_counts(old: Counts, new: Counts) -> Counts:
    held = list(dict.fromkeys((*old.holds, *new.holds)))
    while len(held) < max(len(old.holds), len(new.holds)) and held:
        # Legacy boards can know how many holds happened without naming every old head.
        held.append(held[-1])
    holds = tuple(held)
    no_verdict = dict(new.no_verdict)
    for head, count in old.no_verdict.items():
        no_verdict[head] = max(count, no_verdict.get(head, 0))

    if new.refused is None:
        refused = dict(old.refused) if old.refused is not None else None
    else:
        refused = dict(new.refused)
        if old.refused is not None:
            refused["passes"] = max(int(old.refused.get("passes", 0)),
                                    int(new.refused.get("passes", 0)))
    return Counts(holds=holds, fixes=max(old.fixes, new.fixes),
                  no_verdict=no_verdict, refused=refused)


def carry(old: Handoff | None, new: Handoff) -> Handoff:
    """Carry a case's start time and all high-water counts into a new pass."""
    if old is None:
        return new
    same_case = (old.task_id, old.head, old.code) == (new.task_id, new.head, new.code)
    old_counts = old.counts
    if old.head != new.head:
        # A refusal is a consecutive-pass fact about one head, not a permanent task high-water mark.
        old_counts = dataclasses.replace(old_counts, refused=None)
    return dataclasses.replace(new, since=old.since if same_case else new.since,
                               counts=_carried_counts(old_counts, new.counts))


def _time(text: str) -> dt.datetime:
    value = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    return value.replace(tzinfo=dt.timezone.utc) if value.tzinfo is None else value


def _elapsed(now: dt.datetime, text: str) -> float:
    current = now.replace(tzinfo=dt.timezone.utc) if now.tzinfo is None else now
    return (current - _time(text)).total_seconds()


def running(instance: Instance, now: dt.datetime) -> bool:
    """Whether an instance's last heartbeat is recent enough to speak for land."""
    return (not instance.stop_reason and
            _elapsed(now, instance.checked_at) <= max(3 * instance.poll, 600))


def board_cases(instances, open_prs: int, now: dt.datetime) -> list[tuple[str, str, str]]:
    """Return repository-level needs-you cases in catalogue order."""
    live = [instance for instance in instances if running(instance, now)]
    cases = []
    if live:
        current = max(live, key=lambda instance: _time(instance.checked_at))
        if current.trunk_state == "red":
            reason, next_step = describe(
                "trunk_red", trunk=current.trunk, trunk_sha=current.trunk_sha,
                trunk_failed=current.trunk_failed, trunk_commit=current.trunk_commit)
            cases.append(("trunk_red", reason, next_step))
        elif current.trunk_state == "none" and current.trunk_since:
            elapsed = _elapsed(now, current.trunk_since)
            if elapsed >= 600:
                reason, next_step = describe(
                    "trunk_no_checks", trunk=current.trunk, trunk_sha=current.trunk_sha,
                    minutes=int(elapsed // 60))
                cases.append(("trunk_no_checks", reason, next_step))
    if not live:
        # A recorded check-less trunk remains actionable when the caller is looking at its clock,
        # even though the one-shot land that measured it is no longer running.
        dark = [instance for instance in instances
                if not instance.watching and instance.trunk_state == "none" and instance.trunk_since and
                _elapsed(now, instance.trunk_since) >= 600]
        if dark:
            current = max(dark, key=lambda instance: _time(instance.checked_at))
            elapsed = _elapsed(now, current.trunk_since)
            reason, next_step = describe(
                "trunk_no_checks", trunk=current.trunk, trunk_sha=current.trunk_sha,
                minutes=int(elapsed // 60))
            cases.append(("trunk_no_checks", reason, next_step))

    for instance in instances:
        if (instance.stop_reason and instance.stop_reason != "stopped" and instance.stopped_at and
                _elapsed(now, instance.stopped_at) <= 24 * 3600):
            reason, next_step = describe(
                "land_stopped", host=instance.host, stopped_at=instance.stopped_at,
                stop_reason=instance.stop_reason)
            cases.append(("land_stopped", reason, next_step))

    if not live and open_prs > 0 and not any(code == "trunk_no_checks" for code, _, _ in cases):
        reason, next_step = describe("land_not_running", count=open_prs)
        cases.append(("land_not_running", reason, next_step))
    return cases


def stack_above(prs: Mapping[str, str | None], task_id: str) -> list[str]:
    """List every open PR whose stacked-on ancestry reaches task_id."""
    above = []
    for candidate in prs:
        if candidate == task_id:
            continue
        seen = {candidate}
        parent = prs[candidate]
        while parent is not None and parent not in seen:
            if parent == task_id:
                above.append(candidate)
                break
            seen.add(parent)
            parent = prs.get(parent)
    return sorted(above)


def render(record: Handoff, pr_url: str) -> list[str]:
    """Render the terminal block for a PR that needs a person."""
    lines = [f"NEEDS YOU {record.task_id} {pr_url}", f"    why:    {record.reason}"]
    if record.next_step is not None:
        lines.append(f"    do:     {record.next_step}")
    if record.blocks:
        lines.append(f"    blocks: {', '.join(record.blocks)}")
    return lines


def comment_body(record: Handoff, pr_url: str) -> str:
    """Render a PR comment, with its complete record hidden on the first line."""
    heading = "needs you" if record.state == "you" else "no longer needs you"
    lines = [f"<!-- factory-land {to_json(record)} -->", f"## factory land: {heading}", "",
             f"**Why:** {record.reason}"]
    if record.next_step is not None:
        lines.extend(["", f"**Do:** {record.next_step}"])
    if record.blocks:
        lines.extend(["", f"**Blocks:** {', '.join(record.blocks)}"])
    return "\n".join(lines)
