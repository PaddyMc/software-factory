"""The GitHub stand-in (tag-gate-t02) behind the `gh` it installs.

`factory.tag_gate.github.install` writes a `gh` that answers the factory's whole gh
surface against a local bare origin (docs/plans/tag-gate.md#the-github-stand-in): pull
requests follow their branches in the origin, a merge changes the origin the way GitHub
changes its repository, mergeability comes from a trial merge in a scratch clone, and a
commit's check runs come from running the project's commands at that commit, cached in
the stand-in's state.  Every call here runs the installed `gh` as a subprocess, with
sandboxed false, against a bare origin built in the test.
"""

import datetime as dt
import json
import os
import re
import shlex
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from factory import config

REPO = "local/notes"
USER = "you"
API = "repos/{owner}/{repo}"  # the literal placeholders the factory passes to `gh api`
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


# ---------------------------------------------------------------------------------------------- git


def _git(cwd: Path, *args: str) -> str:
    """git in `cwd` (a bare origin works too), committing under the identity the tests use."""
    out = subprocess.run(["git", *args], cwd=cwd, text=True, capture_output=True,
                         env={**os.environ, **GIT_ENV}, check=True)
    return out.stdout.strip()


def _origin(root: Path, files: dict, message: str = "init") -> tuple:
    """A bare `origin` holding one commit on `main`, plus a clone of it to build branches in."""
    origin, work = root / "origin.git", root / "work"
    work.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    _git(work, "init", "-q", "-b", "main")
    _git(work, "remote", "add", "origin", str(origin))
    _commit(work, message, files)
    _git(work, "push", "-q", "origin", "main")
    return origin, work


def _commit(work: Path, message: str, files: dict) -> str:
    """Commit `files` on the branch the clone has checked out.  Returns the new tip."""
    for name, text in files.items():
        path = work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", message)
    return _git(work, "rev-parse", "HEAD")


def _branch(work: Path, name: str, commits: list, start: str = "main") -> str:
    """A branch cut from `start` in the clone and pushed to the origin.  Returns its tip."""
    _git(work, "checkout", "-q", "-B", name, start)
    tip = ""
    for message, files in commits:
        tip = _commit(work, message, files)
    _git(work, "push", "-q", "origin", name)
    _git(work, "checkout", "-q", start)
    return tip


def _tip(origin: Path, ref: str) -> str:
    """The commit `ref` points at in the origin: what a push or a merge left behind."""
    return _git(origin, "rev-parse", ref)


def _paths(origin: Path, ref: str) -> list:
    return _git(origin, "ls-tree", "-r", "--name-only", ref).splitlines()


def _parents(origin: Path, ref: str) -> list:
    return _git(origin, "log", "-1", "--format=%P", ref).split()


def _subject(origin: Path, ref: str) -> str:
    return _git(origin, "log", "-1", "--format=%s", ref)


def _ci(root: Path) -> tuple:
    """The project's unit tests for the origins the tests build.

    Each command records the commit it ran at (a scratch clone is a git repository) and
    passes or fails on the commit's own `ci.txt`, so a green run proves the stand-in ran
    the commands at the commit it was asked about, and the counter it appends to counts
    how many times the commands ran at all.
    """
    runs = root / "ci-runs.txt"
    commands = [
        f"git rev-parse HEAD >> {shlex.quote(str(runs))}",
        "if grep -q '^ok$' ci.txt; then echo 'unit tests passed'; "
        "else echo 'unit tests failed'; exit 1; fi",
    ]
    return commands, runs


# --------------------------------------------------------------------------------------------- gh


def _install(root: Path, origin: Path, ci_commands: list) -> tuple:
    """install() drops the stand-in's `gh` in bin/ and creates its state file."""
    bin_dir, state = root / "bin", root / "state" / "github.json"
    bin_dir.mkdir(exist_ok=True)
    state.parent.mkdir(parents=True, exist_ok=True)
    from factory.tag_gate.github import install  # the module under test
    install(bin_dir=bin_dir, state=state, origin=origin, ci_commands=list(ci_commands),
            sandbox_config=config.SandboxConfig(), sandboxed=False)
    return bin_dir / "gh", state


