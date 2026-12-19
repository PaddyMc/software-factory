"""Acceptance tests for `factory promote` (docs/plans/land.md#promotion).

Promote keeps the release branch one PR away from the trunk factory land merges into: one PR, head
the trunk and base land.release, listing by plan every task on the trunk that the release branch
still lacks, plus the trunk's other commits. The tests drive it end to end through `main`, against a
bare origin that carries real merged PRs (the acceptance `gh` double merges for real), a board of
real contracts, and both branches.

Everything the fixtures change on the origin they change from a throwaway clone, so the board's own
`origin/<trunk>` and `origin/<release>` stay at the first commit: promote has to fetch both branches
to see anything. Nothing ever lands on the release branch before a test puts it there, so what
promote reports — and whether it reports anything — is each test's to decide.
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
from pathlib import Path

import pytest

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from conftest import git, plan_text
from fake_model import call

from factory import agents, prices, promote
from factory import contracts
from factory import land
from factory.cli import main
from factory.db import open_db

TRUNK = "dev"                     # the configured trunk: what factory land merges into
RELEASE = "main"                  # land.release: what a promotion PR targets
SIDE_BRANCH = "spike"             # a branch the trunk does not carry
DIRECT_COMMIT = "A change pushed to the trunk by hand"    # on the trunk, and no task's merge commit
HOTFIX = "Hotfix the release branch by hand"              # on the release branch, not on the trunk
MERGE_SENTENCE = ("Merge this PR with a merge commit, not a squash or rebase, "
                  f"so {TRUNK} and {RELEASE} keep one history.")

GREEN = [{"__typename": "CheckRun", "workflowName": "factory", "name": "tests",
          "status": "COMPLETED", "conclusion": "SUCCESS"}]

PROMOTE_CONFIG = f"trunk: {TRUNK}\nland:\n  release: {RELEASE}\n  method: squash\n"
LAND_CONFIG = "trunk: main\nland:\n  release: release\n  method: squash\n  require_checks: false\n"


def _contract(tid, goal, risk="low", depends=()):
    return (f"- id: {tid}\n"
            f"  goal: \"{goal}\"\n"
            f"  spec_refs: [docs/spec/promote.md]\n"
            f"  depends_on: [{', '.join(depends)}]\n"
            f"  non_goals: []\n"
            f"  acceptance: [\"{goal} done\"]\n"
            f"  verification: [\"true\"]\n"
            f"  risk: {risk}\n")


# The board: two plans, six tasks. Every goal is two sentences — only the first belongs in a
# promotion PR's body — and beta-t02's PR merges into a branch the trunk does not carry, so it is
# never promoted however merged it looks on the board.
CONTRACTS = {
    "alpha-t01": ("Add the first greeting. The leftover sentence stays off the PR body.", "low"),
    "alpha-t02": ("Add the second landing rule. The leftover sentence stays off the PR body.", "medium"),
    "alpha-t03": ("Add the third landing rule. The leftover sentence stays off the PR body.", "low"),
    "alpha-t04": ("Add the fourth landing rule. The leftover sentence stays off the PR body.", "medium"),
    "beta-t01": ("A human merges this one. The leftover sentence stays off the PR body.", "high"),
    "beta-t02": ("Merged off the trunk entirely. The leftover sentence stays off the PR body.", "low"),
}
PLANS = {"alpha": ("alpha-t01", "alpha-t02", "alpha-t03", "alpha-t04"), "beta": ("beta-t01", "beta-t02")}

# When each merge landed, oldest first. alpha-t04 merged before alpha-t02, so a body that ordered
# the tasks by id (or by plan alone) would be wrong; each test promotes alpha-t01 itself.
MERGED_ON_TRUNK = {
    "alpha-t01": "2026-11-20T10:00:00+00:00",
    "alpha-t04": "2026-11-21T10:00:00+00:00",
    "alpha-t02": "2026-11-22T10:00:00+00:00",
    "beta-t01": "2026-11-23T10:00:00+00:00",
}
MERGED_ASIDE = {"beta-t02": "2026-11-23T11:00:00+00:00"}
LANDED_BY_FACTORY = ("alpha-t01", "alpha-t04", "alpha-t02")
EDITED_BEFORE_MERGE = ("beta-t01",)
STILL_OPEN = ("alpha-t03",)


def _github(fake_gh: Path) -> dict:
    """The gh double's state: its PRs and every call it saw."""
    return json.loads(fake_gh.read_text())


def _gh(repo: Path, *args: str) -> str:
    """Run the gh double, which keeps its state next to its own script."""
    return subprocess.run(["gh", *args], cwd=repo, capture_output=True, text=True,
                          check=True).stdout.strip()


def _on_origin(repo: Path, *commands: tuple[str, ...]) -> None:
    """Run git commands in a throwaway clone of the bare origin, so the board's own remote refs stay
    behind."""
    with tempfile.TemporaryDirectory() as tmp:
        w = Path(tmp) / "w"
        git(repo, "clone", "-q", "--no-tags", git(repo, "remote", "get-url", "origin"), str(w))
        for command in commands:
            git(w, *command)


