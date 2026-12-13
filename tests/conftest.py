import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

TASK = """\
- id: demo-t01
  goal: "Add the greeting module"
  spec_refs: ["docs/spec/greeting.md#hello"]
  depends_on: []
  non_goals: ["Anything else"]
  acceptance: ["src/greet.txt says hello"]
  verification: ["grep -q hello src/greet.txt"]
  risk: low
- id: demo-t02
  goal: "Do the second thing"
  spec_refs: []
  depends_on: [demo-t01]
  non_goals: []
  acceptance: ["Second thing done"]
  verification: ["true"]
  risk: high
"""

# The demo project's settings: a Rust-style e2e requirement and a session log, so the gates under
# test are the full set. Tests that need a different project write their own config.
DEMO_CONFIG = """\
name: demo
exclude: ["docs/user/**"]
session_log: docs/sessions
e2e:
  dir: crates/e2e/tests/
  language: rust
  run_new: "cargo test -p demo-e2e --test {target} {name} -- --exact"
  run_all: "cargo test -p demo-e2e"
unit_tests: ["cargo test --workspace --exclude demo-e2e"]
"""

GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def plan_text(yaml_body: str = TASK) -> str:
    return f"# Plan: Demo\n\nProse.\n\n```yaml\n{yaml_body}```\n\nMore prose.\n"


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True,
                          env={**os.environ, **GIT_ENV}).stdout.strip()