class Gh:
    """The installed `gh`, run as a subprocess the way the factory runs it."""

    def __init__(self, gh_path: Path, cwd: Path):
        self.path, self.cwd, self.count = gh_path, cwd, 0

    def run(self, *args: str, check: bool = True, input: str | None = None) -> subprocess.CompletedProcess:
        self.count += 1
        return subprocess.run([str(self.path), *args], cwd=self.cwd, text=True, input=input,
                               capture_output=True, env={**os.environ, **GIT_ENV}, check=check)

    def text(self, *args: str) -> str:
        return self.run(*args).stdout.strip()

    def json(self, *args: str):
        return json.loads(self.run(*args).stdout)

    def pages(self, *args: str) -> list:
        return _documents(self.run(*args).stdout)


def _documents(text: str) -> list:
    """The JSON documents a call printed: `--paginate` answers in one or more pages."""
    decoder, documents, i = json.JSONDecoder(), [], 0
    while i < len(text):
        while i < len(text) and text[i].isspace():
            i += 1
        if i >= len(text):
            break
        document, i = decoder.raw_decode(text, i)
        documents.append(document)
    return documents


def _listed(pages: list) -> list:
    """The entries a `--paginate` listing returned, across every page."""
    entries = []
    for page in pages:
        assert isinstance(page, list), page
        entries.extend(page)
    return entries


def _create(gh: "Gh", head: str, title: str, body: str = "Task.", draft: bool = False) -> str:
    """`gh pr create`: the factory reads the url off the last line it prints."""
    args = ["pr", "create", "--base", "main", "--head", head, "--title", title, "--body", body]
    if draft:
        args.append("--draft")
    out = gh.run(*args)
    url = out.stdout.strip().splitlines()[-1]
    assert re.search(r"^https?://.*/\d+/?$", url), url
    return url


def _number(url: str) -> str:
    """The PR number, the way factory.github.PR_NUMBER takes it from a url."""
    match = re.search(r"/(\d+)/?$", url)
    assert match, url
    return match.group(1)


def _merge(gh: "Gh", url: str, sha: str, method: str = "squash",
           check: bool = True) -> subprocess.CompletedProcess:
    """The PUT the lander makes, with its sha guard and its merge method."""
    return gh.run("api", "-X", "PUT", f"{API}/pulls/{_number(url)}/merge",
                  "-f", f"merge_method={method}", "-f", f"sha={sha}", check=check)


def _merge_sha(value) -> str:
    """The commit a merge reports: the oid itself, or the object GitHub wraps it in."""
    return value.get("oid") if isinstance(value, dict) else value


def _job_id(run: dict) -> str:
    """The job whose log the factory reads: factory.ci takes it from the run's detailsUrl."""
    match = re.search(r"/actions/runs/\d+/job/(\d+)", str(run.get("detailsUrl", "")))
    if match:
        return match.group(1)
    assert run.get("id") is not None, run
    return str(run["id"])


def _iso(value: str) -> dt.datetime:
    parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)


def _read_state(state: Path) -> dict:
    """The stand-in's state: the file install created, however it is laid out."""
    if state.is_file():
        text = state.read_text()
        return json.loads(text) if text.strip() else {}
    merged = {}
    for path in sorted(state.glob("*.json")):  # install may keep its state in a directory
        merged.update(json.loads(path.read_text()))
    return merged