def _commit_on_origin(repo: Path, branch: str, subject: str, name: str, text: str) -> None:
    """A commit on `branch` at the bare origin: no PR, so no task's merge commit."""
    with tempfile.TemporaryDirectory() as tmp:
        w = Path(tmp) / "w"
        git(repo, "clone", "-q", "--no-tags", git(repo, "remote", "get-url", "origin"), str(w))
        (w / name).write_text(text)
        git(w, "checkout", "-q", "-B", branch, f"origin/{branch}")
        git(w, "add", "-A")
        git(w, "commit", "-q", "-m", subject)
        git(w, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")


def _promote_by_hand(repo: Path, fake_gh: Path, upto: str | None = "alpha-t01",
                     merge_commit: bool = False) -> None:
    """A human merges the promotion PR as it stood when `upto`'s merge was the newest on the trunk
    (or the whole trunk, when `upto` is None): the release branch takes those commits, with a merge
    commit or as a fast-forward."""
    target = (f"origin/{TRUNK}" if upto is None
              else _github(fake_gh)["prs"][f"factory/{upto}"]["mergeCommit"])
    with tempfile.TemporaryDirectory() as tmp:
        w = Path(tmp) / "w"
        git(repo, "clone", "-q", "--no-tags", git(repo, "remote", "get-url", "origin"), str(w))
        git(w, "fetch", "-q", "origin", TRUNK, RELEASE)
        git(w, "checkout", "-q", "-B", RELEASE, f"origin/{RELEASE}")
        if merge_commit:
            git(w, "merge", "--no-ff", "-m", f"merge the {TRUNK} to {RELEASE} promotion PR", target)
            git(w, "push", "-q", "origin", f"HEAD:refs/heads/{RELEASE}")
        else:
            git(w, "push", "-q", "origin", f"{target}:refs/heads/{RELEASE}")


def _hotfix(repo: Path) -> None:
    """A commit on the release branch itself, off the trunk: the promotion is no clean merge."""
    _commit_on_origin(repo, RELEASE, HOTFIX, "hotfix.txt", "hotfix\n")


def _remote_tip(repo: Path, branch: str) -> str:
    """The bare origin's tip of `branch`, whatever the board's own refs say."""
    return git(repo, "ls-remote", git(repo, "remote", "get-url", "origin"),
               f"refs/heads/{branch}").split()[0]


def _merge_pr(repo: Path, fake_gh: Path, tid: str, merged_at: str) -> str:
    """Merge the PR for `tid` into its base on the bare origin, as GitHub does, at `merged_at`."""
    pr = _github(fake_gh)["prs"][f"factory/{tid}"]
    _gh(repo, "api", f"repos/{{owner}}/{{repo}}/pulls/{pr['url'].rsplit('/', 1)[-1]}/merge",
        "-X", "PUT", "-f", "merge_method=squash", "-f", f"sha={pr['headRefOid']}")
    state = _github(fake_gh)
    state["prs"][f"factory/{tid}"]["mergedAt"] = merged_at
    fake_gh.write_text(json.dumps(state))
    return state["prs"][f"factory/{tid}"]["mergeCommit"]


def _record_merge(db, tid: str, head: str, *, landed: bool, edited: bool) -> None:
    """The runs a merge leaves behind: factory land's merge run, and the merge record."""
    if landed:
        run_id = db.start_run(tid, "land", db.task(tid)["attempts"], step="merge")
        db.finish_run(run_id, "merged", "The head is ready.\n\nVERDICT: MERGE", sha=head)
    run_id = db.start_run(tid, "merge", 0)
    db.finish_run(run_id, "edited" if edited else "as_built",
                  f"merged {'after an edit' if edited else 'as built'} ({head[:12]})", sha=head)


def _pr_for(repo: Path, home: Path, fake_gh: Path, tid: str, base: str, trunk: str,
            merged_at: str | None = None, landed: bool = False, edited: bool = False) -> str:
    """A real PR for `tid` off `base`, merged into it on the bare origin unless `merged_at` is None,
    with the board row — and the runs a task that landed this way would have."""
    branch = f"factory/{tid}"
    git(repo, "fetch", "-q", "origin", base)
    base_sha = git(repo, "rev-parse", f"origin/{base}")
    git(repo, "checkout", "-q", "-B", branch, f"origin/{base}")
    path = repo / "src" / f"{tid}.txt"
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"{tid}\n")
    git(repo, "add", "src")
    git(repo, "commit", "-q", "-m", f"build {tid}")
    head = git(repo, "rev-parse", "HEAD")
    git(repo, "push", "-q", "-u", "origin", branch)
    url = _gh(repo, "pr", "create", "--base", base, "--head", branch,
              "--title", f"Title for {tid}", "--body", f"Body and checks for {tid}")
    state = _github(fake_gh)
    state["prs"][branch].update({"baseRefName": base, "headRefName": branch, "headRefOid": head,
                                "commits": [{"oid": head}], "mergeable": "MERGEABLE",
                                "statusCheckRollup": GREEN, "files": [{"path": f"src/{tid}.txt"}],
                                "issue_comments": [], "reviews": [], "comments": []})
    fake_gh.write_text(json.dumps(state))
    db = open_db(home)
    db.update(tid, status="pr_open", branch=branch, base_ref=base, base_sha=base_sha,
              candidate_sha=head, trunk=trunk, pr_url=url, stacked_on=None, note=None)
    if merged_at is not None:
        _merge_pr(repo, fake_gh, tid, merged_at)
        db.update(tid, status="merged")
        _record_merge(db, tid, head, landed=landed, edited=edited)
    db.close()
    git(repo, "checkout", "-q", "main")
    return head


def _write_plans(repo: Path, home: Path, ids_by_plan: dict[str, tuple]) -> dict[str, contracts.Task]:
    """Write the plans, load their contracts, and put them on the board."""
    (repo / "docs/plans/demo/demo.md").unlink()          # this board has only the plans below
    tasks: dict[str, contracts.Task] = {}
    for name, ids in ids_by_plan.items():
        body = "".join(_contract(tid, *CONTRACTS[tid]) for tid in ids)
        (repo / f"docs/plans/{name}").mkdir()
        (repo / f"docs/plans/{name}/{name}.md").write_text(plan_text(body))
        for t in contracts.parse_text(plan_text(body), f"docs/plans/{name}/{name}.md"):
            tasks[t.id] = t
    db = open_db(home)
    for t in tasks.values():
        db.upsert_task(t)
    db.close()
    return tasks


@pytest.fixture
def board(repo, home, fake_gh, monkeypatch):
    """A board on the dev trunk that releases to main, with real merged PRs on the bare origin.

    Six tasks in two plans. The PRs land on the trunk oldest first: alpha-t01 (which each test then
    promotes to main itself), alpha-t04, alpha-t02, beta-t01; beta-t02 merges into a branch the trunk
    does not carry, and alpha-t03 stays open. A change is pushed to the trunk by hand on top, so the
    promotion body has other commits to list. The repo's own origin/dev and origin/main stay at the
    first commit, so promote has nothing to report without fetching.
    """
    monkeypatch.chdir(repo)
    (repo / ".factory/config.yaml").write_text(PROMOTE_CONFIG)
    _write_plans(repo, home, PLANS)

    base = git(repo, "rev-parse", "main")
    origin = git(repo, "remote", "get-url", "origin")
    git(repo, "push", "-q", "origin", f"main:refs/heads/{TRUNK}", f"main:refs/heads/{SIDE_BRANCH}")
    fake_gh.write_text(json.dumps({"calls": [], "prs": {}, "origin": origin}))
    for tid, when in MERGED_ON_TRUNK.items():
        _pr_for(repo, home, fake_gh, tid, TRUNK, TRUNK, merged_at=when,
                landed=tid in LANDED_BY_FACTORY, edited=tid in EDITED_BEFORE_MERGE)
    _pr_for(repo, home, fake_gh, "beta-t02", SIDE_BRANCH, TRUNK, merged_at=MERGED_ASIDE["beta-t02"])
    for tid in STILL_OPEN:
        _pr_for(repo, home, fake_gh, tid, TRUNK, TRUNK)
    _commit_on_origin(repo, TRUNK, DIRECT_COMMIT, "by-hand.txt", "pushed by hand\n")
    git(repo, "fetch", "-q", "origin", SIDE_BRANCH)     # its off-trunk merge commit exists locally
    # the board's own remote refs stay where they were: promote has to fetch both branches
    git(repo, "update-ref", f"refs/remotes/origin/{TRUNK}", base)
    git(repo, "update-ref", f"refs/remotes/origin/{RELEASE}", base)
    return repo