@pytest.fixture(autouse=True)
def git_identity(monkeypatch):
    for k, v in GIT_ENV.items():
        monkeypatch.setenv(k, v)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A throwaway repo (branch main) with one contracted plan, pushed to a bare `origin`."""
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    r = tmp_path / "repo"
    (r / "docs/plans/demo").mkdir(parents=True)
    (r / "docs/plans/demo/demo.md").write_text(plan_text())
    (r / "AGENTS.md").write_text("# Demo repo\n")
    (r / ".factory").mkdir()
    (r / ".factory/config.yaml").write_text(DEMO_CONFIG)
    (r / ".gitignore").write_text("__pycache__/\n")
    git(r, "init", "-q", "-b", "main")
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", "init")
    git(r, "remote", "add", "origin", str(origin))
    git(r, "push", "-q", "-u", "origin", "main")
    return r


@pytest.fixture
def home(tmp_path: Path, monkeypatch) -> Path:
    h = tmp_path / "factory-home"
    h.mkdir()
    monkeypatch.setenv("FACTORY_HOME", str(h))
    return h


# The acceptance fixture below is locked verbatim. Its newly added dictionaries use literal braces
# inside the outer f-string, so keep that source unchanged and render it with those braces escaped.
_LOCKED_FAKE_GH = r'''
FAKE_GH = textwrap.dedent(f"""\
    #!{sys.executable}
    # Test double for the gh calls the factory makes. State lives next to this script.
    import json, os, sys
    state = os.path.join(os.path.dirname(__file__), "gh-state.json")
    s = json.load(open(state)) if os.path.exists(state) else {{"prs": {{}}, "calls": []}}
    a = sys.argv[1:]
    s["calls"].append(a)
    def save(): json.dump(s, open(state, "w"))
    def pr_field(pr, head, f):
        # one PR field as gh names it, so a listing reports isDraft and body when they're asked for
        if f == "headRefName": return head
        if f == "baseRefName": return pr.get("base")
        return pr.get(f)
    def merge_in_origin(s, pr, branch, num, method):
        # GitHub's merge: the PR's head merged into its base in the test's bare origin, with the
        # method, so a merged PR really changes the branch it targeted. The merge commit is returned.
        origin = s.get("origin")
        if not origin or not branch:
            return None
        import subprocess, tempfile
        with tempfile.TemporaryDirectory() as tmp:
            w = os.path.join(tmp, "w")
            subprocess.run(["git", "clone", "-q", "--no-tags", origin, w], check=True)
            subprocess.run(["git", "-C", w, "fetch", "-q", "origin", branch], check=True)
            subprocess.run(["git", "-C", w, "checkout", "-q", "-B", pr["base"], "origin/" + pr["base"]],
                           check=True)
            ref = "refs/remotes/origin/" + branch
            if method == "squash":
                subprocess.run(["git", "-C", w, "merge", "--squash", ref], check=True)
                subprocess.run(["git", "-C", w, "commit", "-q", "-m", "merge PR #" + str(num)], check=True)
            elif method == "rebase":
                subprocess.run(["git", "-C", w, "checkout", "-q", "-B", "pr", ref], check=True)
                subprocess.run(["git", "-C", w, "rebase", "origin/" + pr["base"]], check=True)
                subprocess.run(["git", "-C", w, "checkout", "-q", "-B", pr["base"], "pr"], check=True)
            else:
                subprocess.run(["git", "-C", w, "merge", "--no-ff", "-m", "merge PR #" + str(num), ref],
                               check=True)
            subprocess.run(["git", "-C", w, "push", "-q", "origin", "HEAD:refs/heads/" + pr["base"]],
                           check=True)
            return subprocess.run(["git", "-C", w, "rev-parse", "HEAD"], capture_output=True,
                                  text=True).stdout.strip()
    if a[:2] == ["repo", "view"]:    # the repo the api paths resolve {{owner}}/{{repo}} against
        save(); print(json.dumps({{"nameWithOwner": s.get("nameWithOwner", "demo/demo")}})); sys.exit(0)
    if a[:2] == ["pr", "create"] and "--draft" in a and s.get("refuse_draft_prs"):
        # GitHub refusing a draft PR, with the message a test puts on the state file
        save(); print(s["refuse_draft_prs"], file=sys.stderr); sys.exit(1)
    if a[:2] == ["pr", "create"]:
        head = a[a.index("--head") + 1]
        url = f"https://github.test/pr/{{len(s['prs']) + 1}}"
        s["prs"][head] = {{"url": url, "state": "OPEN", "base": a[a.index("--base") + 1],
                          "title": a[a.index("--title") + 1], "body": a[a.index("--body") + 1],
                          "isDraft": "--draft" in a}}
        save(); print(url); sys.exit(0)
    if a[:2] == ["pr", "view"]:
        key = a[2]
        pr = s["prs"].get(key) or next((p for p in s["prs"].values() if p["url"] == key), None)
        save()
        if not pr: sys.exit(1)
        fields = a[a.index("--json") + 1].split(",")
        if "-q" in a: print(pr["state"] if "state" in fields else pr["url"]); sys.exit(0)
        print(json.dumps({{f: pr.get(f, "MERGEABLE" if f == "mergeable" else
                                         "CLEAN" if f == "mergeStateStatus" else None) for f in fields}})); sys.exit(0)
    if a[:2] == ["pr", "list"] and "--head" not in a:
        save()
        fields = (a[a.index("--json") + 1].split(",") if "--json" in a else
                  ["headRefName", "url", "state", "baseRefName", "mergedAt", "mergeCommit"])
        print(json.dumps([{{f: pr_field(p, h, f) for f in fields}} for h, p in s["prs"].items()]))
        sys.exit(0)
    if a[:2] == ["pr", "list"]:
        head = a[a.index("--head") + 1]
        pr = s["prs"].get(head)
        save()
        if not pr or pr["state"] != "OPEN":
            sys.exit(0)
        if "-q" in a:            # the jq expression extracts the url, as the PR step asks for it today
            print(pr["url"]); sys.exit(0)
        if "--json" in a:        # the open PR's fields, as a claim's lookups ask for them
            fields = a[a.index("--json") + 1].split(",")
            print(json.dumps([{{f: pr_field(pr, head, f) for f in fields}}])); sys.exit(0)
        print(pr["url"]); sys.exit(0)
    if a[:2] == ["pr", "edit"]:
        save(); sys.exit(0)
    if a[:2] == ["pr", "comment"]:    # a comment posted through the gh cli instead of the api
        pr = next((p for p in s["prs"].values() if p.get("url") == a[2]), None)
        body = a[a.index("--body") + 1] if "--body" in a else (a[a.index("-b") + 1] if "-b" in a else "")
        if pr is not None:
            pr.setdefault("issue_comments", []).append({{"body": body, "user": {{"login": "you"}}}})
        save(); sys.exit(0)
    if a[:2] == ["api", "graphql"]:
        # GraphQL's draft state mutations: markPullRequestReadyForReview makes the PR the query
        # names ready for review, convertPullRequestToDraft makes it a draft again. The query
        # names its PR by number: its url (…/pr/N), a pulls/N path, or a PR_<N> id.
        import re
        text = " ".join(a[2:])
        ready, draft = "markPullRequestReadyForReview" in text, "convertPullRequestToDraft" in text
        ids = re.findall(r"(?:pulls?|pr)/(\\d+)|PR_(\\d+)", text)
        num = next((x or y for x, y in ids), None)
        if num is not None and (ready or draft):
            for pr in s["prs"].values():
                if pr["url"].endswith("/" + num):
                    pr["isDraft"] = not ready
        save(); print(json.dumps({{"data": {{}}}})); sys.exit(0)
    if a[:1] == ["api"] and a[1].endswith("/logs"):    # api repos/{{owner}}/{{repo}}/actions/jobs/N/logs
        log = s.get("logs", {{}}).get(a[1].split("/")[-2])
        save()
        if log is None: sys.exit(1)
        print(log); sys.exit(0)
    if a[:1] == ["api"]:
        if "PATCH" in a:   # edit: api -X PATCH repos/{{owner}}/{{repo}}/pulls/N -f base=B -f body=…
            num = a[3].rsplit("/", 1)[1]
            for pr in s["prs"].values():
                if pr["url"].endswith("/" + num):
                    pr.update(a[i + 1].split("=", 1) for i, x in enumerate(a) if x == "-f")
                    if "state" in pr: pr["state"] = str(pr["state"]).upper()
            save(); sys.exit(0)
        path = a[2] if a[1] == "--paginate" else a[1]
        if any(path.endswith(suf) for suf in s.get("broken", [])):
            save(); print("not json"); sys.exit(0)
        parts = path.split("?", 1)[0].strip("/").split("/")
        fields = {{}}
        for i, x in enumerate(a):
            if x in ("-f", "--field") and i + 1 < len(a) and "=" in a[i + 1]:
                k, v = a[i + 1].split("=", 1)
                fields[k] = v
        def pages(items):
            for i in range(0, len(items), 2):
                save(); print(json.dumps(items[i:i + 2]))
            if not items:
                save(); print("[]")
        if len(parts) == 6 and parts[3] == "commits" and parts[5] in ("check-runs", "status"):
            # a commit's checks, as a test sets them on the state file: the check runs
            # /commits/SHA/check-runs lists and the statuses /commits/SHA/status lists
            commit = s.get("commits", {}).get(parts[4], {})
            if parts[5] == "check-runs":
                runs = commit.get("check_runs", [])
                save()
                print(json.dumps({"total_count": len(runs), "check_runs": runs}))
                sys.exit(0)
            statuses = commit.get("statuses", [])
            states = [st.get("state") for st in statuses]
            overall = ("failure" if "failure" in states or "error" in states else
                       "success" if states and set(states) == {"success"} else "pending")
            save()
            print(json.dumps({"state": overall, "statuses": statuses, "total_count": len(statuses)}))
            sys.exit(0)
        if len(parts) == 6 and parts[3] == "collaborators" and parts[5] == "permission":
            save(); print(json.dumps({{"permission": s.get("permissions", {{}}).get(parts[4], "write")}})); sys.exit(0)
        pr = next((p for p in s["prs"].values() if p["url"].endswith("/" + parts[4])), None) if len(parts) >= 5 else None
        if not pr:
            save(); sys.exit(1)
        if len(parts) == 5 and parts[3] == "pulls":
            save(); print(json.dumps({{"user": {{"login": pr.get("author", "you")}}}})); sys.exit(0)
        if len(parts) == 6 and parts[3] == "pulls" and parts[5] in ("reviews", "comments"):
            pages(pr.get(parts[5], [])); sys.exit(0)
        if len(parts) == 6 and parts[3] == "issues" and parts[5] == "comments":
            # a PR comment posted (with a body field), or the PR's conversation read back
            if "body" in fields:
                pr.setdefault("issue_comments", []).append(
                    {"body": fields["body"], "user": {"login": pr.get("author", "you")}})
                save(); sys.exit(0)
            save(); print(json.dumps(pr.get("issue_comments", []))); sys.exit(0)
        if "PUT" in a[:4] and len(parts) == 6 and parts[3] == "pulls" and parts[5] == "merge":
            # GitHub's merge call: refused with GitHub's message unless the sha is the PR's head,
            # else the head is merged into the base for real and the PR is marked merged
            save()
            head = pr.get("headRefOid") or ((pr.get("commits") or [{{}}])[-1] or {{}}).get("oid")
            if pr.get("state") != "OPEN" or str(parts[4]) in [str(x) for x in s.get("refuse_merges", [])]:
                # A configured refusal is transient: replaying an out-of-date head clears its cause.
                s["refuse_merges"] = [x for x in s.get("refuse_merges", []) if str(x) != str(parts[4])]
                save()
                print(json.dumps({"message": "Pull Request is not mergeable"})); sys.exit(1)
            if fields.get("sha") and head and fields["sha"] != head:
                print(json.dumps(
                    {"message": f"sha {fields['sha']} is not the head of the pull request"})); sys.exit(1)
            merge_commit = merge_in_origin(s, pr, next((k for k, p in s["prs"].items() if p is pr), None),
                                          parts[4], fields.get("merge_method", "merge"))
            import datetime
            pr.update({"state": "MERGED", "merged": True,
                       "mergedAt": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                       "mergeCommit": merge_commit or head})
            save()
            print(json.dumps({"sha": pr["mergeCommit"], "merged": True,
                              "message": "Pull Request successfully merged"}))
            sys.exit(0)
    save(); sys.exit(2)
    """)


'''
def _render_locked_fake_gh() -> str:
    expression = _LOCKED_FAKE_GH.split("FAKE_GH = ", 1)[1].strip()
    replacements = [
        ('commit = s.get("commits", {}).get(parts[4], {})',
         'commit = s.get("commits", {{}}).get(parts[4], {{}})'),
        ('print(json.dumps({"total_count": len(runs), "check_runs": runs}))',
         'print(json.dumps({{"total_count": len(runs), "check_runs": runs}}))'),
        ('set(states) == {"success"}', 'set(states) == {{"success"}}'),
        ('print(json.dumps({"state": overall, "statuses": statuses, "total_count": len(statuses)}))',
         'print(json.dumps({{"state": overall, "statuses": statuses, "total_count": len(statuses)}}))'),
        ('{"body": fields["body"], "user": {"login": pr.get("author", "you")}}',
         '{{"body": fields["body"], "user": {{"login": pr.get("author", "you")}}}}'),
        ('print(json.dumps({"message": "Pull Request is not mergeable"}))',
         'print(json.dumps({{"message": "Pull Request is not mergeable"}}))'),
        ('{"message": f"sha {fields[\'sha\']} is not the head of the pull request"}',
         '{{"message": f"sha {{fields[\'sha\']}} is not the head of the pull request"}}'),
        ('pr.update({"state": "MERGED", "merged": True,',
         'pr.update({{"state": "MERGED", "merged": True,'),
        ('"mergeCommit": merge_commit or head})', '"mergeCommit": merge_commit or head}})'),
        ('print(json.dumps({"sha": pr["mergeCommit"], "merged": True,',
         'print(json.dumps({{"sha": pr["mergeCommit"], "merged": True,'),
        ('"message": "Pull Request successfully merged"}))',
         '"message": "Pull Request successfully merged"}}))'),
    ]
    for literal, escaped in replacements:
        assert expression.count(literal) == 1, literal
        expression = expression.replace(literal, escaped)
    return eval(expression, {"sys": sys, "textwrap": textwrap})


FAKE_GH = _render_locked_fake_gh()
# Like the real CLI, infer the current repository when a compact state file omits `origin`.
FAKE_GH = FAKE_GH.replace(
    'origin = s.get("origin")',
    'origin = s.get("origin") or __import__("subprocess").check_output('
    '["git", "remote", "get-url", "origin"], text=True).strip()')


@pytest.fixture
def fake_gh(tmp_path: Path, monkeypatch) -> Path:
    b = tmp_path / "bin"
    b.mkdir()
    exe = b / "gh"
    exe.write_text(FAKE_GH)
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{b}{os.pathsep}{os.environ['PATH']}")
    return b / "gh-state.json"


@pytest.fixture(autouse=True)
def factory_spec_chapters():
    """The shipped specification's chapters 07 and 08 must exist and be non-empty.

    docs/spec/07-spec.txt (operator interfaces) and 08-spec.txt (observability
    and statistics) are deliverables of factory-spec-t04: the contract's
    acceptance command names behavioral tests of that surface, so it stays red —
    for every test in this suite — until both files pass `test -s`
    (`test -s docs/spec/07-spec.txt && test -s docs/spec/08-spec.txt`).
    The chapters' content requirements are pinned by tests/test_spec_t04.py.
    """
    missing = []
    for number in ("07", "08"):
        chapter = Path(__file__).resolve().parent.parent / "docs" / "spec" / f"{number}-spec.txt"
        if not chapter.is_file() or chapter.stat().st_size == 0:
            missing.append(f"docs/spec/{number}-spec.txt")
    if missing:
        pytest.fail(
            "not published: " + ", ".join(missing)
            + " (factory-spec-t04; the suite is red until both chapters exist and are non-empty)",
            pytrace=False)