def _argvs(state: dict, key: str) -> list:
    """Every call the state recorded under `key`, normalised to its list of arguments."""
    argvs = []
    for entry in state.get(key, []):
        if isinstance(entry, dict):  # a record may carry more than the arguments
            value = next((entry[name] for name in ("argv", "args", "command", "call")
                          if isinstance(entry.get(name), (list, tuple))), None)
            entry = value if value is not None else [json.dumps(entry, sort_keys=True)]
        argvs.append([str(arg) for arg in entry])
    return argvs


def _has(argvs: list, *tokens: str) -> bool:
    """Whether a recorded call carries every token somewhere in its arguments."""
    return any(all(any(str(token) in str(arg) for arg in argv) for token in tokens)
               for argv in argvs)


def _launcher_names_current_interpreter(launcher: str) -> bool:
    """install writes a `gh` that runs the stand-in with the interpreter that installed it."""
    for path in (sys.executable, os.path.realpath(sys.executable)):
        if path in launcher or shlex.quote(path) in launcher:
            return True
    return False


# --------------------------------------------------------------------------------------------tests


def test_a_pr_follows_its_branch_in_the_origin(tmp_path: Path) -> None:
    origin, work = _origin(tmp_path, {"src/notes.txt": "init\n"})
    first = _branch(work, "factory/demo-t01", [("Add a", {"src/a.txt": "a\n"})])
    gh_path, state_path = _install(tmp_path, origin, _ci(tmp_path)[0])
    gh = Gh(gh_path, work)

    # install wrote an executable gh that runs the stand-in with this interpreter,
    # and it created the state file every call locks, reads and writes
    assert os.access(gh_path, os.X_OK)
    launcher = gh_path.read_text(errors="replace")
    assert _launcher_names_current_interpreter(launcher), launcher
    assert isinstance(_read_state(state_path), dict)

    # the modelled repository, its default branch and the caller's permission
    assert gh.json("repo", "view") == {"nameWithOwner": REPO}
    assert gh.json("api", f"{API}/collaborators/{USER}/permission") == {"permission": "admin"}

    # pr create, as a draft the way the factory claims a PR
    url = _create(gh, "factory/demo-t01", "Add a", "Task demo-t01.", draft=True)
    number = _number(url)
    assert gh.json("api", f"{API}/pulls/{number}") == {"user": {"login": USER}}

    # --json selects fields: exactly the ones the caller asked for
    fields = "url,headRefName,baseRefName,title,body,isDraft,state,headRefOid,commits,files"
    pr = gh.json("pr", "view", url, "--json", fields)
    assert set(pr) == set(fields.split(","))
    assert pr["url"] == url
    assert (pr["headRefName"], pr["baseRefName"]) == ("factory/demo-t01", "main")
    assert (pr["title"], pr["body"]) == ("Add a", "Task demo-t01.")
    assert pr["isDraft"] is True
    assert pr["state"] == "OPEN"
    assert pr["headRefOid"] == first
    oids = [commit["oid"] for commit in pr["commits"]]
    assert oids[-1] == first and _tip(origin, "main") not in oids
    assert sorted(change["path"] for change in pr["files"]) == ["src/a.txt"]
    assert gh.text("pr", "view", url, "--json", "state", "-q", ".state") == "OPEN"

    # the factory publishes a draft PR through graphql, with the id --json id reports
    node_id = gh.text("pr", "view", url, "--json", "id", "-q", ".id")
    assert node_id
    query = ('mutation { markPullRequestReadyForReview(input: {pullRequestId: "%s"}) '
             "{ markPullRequestReadyForReview { clientMutationId } } }" % node_id)
    answered = gh.json("api", "graphql", "-f", f"query={query}", "-f", f"id={node_id}")
    assert "data" in answered
    assert gh.json("pr", "view", url, "--json", "isDraft")["isDraft"] is False

    # the pipeline's lookup of an open PR for a branch, and of no PR for another one
    reuse = gh.run("pr", "list", "--head", "factory/demo-t01", "--state", "open",
                   "--json", "url", "-q", ".[0].url // empty")
    assert reuse.stdout.strip() == url
    empty = gh.run("pr", "list", "--head", "factory/no-such-branch", "--state", "open",
                   "--json", "url", "-q", ".[0].url // empty")
    assert empty.returncode == 0 and empty.stdout.strip() == ""

    # a rework lands on the branch: the PR moves with it, with no other call
    _git(work, "checkout", "-q", "factory/demo-t01")
    rework = _commit(work, "Rework a", {"src/b.txt": "b\n"})
    _git(work, "push", "-q", "origin", "factory/demo-t01")
    pr = gh.json("pr", "view", url, "--json", "headRefOid,commits,files")
    assert pr["headRefOid"] == rework
    assert pr["commits"][-1]["oid"] == rework
    assert sorted(change["path"] for change in pr["files"]) == ["src/a.txt", "src/b.txt"]

    # the PATCH the stacker uses to retarget, rename and rewrite a PR
    _branch(work, "factory/demo-t02", [("Add c", {"src/c.txt": "c\n"})])
    gh.run("api", "-X", "PATCH", f"{API}/pulls/{number}", "-f", "base=factory/demo-t02",
           "-f", "title=Add a, retargeted", "-f", "body=Now stacked on demo-t02.")
    pr = gh.json("pr", "view", url, "--json", "baseRefName,title,body")
    assert pr == {"baseRefName": "factory/demo-t02", "title": "Add a, retargeted",
                  "body": "Now stacked on demo-t02."}

    # the labels the lander hands a PR over with
    gh.run("label", "create", "factory:land", "--color", "ededed")
    labels = [label["name"] for label in gh.json("label", "list", "--json", "name")]
    assert "factory:land" in labels
    gh.run("pr", "edit", url, "--add-label", "factory:land")

    # and the calls land makes for its own label, which send their JSON on stdin
    gh.run("api", "-X", "POST", f"{API}/labels", "--input", "-",
           input=json.dumps({"name": "factory: needs human in loop", "color": "ededed"}))
    gh.run("api", "-X", "POST", f"{API}/issues/{number}/labels", "--input", "-",
           input=json.dumps({"labels": ["factory: needs human in loop"]}))
    on_pr = [label["name"] for label in gh.json("api", f"{API}/issues/{number}/labels")]
    assert on_pr == ["factory:land", "factory: needs human in loop"]
    missing = gh.run("api", "-X", "PATCH", f"{API}/labels/factory%3A%20needs%20you", "--input", "-",
                     input=json.dumps({"new_name": "factory: needs human in loop"}), check=False)
    assert missing.returncode and "HTTP 404" in missing.stderr      # land reads the code: nothing to rename
    gh.run("api", "-X", "PATCH", f"{API}/labels/factory%3A%20needs%20human%20in%20loop", "--input", "-",
           input=json.dumps({"new_name": "renamed"}))
    assert [label["name"] for label in gh.json("api", f"{API}/issues/{number}/labels")] == ["factory:land", "renamed"]
    gh.run("api", "-X", "DELETE", f"{API}/issues/{number}/labels/renamed")
    assert [label["name"] for label in gh.json("api", f"{API}/issues/{number}/labels")] == ["factory:land"]

    # every call is recorded in the state
    recorded = _argvs(_read_state(state_path), "calls")
    assert len(recorded) >= gh.count, (len(recorded), gh.count)
    assert _has(recorded, "pr", "create")
    assert _has(recorded, "repo", "view")
    assert _has(recorded, "api", f"pulls/{number}")