@pytest.fixture
def land_board(repo, home, fake_gh, monkeypatch):
    """A board whose land merges into main and releases to `release`: two low-risk tasks, each with
    a real open PR ready to land, and a release branch on the origin for promote to find."""
    monkeypatch.chdir(repo)
    (repo / ".factory/config.yaml").write_text(LAND_CONFIG)
    _write_plans(repo, home, {"alpha": ("alpha-t01", "alpha-t02")})
    origin = git(repo, "remote", "get-url", "origin")
    git(repo, "push", "-q", "origin", "main:refs/heads/release")
    fake_gh.write_text(json.dumps({"calls": [], "prs": {}, "origin": origin}))
    return repo


# --------------------------------------------------------------------- reading the promotion PR

_TASK_ID = re.compile(r"`([a-z0-9]+(?:-[a-z0-9]+)*-t\d{2})`")


def _promoted(body: str) -> list[str]:
    """Every task id the body names, in order."""
    return _TASK_ID.findall(body)


def _sections(body: str) -> dict[str, list[str]]:
    """The body's markdown sections: heading text -> the lines under it, in order."""
    out: dict[str, list[str]] = {}
    heading = None
    for line in body.splitlines():
        if line.lstrip().startswith("#"):
            heading = re.sub(r"^#+\s*", "", line.strip())
            out.setdefault(heading, [])
        elif heading is not None and line.strip():
            out[heading].append(line.strip())
    return out


def _section_lines(body: str, needle: str) -> list[str]:
    """The lines under the heading that names `needle` (a plan, or the other commits)."""
    for heading, lines in _sections(body).items():
        if needle in heading:
            return lines
    raise AssertionError(f"the PR body has no {needle!r} section:\n{body}")


def _task_line(body: str, tid: str) -> str:
    """The body's line for one task."""
    line = next((l for l in body.splitlines() if f"`{tid}`" in l), None)
    assert line is not None, f"{tid} is missing from the PR body:\n{body}"
    return line.strip()


def _assert_task_line(line: str, fake_gh: Path, tid: str) -> None:
    """One task's line: its id, the first sentence of its goal, its PR link, its contract's risk,
    how it landed, and whether its merge record says the PR was edited before the merge."""
    goal, risk = CONTRACTS[tid]
    url = _github(fake_gh)["prs"][f"factory/{tid}"]["url"]
    assert goal.split(". ")[0] in line, line                 # the first sentence of its goal
    assert f"#{url.rsplit('/', 1)[-1]}" in line or url in line, line          # its PR link
    assert f"risk {risk}" in line, line
    assert ("landed by factory land" if tid in LANDED_BY_FACTORY else "merged by a human") in line, line
    assert ("edited before merge" in line) == (tid in EDITED_BEFORE_MERGE), line
    assert "leftover" not in line                            # only the goal's first sentence
    for other in CONTRACTS:
        if other != tid:
            assert other not in line, line


# ---------------------------------------------------------------------------------------------- tests

def test_promote_opens_one_pr_listing_the_tasks_the_release_branch_lacks(board, home, fake_gh, capsys):
    """One PR, head the trunk and base land.release, titled with how many tasks the release branch
    lacks; the tasks are listed by plan oldest merge first, and the URL is printed."""
    _promote_by_hand(board, fake_gh)              # alpha-t01 is on main already: not promoted again
    before = _github(fake_gh)

    assert main(["promote", "--no-review"]) == 0

    state = _github(fake_gh)
    created = [c for c in state["calls"] if c not in before["calls"] and c[:2] == ["pr", "create"]]
    assert len(created) == 1, state["calls"]
    assert created[0][created[0].index("--head") + 1] == TRUNK       # the head is the trunk, ...
    assert created[0][created[0].index("--base") + 1] == RELEASE     # ...the base land.release
    url = state["prs"][TRUNK]["url"]
    assert state["prs"][TRUNK]["base"] == RELEASE
    assert url in capsys.readouterr().out                          # it prints the PR URL
    assert state["prs"][TRUNK]["title"] == f"Promote {TRUNK} to {RELEASE}: 3 tasks"

    # it fetched both branches: the board's own remote refs were at the first commit
    assert git(board, "rev-parse", f"origin/{TRUNK}") == _remote_tip(board, TRUNK)
    assert git(board, "rev-parse", f"origin/{RELEASE}") == _remote_tip(board, RELEASE)

    body = state["prs"][TRUNK]["body"]
    assert set(_promoted(body)) == {"alpha-t04", "alpha-t02", "beta-t01"}
    assert [t for t in _promoted(body) if t.startswith("alpha")] == ["alpha-t04", "alpha-t02"]
    assert "alpha-t01" not in body        # already on the release branch
    assert "beta-t02" not in body          # merged off the trunk
    assert "alpha-t03" not in body         # its PR is still open

    # the promotion PR's head is the trunk, not a factory/ branch: refresh and adoption ignore it
    rows = {r["id"]: (r["status"], r["pr_url"]) for r in open_db(home).tasks()}
    assert main(["status", "--refresh"]) == 0
    after = {r["id"]: (r["status"], r["pr_url"]) for r in open_db(home).tasks()}
    assert after == rows and url not in {r[1] for r in after.values()}


def test_promote_updates_the_open_promotion_pr(board, home, fake_gh, capsys):
    """An open promotion PR is updated in place — through the REST API, never a second PR — with
    the title and body a new merge calls for."""
    _promote_by_hand(board, fake_gh)
    assert main(["promote", "--no-review"]) == 0                     # the first promote opens the promotion PR
    url = _github(fake_gh)["prs"][TRUNK]["url"]
    assert len([p for p in _github(fake_gh)["prs"].values() if p["base"] == RELEASE]) == 1

    # a human merges alpha-t03 while the promotion PR is still open
    head = _github(fake_gh)["prs"]["factory/alpha-t03"]["headRefOid"]
    _merge_pr(board, fake_gh, "alpha-t03", "2026-11-24T10:00:00+00:00")
    db = open_db(home)
    db.update("alpha-t03", status="merged")
    _record_merge(db, "alpha-t03", head, landed=False, edited=False)
    db.close()
    before = _github(fake_gh)

    assert main(["promote", "--no-review"]) == 0

    state = _github(fake_gh)
    assert not [c for c in state["calls"] if c not in before["calls"] and c[:2] == ["pr", "create"]]
    assert len([p for p in state["prs"].values() if p["base"] == RELEASE]) == 1     # only ever one
    assert state["prs"][TRUNK]["url"] == url
    assert state["prs"][TRUNK]["title"] == f"Promote {TRUNK} to {RELEASE}: 4 tasks"
    assert "alpha-t03" in state["prs"][TRUNK]["body"]
    patched = [c for c in state["calls"] if c not in before["calls"] and "PATCH" in c]
    assert len(patched) == 1, state["calls"]
    path = next(a for a in patched[0] if "pulls/" in a)
    assert path.rsplit("/", 1)[-1] == url.rsplit("/", 1)[-1]        # the PR's own number
    assert "title=" in patched[0] and "body=" in patched[0]
    assert url in capsys.readouterr().out


def test_the_body_says_how_each_task_landed_and_lists_other_commits(board, fake_gh):
    """The body groups the tasks by plan; each line gives the task's id, the first sentence of its
    goal, its PR link, its contract's risk, whether factory land or a human merged it (and whether
    its merge record is edited). The trunk's other commits come under `Other commits`, by subject,
    and the body ends telling the human how to merge it."""
    _promote_by_hand(board, fake_gh)

    assert main(["promote", "--no-review"]) == 0

    body = _github(fake_gh)["prs"][TRUNK]["body"]
    for tid in ("alpha-t04", "alpha-t02", "beta-t01"):
        _assert_task_line(_task_line(body, tid), fake_gh, tid)
    # grouped by plan, each plan's tasks oldest merge first
    assert [t for t in _promoted(body) if t.startswith("alpha")] == ["alpha-t04", "alpha-t02"]
    assert _task_line(body, "beta-t01").startswith(("- `beta-t01`", "* `beta-t01`"))
    assert _section_lines(body, "alpha") and _section_lines(body, "beta")
    other = _section_lines(body, "Other commits")
    assert len(other) == 1 and DIRECT_COMMIT in other[0], other
    assert "merge PR #" not in body                # the tasks' own merge commits are no other commits
    assert body.rstrip().endswith(MERGE_SENTENCE)


def test_release_commits_missing_from_the_trunk_are_reported(board, fake_gh, capsys):
    """A release branch carrying commits the trunk lacks is reported on stdout and at the top of the
    body. A merge commit on it — the promotion PR itself, merged as instructed — does not count."""
    _promote_by_hand(board, fake_gh, merge_commit=True)   # main takes alpha-t01 with a merge commit
    _hotfix(board)                                 # ...and then a hotfix lands on main alone

    assert main(["promote", "--no-review"]) == 0

    warning = (f"{RELEASE} has 1 commits {TRUNK} lacks: merge {RELEASE} into {TRUNK} "
               "so the promotion stays a clean merge")
    text = capsys.readouterr()
    assert warning in text.out + text.err
    body = _github(fake_gh)["prs"][TRUNK]["body"]
    assert body.lstrip().splitlines()[0].strip() == warning     # at the top of the body
    assert set(_promoted(body)) == {"alpha-t04", "alpha-t02", "beta-t01"}     # the PR still opens
    assert body.rstrip().endswith(MERGE_SENTENCE)


def test_nothing_to_promote_opens_nothing(board, fake_gh, capsys):
    """A release branch that already carries the whole trunk is nothing to promote: promote says so,
    exits 0, and opens nothing."""
    _promote_by_hand(board, fake_gh, upto=None)    # main takes the trunk's tip: everything on it
    before = _github(fake_gh)

    assert main(["promote", "--no-review"]) == 0

    text = capsys.readouterr()
    assert f"nothing to promote: {RELEASE} has everything on {TRUNK}" in text.out + text.err
    state = _github(fake_gh)
    assert state["prs"] == before["prs"]                                 # nothing opened
    assert not [c for c in state["calls"] if c not in before["calls"] and
                (c[:2] == ["pr", "create"] or "PATCH" in c or "PUT" in c)]


def test_dry_run_prints_the_pr_and_changes_nothing(board, fake_gh, capsys):
    """--dry-run prints the title and the body promote would write, and changes nothing on GitHub."""
    _promote_by_hand(board, fake_gh)
    before = _github(fake_gh)

    assert main(["promote", "--dry-run", "--no-review"]) == 0

    text = capsys.readouterr()
    out = text.out + text.err
    assert f"Promote {TRUNK} to {RELEASE}: 3 tasks" in out          # the title it would write
    for tid in ("alpha-t04", "alpha-t02", "beta-t01"):
        assert f"`{tid}`" in out and CONTRACTS[tid][0].split(". ")[0] in out
    assert MERGE_SENTENCE in out
    state = _github(fake_gh)
    assert state["prs"] == before["prs"]                          # nothing opened or changed
    assert not [c for c in state["calls"] if c not in before["calls"] and
                (c[:2] == ["pr", "create"] or "PATCH" in c or "PUT" in c)]
    # release-review-t04: --dry-run posts no release review status either — not even the pending
    # one a PR written without a review of its head would carry
    assert _status_posts(state, _remote_tip(board, TRUNK)) == []


@pytest.mark.parametrize("plan_args", [[], ["--plan", "alpha"]])
def test_land_updates_the_promotion_pr_after_a_merge(land_board, home, fake_gh, monkeypatch, capsys, plan_args):
    """A land pass that merged a PR runs promote: the promotion PR is opened, and its URL logged. A
    promote failure is logged too, and stops neither that pass nor the next."""
    head = _pr_for(land_board, home, fake_gh, "alpha-t01", "main", "main")
    _passing_gates(home, "alpha-t01", head)
    _scripted_lander(monkeypatch, "MERGE")

    assert main(["land", "--no-sandbox", "--model", "fake:lander", *plan_args]) == 0

    assert open_db(home).task("alpha-t01")["status"] == "merged"
    state = _github(fake_gh)
    promotion = state["prs"]["main"]               # head the trunk, base land.release
    assert promotion["base"] == "release"
    assert promotion["title"] == "Promote main to release: 1 tasks"
    assert "alpha-t01" in promotion["body"] and "landed by factory land" in promotion["body"]
    assert promotion["url"] in capsys.readouterr().out      # land logs the promotion PR's URL

    # a promote failure — the release branch gone from the origin — stops no pass
    second = _pr_for(land_board, home, fake_gh, "alpha-t02", "main", "main")
    _passing_gates(home, "alpha-t02", second)
    _on_origin(land_board, ["push", "-q", "origin", "--delete", "refs/heads/release"])
    capsys.readouterr()

    assert main(["land", "--no-sandbox", "--model", "fake:lander"]) == 0

    assert open_db(home).task("alpha-t02")["status"] == "merged"
    text = capsys.readouterr()
    assert "promot" in (text.out + text.err).lower()         # the failure itself is logged