def test_a_merge_changes_the_base_branch_in_the_origin(tmp_path: Path) -> None:
    started = dt.datetime.now(dt.timezone.utc)
    origin, work = _origin(tmp_path, {"src/notes.txt": "init\n"})
    a = _branch(work, "factory/squash-t01", [("Add a", {"src/a.txt": "a\n"})])
    b = _branch(work, "factory/merge-t01", [("Add b", {"src/b.txt": "b\n"})])
    c = _branch(work, "factory/rebase-t01", [("Add c", {"src/c.txt": "c\n"})])
    gh_path, _ = _install(tmp_path, origin, ["true"])
    gh = Gh(gh_path, work)
    url_a = _create(gh, "factory/squash-t01", "Add a")
    url_b = _create(gh, "factory/merge-t01", "Add b")
    url_c = _create(gh, "factory/rebase-t01", "Add c")

    # the promotion PR lookup: --head and --base together
    found = gh.json("pr", "list", "--head", "factory/squash-t01", "--base", "main",
                    "--state", "open", "--limit", "1", "--json", "url,body")
    assert [pr["url"] for pr in found] == [url_a]

    # the sha guard: a merge with the wrong head sha is refused, and main does not move
    old_main = _tip(origin, "main")
    refused = _merge(gh, url_a, "0" * 40, check=False)
    assert refused.returncode == 1, (refused.returncode, refused.stdout, refused.stderr)
    assert "message" in json.loads(refused.stdout)
    assert _tip(origin, "main") == old_main

    # a squash merge: main in the origin gains the squashed commit, and the PR reports it
    merged = json.loads(_merge(gh, url_a, a).stdout)
    squashed = _tip(origin, "main")
    assert merged["sha"] == squashed and merged["merged"] is True
    assert _parents(origin, "main") == [old_main]
    assert "src/a.txt" in _paths(origin, "main")
    pr = gh.json("pr", "view", url_a, "--json", "state,mergeCommit,mergedAt")
    assert pr["state"] == "MERGED"
    assert _merge_sha(pr["mergeCommit"]) == squashed
    assert (started <= _iso(pr["mergedAt"])
            <= dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=1))

    # a merged PR is open no more, and merging it again is refused
    assert gh.text("pr", "list", "--head", "factory/squash-t01", "--state", "open",
                   "--json", "url", "-q", ".[0].url // empty") == ""
    again = _merge(gh, url_a, a, check=False)
    assert again.returncode == 1 and "message" in json.loads(again.stdout)
    assert _tip(origin, "main") == squashed

    # the merge method: a merge commit carrying both histories
    merged = json.loads(_merge(gh, url_b, b, method="merge").stdout)
    merge_tip = _tip(origin, "main")
    assert merged["sha"] == merge_tip
    assert sorted(_parents(origin, "main")) == sorted([squashed, b])
    assert "src/b.txt" in _paths(origin, "main")

    # the rebase method: the PR's commits replay on top of main
    merged = json.loads(_merge(gh, url_c, c, method="rebase").stdout)
    rebase_tip = _tip(origin, "main")
    assert merged["sha"] == rebase_tip
    assert rebase_tip != c
    assert _parents(origin, "main") == [merge_tip]
    assert _subject(origin, "main") == "Add c"
    assert "src/c.txt" in _paths(origin, "main")

    # the listing promote reads the merged PRs from
    listed = gh.json("pr", "list", "--state", "all", "--limit", "1000",
                     "--json", "headRefName,url,state,baseRefName,mergedAt,mergeCommit")
    by_head = {pr["headRefName"]: pr for pr in listed}
    assert sorted(by_head) == ["factory/merge-t01", "factory/rebase-t01", "factory/squash-t01"]
    for head, url, tip in (("factory/squash-t01", url_a, squashed),
                           ("factory/merge-t01", url_b, merge_tip),
                           ("factory/rebase-t01", url_c, rebase_tip)):
        assert by_head[head]["url"] == url
        assert by_head[head]["state"] == "MERGED"
        assert by_head[head]["mergedAt"]
        assert _merge_sha(by_head[head]["mergeCommit"]) == tip