def test_promote_refuses_without_land_config(repo, home, fake_gh, monkeypatch, capsys):
    """Without land: in .factory/config.yaml, promote refuses exactly as land does: exit 1 and the
    same message, dry run or not."""
    monkeypatch.chdir(repo)                        # the fixture's config has no land: block

    assert main(["promote", "--no-review"]) == 1
    text = capsys.readouterr()
    assert ("land: is not configured in .factory/config.yaml: factory land merges only into a "
            "configured trunk") in text.out + text.err

    assert main(["promote", "--dry-run", "--no-review"]) == 1
    text = capsys.readouterr()
    assert "land: is not configured in .factory/config.yaml" in text.out + text.err


# ---------------------------- the release review `factory promote` runs (docs/plans/release-review.md)

RELEASE_MODEL = "fake:releaser"        # `--model SPEC`: the model the release role runs


class ScriptedReleaser(BaseChatModel):
    """Plays the releaser for `factory promote`'s review: one reply per model call, repeating the last
    when a script runs out, and recording every request it is sent and every tool binding it gets. The
    `plays` sink is shared across instances, so a reask's fresh model keeps the state."""

    plays: dict

    def __init__(self, **data):
        plays = data.get("plays")
        super().__init__(**data)
        if isinstance(plays, dict):
            object.__setattr__(self, "plays", plays)

    @property
    def _llm_type(self) -> str:
        return "scripted-releaser"

    def bind_tools(self, tools, **kwargs):
        self.plays.setdefault("_tools", []).append([getattr(t, "name", str(t)) for t in tools])
        self.plays.setdefault("_binds", []).append(dict(kwargs))
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        self.plays.setdefault("_seen", []).append(list(messages))
        script = self.plays.get("RELEASER") or [AIMessage("VERDICT: PROMOTE")]
        at = self.plays.get("_at", 0)
        self.plays["_at"] = at + 1
        return ChatResult(generations=[ChatGeneration(message=script[min(at, len(script) - 1)])])


class BlowsUp(ScriptedReleaser):
    """A release model whose every call fails, as a provider outage does."""

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        raise RuntimeError("the release model blew up")


def _scripted_release(monkeypatch, script, error: bool = False) -> list[str]:
    """Install the release model `factory promote` runs, and record every model spec it builds: the
    release role runs only where promote starts a review, so the specs are the reviews it ran."""
    specs: list[str] = []
    plays = {"RELEASER": list(script), "_tools": [], "_binds": [], "_seen": [], "_at": 0}

    def build(spec: str):
        specs.append(spec)
        return BlowsUp(plays=plays) if error else ScriptedReleaser(plays=plays)

    monkeypatch.setattr(agents, "build_model", build)
    return specs


def _release_report(notes=(), findings=(), verdict: str | None = "PROMOTE") -> str:
    """A releaser's report: release notes, findings, and a VERDICT line — or none at all, when
    `verdict` is None, which leaves the review without a verdict to parse."""
    parts = ["## Release notes\n" + "\n".join(f"- {note}" for note in notes) if notes else "",
             "## Findings\n" + "\n".join(f"- {finding}" for finding in findings) if findings else "",
             f"VERDICT: {verdict}" if verdict else ""]
    return "\n\n".join(part for part in parts if part)


def _release_reviews(home) -> list:
    """Every release review the board records, oldest first."""
    db = open_db(home)
    try:
        return db.conn.execute("SELECT * FROM release_reviews ORDER BY id").fetchall()
    finally:
        db.close()


def _status_posts(state: dict, sha: str) -> list[dict]:
    """Every commit status POST the gh double saw on `sha`, oldest first: the `-f` fields the API
    takes, as `gh api -X POST repos/{owner}/{repo}/statuses/SHA` sends them."""
    posts = []
    for call in state["calls"]:
        path = next((a for a in call if str(a).startswith("repos/") and f"/statuses/{sha}" in str(a)),
                    None)
        if path is None or call[0] != "api":
            continue
        assert path == f"repos/{{owner}}/{{repo}}/statuses/{sha}" and "POST" in call, call
        fields = {}
        for i, arg in enumerate(call):
            if arg in ("-f", "--field", "-F", "--raw-field") and "=" in call[i + 1]:
                key, value = call[i + 1].split("=", 1)
                fields[key] = value
        posts.append(fields)
    return posts


def test_promote_by_hand_reviews_the_head_once_and_opens_the_pr_with_it(
        board, home, fake_gh, monkeypatch, capsys):
    """`factory promote` run by hand reviews origin/TRUNK's head once — before it writes the PR — and
    opens the PR with that review: the body carries the review's release notes, then the review itself
    — **PROMOTE**, the head's 12-character sha, --model's model and the review's cost, then the
    report's findings, cut when they run long with a pointer to `factory promote --show` — then the
    plan sections, other commits and merge instructions, as before. A promote that runs again at the
    same head reuses the recorded review and runs no agent; --dry-run prints the body without an
    agent; --show prints the newest review in full; and with nothing to promote it runs no review."""
    _promote_by_hand(board, fake_gh)                  # alpha-t01 is on main already: not promoted again
    head = _remote_tip(board, TRUNK)
    notes = ("`alpha` ships its landing rules.", "Try first: `factory land --dry-run`.")
    findings = tuple(f"src/big.txt:{i}: finding {i} ships in this release [minor]" for i in range(250))
    report = _release_report(notes, findings)
    specs = _scripted_release(monkeypatch, [call("git_diff", stat=True), AIMessage(report)])
    monkeypatch.setattr(prices, "cost", lambda *a, **k: 0.2)    # two model calls: a $0.40 review

    assert main(["promote", "--model", RELEASE_MODEL]) == 0

    # one release review of origin/trunk's head, run with --model's spec, recorded on the board
    assert specs == [RELEASE_MODEL]
    reviews = _release_reviews(home)
    assert len(reviews) == 1
    assert (reviews[0]["head"], reviews[0]["outcome"], reviews[0]["model"]) == (
        head, "promote", RELEASE_MODEL)
    assert reviews[0]["cost_usd"] == pytest.approx(0.4)

    # ...and the PR it opened carries the body's sections in order
    state = _github(fake_gh)
    assert state["prs"][TRUNK]["title"] == f"Promote {TRUNK} to {RELEASE}: 3 tasks"
    body = state["prs"][TRUNK]["body"]
    assert list(_sections(body)) == ["Release notes", "Release review", "alpha", "beta",
                                     "Other commits", "Merge with history"]
    assert _section_lines(body, "Release notes") == [f"- {note}" for note in notes]
    review = _section_lines(body, "Release review")
    assert review[0] == f"**PROMOTE** at {head[:12]} · {RELEASE_MODEL} · $0.40"
    assert findings[0] in body                            # the report's findings, ...
    assert findings[-1] not in body                        # ...cut when they run long, ...
    assert "factory promote --show" in body               # ...with a pointer to the whole report
    for tid in ("alpha-t04", "alpha-t02", "beta-t01"):
        _assert_task_line(_task_line(body, tid), fake_gh, tid)
    assert _section_lines(body, "Other commits") == [f"- {DIRECT_COMMIT}"]
    assert body.rstrip().endswith(MERGE_SENTENCE)

    # --show prints that newest review in full: the head, outcome, model and cost, then the report
    assert main(["promote", "--show"]) == 0
    shown = capsys.readouterr()
    assert specs == [RELEASE_MODEL]
    for part in (head[:12], RELEASE_MODEL, "$0.40", "VERDICT: PROMOTE", *notes,
                 findings[0], findings[-1]):
        assert part in shown.out + shown.err, part

    # a promote that runs again at the same head reuses the recorded review: no agent runs
    assert main(["promote"]) == 0
    assert specs == [RELEASE_MODEL]                        # the release role did not run again
    assert len(_release_reviews(home)) == 1                # ...and nothing more was recorded
    assert _github(fake_gh)["prs"][TRUNK]["body"] == body  # the one PR, carrying the reused review

    # --dry-run runs no agent either, and prints the body it would write: the recorded review's
    before = _github(fake_gh)
    assert main(["promote", "--dry-run"]) == 0
    out = capsys.readouterr()
    assert specs == [RELEASE_MODEL]
    assert f"**PROMOTE** at {head[:12]} · {RELEASE_MODEL} · $0.40" in out.out + out.err
    assert _github(fake_gh)["prs"] == before["prs"]        # nothing opened or changed

    # with nothing to promote it runs no review, as before
    _promote_by_hand(board, fake_gh, upto=None)            # a human takes the trunk whole to main
    capsys.readouterr()
    assert main(["promote"]) == 0
    out = capsys.readouterr()
    assert specs == [RELEASE_MODEL]                        # no review ran
    assert "nothing to promote" in out.out + out.err