def test_conflicting_and_behind_prs_are_reported(tmp_path: Path) -> None:
    origin, work = _origin(tmp_path, {"src/notes.txt": "line\n"})
    dirty = _branch(work, "factory/dirty-t01", [("Edit the note", {"src/notes.txt": "dirty\n"})])
    behind = _branch(work, "factory/behind-t01", [("Add behind", {"src/behind.txt": "behind\n"})])
    _git(work, "checkout", "-q", "main")
    _commit(work, "Move main", {"src/notes.txt": "main moved\n", "src/moved.txt": "moved\n"})
    _git(work, "push", "-q", "origin", "main")
    clean = _branch(work, "factory/clean-t01", [("Add clean", {"src/clean.txt": "clean\n"})])

    gh_path, _ = _install(tmp_path, origin, ["true"])
    gh = Gh(gh_path, work)
    heads = {"dirty": "factory/dirty-t01", "behind": "factory/behind-t01",
             "clean": "factory/clean-t01"}
    urls = {key: _create(gh, head, key.title()) for key, head in heads.items()}

    def _merge_state(url: str) -> tuple:
        pr = gh.json("pr", "view", url, "--json", "mergeable,mergeStateStatus")
        return pr["mergeable"], pr["mergeStateStatus"]

    # the trial merge: a conflict, a branch behind its base, and one that is clean
    assert _merge_state(urls["dirty"]) == ("CONFLICTING", "DIRTY")
    assert _merge_state(urls["behind"]) == ("MERGEABLE", "BEHIND")
    assert _merge_state(urls["clean"]) == ("MERGEABLE", "CLEAN")

    # mergeability is recomputed from the origin, and a trial merge leaves the origin alone
    refs = ["main"] + list(heads.values())
    before = {ref: _tip(origin, ref) for ref in refs}
    assert _merge_state(urls["dirty"]) == ("CONFLICTING", "DIRTY")
    assert {ref: _tip(origin, ref) for ref in refs} == before

    # main moves on, and the clean PR is behind it with no other call
    _git(work, "checkout", "-q", "main")
    _commit(work, "Move main again", {"src/again.txt": "again\n"})
    _git(work, "push", "-q", "origin", "main")
    assert _merge_state(urls["clean"]) == ("MERGEABLE", "BEHIND")
    assert _merge_state(urls["behind"]) == ("MERGEABLE", "BEHIND")

    # the PRs still follow their branches in the origin
    for key, tip in (("dirty", dirty), ("behind", behind), ("clean", clean)):
        head = gh.json("pr", "view", urls[key], "--json", "headRefOid")["headRefOid"]
        assert head == tip, key