def test_an_older_review_is_marked_out_of_date(board, home, fake_gh, monkeypatch, capsys):
    """The newest review being of an older head marks the promotion out of date: a PR written without
    a fresh review has no Release notes section, and its Release review section names the head it
    lacks and the head the last review was of, both as 12-character shas. `--no-review` writes the PR
    that way without running the review, and `--dry-run` prints the same body; the release-has-commits
    warning still comes first when there is one."""
    _promote_by_hand(board, fake_gh)                  # alpha-t01 is on main already: not promoted again
    old = _remote_tip(board, TRUNK)
    specs = _scripted_release(monkeypatch, [call("git_diff", stat=True),
                                           AIMessage(_release_report(
                                               notes=("`alpha` holds this release back.",),
                                               findings=("src/one.txt:1: a finding that ships anyway [major]",),
                                               verdict="HOLD"))])
    monkeypatch.setattr(prices, "cost", lambda *a, **k: 0.3)    # two model calls: a $0.60 review

    assert main(["promote", "--model", RELEASE_MODEL]) == 0     # the old head gets its review

    reviews = _release_reviews(home)
    assert len(reviews) == 1
    assert (reviews[0]["head"], reviews[0]["outcome"]) == (old, "hold")
    body = _github(fake_gh)["prs"][TRUNK]["body"]
    assert _section_lines(body, "Release review")[0] == \
        f"**HOLD** at {old[:12]} · {RELEASE_MODEL} · $0.60"      # ...rendered as **HOLD**
    assert _section_lines(body, "Release notes") == ["- `alpha` holds this release back."]

    # the trunk moves, and the release branch takes a hotfix: the recorded review is of an older head
    _commit_on_origin(board, TRUNK, "Move the trunk forward", "next.txt", "the trunk moved\n")
    new = _remote_tip(board, TRUNK)
    _hotfix(board)

    assert main(["promote", "--no-review"]) == 0        # --no-review: written with no review run

    assert specs == [RELEASE_MODEL]                     # the release role never ran
    assert len(_release_reviews(home)) == 1             # ...and nothing more was recorded
    body = _github(fake_gh)["prs"][TRUNK]["body"]
    warning = (f"{RELEASE} has 1 commits {TRUNK} lacks: merge {RELEASE} into {TRUNK} "
               "so the promotion stays a clean merge")
    assert body.lstrip().splitlines()[0].strip() == warning      # the warning still comes first
    sections = _sections(body)
    assert list(sections) == ["Release review", "alpha", "beta", "Other commits", "Merge with history"]
    assert sections["Release review"] == [
        f"Not reviewed at {new[:12]}: the last review was of {old[:12]}. "
        "Run factory promote to review this head."]
    assert "Release notes" not in sections              # the older review's notes are not reused
    assert [line.removeprefix("- ") for line in sections["Other commits"]] == \
        [DIRECT_COMMIT, "Move the trunk forward"]
    assert body.rstrip().endswith(MERGE_SENTENCE)

    # --dry-run prints the same body, from whatever review the board records — no agent either
    before = _github(fake_gh)
    capsys.readouterr()
    assert main(["promote", "--dry-run"]) == 0
    out = capsys.readouterr()
    assert specs == [RELEASE_MODEL]
    assert (f"Not reviewed at {new[:12]}: the last review was of {old[:12]}. "
            "Run factory promote to review this head.") in out.out + out.err
    assert _github(fake_gh)["prs"] == before["prs"]      # nothing opened or changed