def test_checks_run_the_project_commands_once_per_commit(tmp_path: Path) -> None:
    origin, work = _origin(tmp_path, {"src/notes.txt": "init\n"})
    good = _branch(work, "factory/good-t01",
                   [("Green", {"ci.txt": "ok\n", "src/good.txt": "good\n"})])
    bad = _branch(work, "factory/bad-t01", [("Red", {"ci.txt": "bad\n"})])
    commands, runs = _ci(tmp_path)
    gh_path, _ = _install(tmp_path, origin, commands)
    gh = Gh(gh_path, work)
    good_url = _create(gh, "factory/good-t01", "Green")
    bad_url = _create(gh, "factory/bad-t01", "Red")

    # nothing has asked for a commit's checks yet, so the project's commands have not run
    assert not runs.exists()

    # a PR's statusCheckRollup reports the one run for its head, on the first request
    pr = gh.json("pr", "view", good_url, "--json", "statusCheckRollup")
    assert [(run["name"], run["status"], run["conclusion"]) for run in pr["statusCheckRollup"]] \
        == [("ci", "COMPLETED", "SUCCESS")]
    assert runs.read_text().split() == [good]

    # the same run through the check-runs path the lander paginates over
    pages = gh.pages("api", "--paginate", f"{API}/commits/{good}/check-runs")
    assert sum(page["total_count"] for page in pages) == 1
    entries = [run for page in pages for run in page["check_runs"]]
    assert len(entries) == 1
    assert (entries[0]["name"], entries[0]["status"], entries[0]["conclusion"]) \
        == ("ci", "COMPLETED", "SUCCESS")
    log = gh.run("api", f"{API}/actions/jobs/{_job_id(entries[0])}/logs")
    assert "unit tests passed" in log.stdout

    # a second request for the same commit is the cached run: the commands do not run again
    gh.json("pr", "view", good_url, "--json", "statusCheckRollup")
    gh.json("api", f"{API}/commits/{good}/check-runs")
    assert runs.read_text().split() == [good]

    # another commit runs the commands once, at that commit, and fails when they fail
    pr = gh.json("pr", "view", bad_url, "--json", "statusCheckRollup")
    assert [(run["name"], run["status"], run["conclusion"]) for run in pr["statusCheckRollup"]] \
        == [("ci", "COMPLETED", "FAILURE")]
    assert runs.read_text().split() == [good, bad]
    check_runs = gh.json("api", f"{API}/commits/{bad}/check-runs")["check_runs"]
    assert [(run["name"], run["conclusion"]) for run in check_runs] == [("ci", "FAILURE")]
    log = gh.run("api", f"{API}/actions/jobs/{_job_id(check_runs[0])}/logs")
    assert "unit tests failed" in log.stdout

    # commits carry a check run, not a status: the status endpoint reports none
    status = gh.json("api", f"{API}/commits/{good}/status")
    assert status["statuses"] == [] and status["total_count"] == 0
    assert isinstance(status["state"], str) and status["state"]


def test_unsupported_calls_fail_loudly(tmp_path: Path) -> None:
    origin, work = _origin(tmp_path, {"src/notes.txt": "init\n"})
    _branch(work, "factory/demo-t01", [("Add a", {"src/a.txt": "a\n"})])
    gh_path, state_path = _install(tmp_path, origin, ["true"])
    gh = Gh(gh_path, work)
    url = _create(gh, "factory/demo-t01", "Add a")

    for args in (("run", "list", "--limit", "5"),          # GitHub Actions is not called
                 ("api", f"{API}/actions/runs"),
                 ("release", "list", "--limit", "1")):
        out = gh.run(*args, check=False)
        assert out.returncode == 2, (args, out.returncode, out.stdout, out.stderr)
        assert out.stdout == ""
        assert "gh stand-in: unsupported call:" in out.stderr
        assert all(str(arg) in out.stderr for arg in args), (args, out.stderr)

    # the state records the calls it refused, and the calls it answered
    state = _read_state(state_path)
    unsupported = _argvs(state, "unsupported")
    assert _has(unsupported, "run", "list", "--limit")
    assert _has(unsupported, "api", "actions/runs")
    assert _has(unsupported, "release", "list")
    assert not _has(unsupported, "pr", "create")
    recorded = _argvs(state, "calls")
    assert len(recorded) >= gh.count, (len(recorded), gh.count)
    assert _has(recorded, "pr", "create")
    assert _has(recorded, "run", "list")

    # a refused call costs nothing: the stand-in still answers the next one
    assert gh.json("repo", "view") == {"nameWithOwner": REPO}
    assert gh.json("pr", "view", url, "--json", "state")["state"] == "OPEN"