def test_a_failed_release_review_still_writes_the_pr_and_exits_1(
        board, home, fake_gh, monkeypatch, capsys):
    """A review that ends without a verdict, or whose run fails, still writes the PR: the body's
    Release review section says the review failed at the head and why, and promote prints the same
    reason to stderr and exits 1. Each failure is recorded on the board — and never reused, so the
    next promote runs the release role again."""
    _promote_by_hand(board, fake_gh)                  # alpha-t01 is on main already: not promoted again
    head = _remote_tip(board, TRUNK)
    monkeypatch.setattr(agents, "MODEL_RETRY", {"max_retries": 1, "initial_delay": 0.0})
    specs = _scripted_release(monkeypatch, [], error=True)       # the release model blows up
    before = _github(fake_gh)

    assert main(["promote", "--model", RELEASE_MODEL]) == 1

    assert specs == [RELEASE_MODEL]                              # the release role ran, and failed
    text = capsys.readouterr()
    assert "release review failed: the release model blew up" in text.err
    reviews = _release_reviews(home)
    assert len(reviews) == 1
    assert (reviews[0]["head"], reviews[0]["outcome"]) == (head, "error")
    state = _github(fake_gh)
    created = [c for c in state["calls"] if c[:2] == ["pr", "create"]]
    created = [c for c in created if c not in before["calls"]]
    assert len(created) == 1                                     # the PR was still written
    # release-review-t04: and that head carries the status that says the review failed, pointing
    # at the PR — the same error status a review that ends without a verdict posts
    failed_status = {"state": "error", "context": "release review",
                     "description": "release review failed: run factory promote again",
                     "target_url": state["prs"][TRUNK]["url"]}
    assert _status_posts(state, head) == [failed_status]
    body = state["prs"][TRUNK]["body"]
    assert _section_lines(body, "Release review")[0] == \
        f"Release review failed at {head[:12]}: the release model blew up"
    assert set(_promoted(body)) == {"alpha-t04", "alpha-t02", "beta-t01"}    # the rest as ever
    assert body.rstrip().endswith(MERGE_SENTENCE)

    # a review without a verdict fails the same way — and a failed review is never reused
    report = _release_report(notes=("nothing decided yet",),
                             findings=("src/one.txt:1: a finding without a verdict [minor]",),
                             verdict=None)
    specs = _scripted_release(monkeypatch, [call("git_diff", stat=True), AIMessage(report)])

    assert main(["promote", "--model", RELEASE_MODEL]) == 1

    assert specs == [RELEASE_MODEL]                    # the failed review was not reused: it ran again
    text = capsys.readouterr()
    reviews = _release_reviews(home)
    assert [row["outcome"] for row in reviews] == ["error", "no_verdict"]
    state = _github(fake_gh)
    assert len([p for p in state["prs"].values() if p["base"] == RELEASE]) == 1   # still the one PR
    assert _status_posts(state, head) == [failed_status, failed_status]    # posted again, not reused
    body = state["prs"][TRUNK]["body"]
    failed = re.fullmatch(rf"Release review failed at {re.escape(head[:12])}: (.+)",
                          _section_lines(body, "Release review")[0])
    assert failed, body                                 # a reason, not a verdict: the review failed
    assert f"release review failed: {failed.group(1)}" in text.err
    assert set(_promoted(body)) == {"alpha-t04", "alpha-t02", "beta-t01"}
    assert body.rstrip().endswith(MERGE_SENTENCE)


def test_land_promotes_without_a_release_review(land_board, home, fake_gh, monkeypatch, capsys):
    """`factory land`'s promote — the one it runs after a pass that merged — never runs the release
    role: no review is recorded and no release model is built, and the promotion PR it opens says the
    head was not reviewed yet. `factory promote --show` then has nothing newer than that to print but
    its one line saying so."""
    head = _pr_for(land_board, home, fake_gh, "alpha-t01", "main", "main")
    _passing_gates(home, "alpha-t01", head)
    specs = _scripted_release(monkeypatch, [])          # a scripted releaser, should land ever run it
    _scripted_lander(monkeypatch, "MERGE")

    assert main(["land", "--no-sandbox", "--model", "fake:lander"]) == 0

    assert open_db(home).task("alpha-t01")["status"] == "merged"
    assert _release_reviews(home) == []                 # land's promote ran no review...
    assert specs == []                                 # ...and built no release model
    promotion = _github(fake_gh)["prs"]["main"]         # head the trunk, base land.release
    assert (promotion["base"], promotion["title"]) == ("release", "Promote main to release: 1 tasks")
    body = promotion["body"]
    sections = _sections(body)
    assert list(sections) == ["Release review", "alpha", "Merge with history"]
    assert sections["Release review"] == ["Not reviewed yet: run factory promote."]
    assert "Release notes" not in sections             # nothing was reviewed: no notes to reuse
    assert "landed by factory land" in _task_line(body, "alpha-t01")
    assert body.rstrip().endswith(promote.MERGE_INSTRUCTION.format(trunk="main", release="release"))

    # release-review-t04: and it leaves the trunk's new head pending, the status that says so, with
    # the promotion PR as what it points at
    landed = _remote_tip(land_board, "main")
    assert _status_posts(_github(fake_gh), landed) == [{
        "state": "pending", "context": "release review",
        "description": "not reviewed: run factory promote", "target_url": promotion["url"]}]

    assert main(["promote", "--show"]) == 0
    text = capsys.readouterr()
    assert "no release review yet" in text.out + text.err


def test_land_logs_a_release_review_status_it_cannot_post(land_board, home, fake_gh, monkeypatch, capsys):
    """A status land's promote cannot post stops no pass (release-review-t04): the merge stands, the
    promotion PR is written, the failure is logged with its reason, and the pass exits 0 — the head
    simply carries no release review status at all."""
    head = _pr_for(land_board, home, fake_gh, "alpha-t01", "main", "main")
    _passing_gates(home, "alpha-t01", head)
    _scripted_lander(monkeypatch, "MERGE")
    state = _github(fake_gh)
    state["refuse_status_posts"] = True          # GitHub refusing the POST, as a token without the
    fake_gh.write_text(json.dumps(state))        # permission to set statuses does
    capsys.readouterr()

    assert main(["land", "--no-sandbox", "--model", "fake:lander"]) == 0

    assert open_db(home).task("alpha-t01")["status"] == "merged"
    text = capsys.readouterr()
    assert "couldn't set the release review status:" in text.out + text.err
    assert "Resource not accessible by integration" in text.out + text.err
    state = _github(fake_gh)
    promotion = state["prs"]["main"]             # the PR was written before the POST failed
    assert (promotion["base"], promotion["title"]) == ("release", "Promote main to release: 1 tasks")
    landed = _remote_tip(land_board, "main")
    assert _status_posts(state, landed) == [{    # the POST was attempted, as land's promote makes it ...
        "state": "pending", "context": "release review",
        "description": "not reviewed: run factory promote", "target_url": promotion["url"]}]
    assert "statuses" not in state.get("commits", {}).get(landed, {})   # ... but nothing was stored