def test_concurrent_calls_keep_every_pr(tmp_path: Path) -> None:
    origin, work = _origin(tmp_path, {"src/notes.txt": "init\n"})
    names = [f"factory/parallel-{n}" for n in range(1, 9)]
    tips = {name: _branch(work, name, [(f"Add {name}", {f"src/{name.split('/')[-1]}.txt": "p\n"})])
            for name in names}
    gh_path, _ = _install(tmp_path, origin, ["true"])
    gh = Gh(gh_path, work)

    # eight factory processes open their PRs at once, and every one of them is kept
    with ThreadPoolExecutor(max_workers=len(names)) as pool:
        urls = list(pool.map(
            lambda name: _create(gh, name, f"Add {name}", f"Task for {name}."), names))
    assert len(set(urls)) == len(names)
    listed = gh.json("pr", "list", "--state", "all", "--limit", "1000",
                     "--json", "headRefName,url,state,baseRefName")
    assert sorted(pr["headRefName"] for pr in listed) == sorted(names)
    assert sorted(pr["url"] for pr in listed) == sorted(urls)
    assert all(pr["state"] == "OPEN" for pr in listed)

    # eight processes comment at once, and every comment is kept on its own PR
    bodies = {url: f"comment for {name}" for url, name in zip(urls, names)}

    def _comment(item):
        url, body = item
        gh.run("pr", "comment", url, "--body", body)
        return body

    with ThreadPoolExecutor(max_workers=len(urls)) as pool:
        list(pool.map(_comment, bodies.items()))

    def _comments(url: str) -> list:
        return gh.pages("api", f"{API}/issues/{_number(url)}/comments")

    with ThreadPoolExecutor(max_workers=len(urls)) as pool:
        listed_comments = list(pool.map(_comments, urls))
    for (url, body), comments in zip(bodies.items(), listed_comments):
        assert [c["body"] for c in _listed(comments)] == [body], url

    # the lander's comment paths: an issue comment through the api, with the id it gets
    first_number = _number(urls[0])
    gh.run("api", f"{API}/issues/{first_number}/comments", "-f", "body=from the lander")
    gh.run("api", f"{API}/issues/{first_number}/comments", "-f", "body=from the lander again")
    comments = _listed(gh.pages("api", "--paginate",
                                f"{API}/issues/{first_number}/comments?per_page=100"))
    assert sorted(c["body"] for c in comments) == sorted(
        [bodies[urls[0]], "from the lander", "from the lander again"])
    ids = [c["id"] for c in comments]
    assert len(ids) == 3 and len(set(ids)) == 3
    gh.run("api", "-X", "PATCH", f"{API}/issues/comments/{ids[0]}",
           "-f", "body=edited by the lander")
    comments = _listed(gh.pages("api", "--paginate",
                                f"{API}/issues/{first_number}/comments?per_page=100"))
    assert sorted(str(c["id"]) for c in comments) == sorted(str(i) for i in ids)
    edited = next(c for c in comments if str(c["id"]) == str(ids[0]))
    assert edited["body"] == "edited by the lander"        # the comment with that id, in place
    assert "from the lander" in [c["body"] for c in comments]

    # the review and comment listings the lander reads for human additions are answered
    assert _listed(gh.pages("api", "--paginate",
                            f"{API}/pulls/{first_number}/reviews?per_page=100")) == []
    assert _listed(gh.pages("api", "--paginate",
                            f"{API}/pulls/{first_number}/comments?per_page=100")) == []

    # two merges land at once, and both change the origin's base branch
    def _head(url):
        return names[urls.index(url)]

    def _land(url):
        return _merge(gh, url, tips[_head(url)], method="merge", check=False)

    with ThreadPoolExecutor(max_workers=2) as pool:
        landings = list(pool.map(_land, urls[:2]))
    assert all(out.returncode == 0 for out in landings), \
        [(out.returncode, out.stdout, out.stderr) for out in landings]
    for name in names[:2]:
        assert _git(origin, "show", f"main:src/{name.split('/')[-1]}.txt") == "p"
    listed = gh.json("pr", "list", "--state", "all", "--limit", "1000",
                     "--json", "headRefName,url,state,mergedAt,mergeCommit")
    states = {pr["headRefName"]: pr for pr in listed}
    for name in names[:2]:
        assert states[name]["state"] == "MERGED"
        assert states[name]["mergedAt"]
        assert _merge_sha(states[name]["mergeCommit"]) is not None
    assert all(states[name]["state"] == "OPEN" for name in names[2:])
    assert len(listed) == len(names)