def test_promote_sets_the_release_review_status_on_the_head(
        board, home, fake_gh, monkeypatch, capsys):
    """The review's commit status, for main's branch protection to require (release-review-t04):
    `factory promote` posts it on the trunk head through gh api -X POST
    repos/{owner}/{repo}/statuses/SHA — context `release review`, the promotion PR's URL as its
    target — PROMOTE as success, HOLD as failure with the number of blocker and major findings, a
    review that failed as error, and a PR written without a review of its head (`--no-review`, as
    factory land's promote writes it) as pending. A reused review posts its status again, --dry-run
    posts nothing, and a status that cannot be posted is reported — promote exits 1 — with the head
    left as the posts that made it set it."""
    _promote_by_hand(board, fake_gh)     # alpha-t01 is on main already: what's left is what lands next
    head = _remote_tip(board, TRUNK)

    # HOLD: a blocker, a major and a minor finding — two blocking findings, the minor one not counted
    hold = _release_report(
        notes=("`alpha` ships its landing rules.",),
        findings=("src/one.txt:1: the first finding blocks the release [blocker]",
                  "src/two.txt:2: the second finding blocks the release too [major]",
                  "src/three.txt:3: the third finding ships anyway [minor]"),
        verdict="HOLD")
    specs = _scripted_release(monkeypatch, [call("git_diff", stat=True), AIMessage(hold)])

    assert main(["promote", "--model", RELEASE_MODEL]) == 0

    url = _github(fake_gh)["prs"][TRUNK]["url"]
    failure = {"state": "failure", "context": "release review",
               "description": "HOLD: 2 blocking findings, see the promotion PR", "target_url": url}
    assert _status_posts(_github(fake_gh), head) == [failure]
    assert _section_lines(_github(fake_gh)["prs"][TRUNK]["body"], "Release review")[0] \
        .startswith(f"**HOLD** at {head[:12]}")                    # the PR carries the HOLD too
    assert "src/two.txt:2: the second finding blocks the release too [major]" in \
        _github(fake_gh)["prs"][TRUNK]["body"]
    # the gh double keeps the status first among the head's statuses, as GitHub lists the newest
    # first, so /commits/SHA/status returns it
    assert json.loads(_gh(board, "api", f"repos/{{owner}}/{{repo}}/commits/{head}/status")) \
        ["statuses"] == [failure]

    # a reused review posts its status again: the same head reuses the review, and no model runs
    assert main(["promote"]) == 0
    assert specs == [RELEASE_MODEL] and len(_release_reviews(home)) == 1
    assert _status_posts(_github(fake_gh), head) == [failure, failure]

    # PROMOTE: a fresh head gets a fresh review — success, whatever minor findings it carries
    _commit_on_origin(board, TRUNK, "Move the trunk forward", "next.txt", "the trunk moved\n")
    fresh = _remote_tip(board, TRUNK)
    _scripted_release(monkeypatch, [call("git_diff", stat=True), AIMessage(_release_report(
        notes=("`alpha` ships its landing rules.",),
        findings=("src/one.txt:1: a minor finding that ships anyway [minor]",), verdict="PROMOTE"))])

    assert main(["promote", "--model", RELEASE_MODEL]) == 0

    success = {"state": "success", "context": "release review",
               "description": "PROMOTE: no blocking findings", "target_url": url}
    assert _status_posts(_github(fake_gh), fresh) == [success]

    # --dry-run posts nothing: not even the review that head already has
    assert main(["promote", "--dry-run"]) == 0
    assert _status_posts(_github(fake_gh), fresh) == [success]

    # a review that failed posts error — and promote exits 1
    _commit_on_origin(board, TRUNK, "Move the trunk forward again", "next2.txt",
                      "the trunk moved again\n")
    failing = _remote_tip(board, TRUNK)
    specs = _scripted_release(monkeypatch, [call("git_diff", stat=True), AIMessage(_release_report(
        notes=("The releaser reached no verdict.",),
        findings=("src/one.txt:1: the finding the releaser left unreviewed [major]",), verdict=None))])

    assert main(["promote", "--model", RELEASE_MODEL]) == 1

    error = {"state": "error", "context": "release review",
             "description": "release review failed: run factory promote again", "target_url": url}
    assert _status_posts(_github(fake_gh), failing) == [error]
    assert specs == [RELEASE_MODEL]

    # a PR written without a review of its head — --no-review, as factory land's promote writes
    # it — posts pending, the status that says what the head lacks
    _commit_on_origin(board, TRUNK, "Move the trunk once more", "next3.txt",
                      "the trunk moved once more\n")
    unreviewed = _remote_tip(board, TRUNK)

    assert main(["promote", "--no-review"]) == 0

    pending = {"state": "pending", "context": "release review",
               "description": "not reviewed: run factory promote", "target_url": url}
    assert _status_posts(_github(fake_gh), unreviewed) == [pending]

    # ... and the review of that head posts again: first among the head's statuses, newest first
    specs = _scripted_release(monkeypatch, [call("git_diff", stat=True), AIMessage(_release_report(
        notes=("`alpha` ships its landing rules.",),
        findings=("src/one.txt:1: one major finding blocks the release [major]",), verdict="HOLD"))])

    assert main(["promote", "--model", RELEASE_MODEL]) == 0

    held = {"state": "failure", "context": "release review",
            "description": "HOLD: 1 blocking findings, see the promotion PR", "target_url": url}
    assert _status_posts(_github(fake_gh), unreviewed) == [pending, held]
    assert [s["state"] for s in json.loads(
        _gh(board, "api", f"repos/{{owner}}/{{repo}}/commits/{unreviewed}/status"))["statuses"]] == \
        ["failure", "pending"]

    # a status that cannot be posted is reported with its reason, and promote exits 1: the reused
    # review posts no status, and the head keeps the ones that made it
    state = _github(fake_gh)
    state["refuse_status_posts"] = True          # GitHub refusing the POST, as a token without the
    fake_gh.write_text(json.dumps(state))        # permission to set statuses does
    capsys.readouterr()

    assert main(["promote"]) == 1

    text = capsys.readouterr()
    assert "couldn't set the release review status:" in text.out + text.err
    assert "Resource not accessible by integration" in text.out + text.err
    assert _status_posts(_github(fake_gh), unreviewed) == [pending, held, held]   # attempted ...
    assert [s["state"] for s in json.loads(
        _gh(board, "api", f"repos/{{owner}}/{{repo}}/commits/{unreviewed}/status"))["statuses"]] == \
        ["failure", "pending"]                                  # ... but nothing was stored


# --------------------------------------------------- the land pass fixtures, as tests/test_land.py drives it

def _passing_gates(home, tid, head):
    """The gates run a ready PR's head needs before the lander sees it."""
    db = open_db(home)
    db.finish_run(db.start_run(tid, "verify", db.task(tid)["attempts"], step="gates"), "pass",
                  "PASS unit_tests: gate table at the reviewed head", sha=head)
    db.close()


def _scripted_lander(monkeypatch, *decisions):
    """A lander script that writes the same run record as the real lander and captures its brief."""
    calls = []

    def review(**kwargs):
        decision = decisions[min(len(calls), len(decisions) - 1)] if decisions else "MERGE"
        calls.append(kwargs)
        report = {"MERGE": "The head is ready.\n\nVERDICT: MERGE",
                  "HOLD": "src/example.py:1: fix this finding.\n\nVERDICT: HOLD",
                  None: "The lander did not decide."}[decision]
        db, task = kwargs["db"], kwargs["task"]
        run_id = db.start_run(task.id, "land", db.task(task.id)["attempts"], step="review")
        outcome = "no_verdict" if decision is None else decision.lower()
        db.finish_run(run_id, outcome, report, sha=kwargs["head"])
        return land.lander.Review(decision, report, None)

    monkeypatch.setattr(land.lander, "review", review)
    return calls
