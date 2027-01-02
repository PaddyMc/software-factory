import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from fake_docker import fake_docker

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
# test are the full set. Tests that need a different project write their own config. Its config
# defines the `default` and `strict` flows — the ones the code used to build in — and runs
# `default`, so the CLI tests that run the demo repository, with or without --flow default or
# --flow strict, keep their flows.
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
flow: default
flows:
  default: [plan, build, review, gates, verify]
  strict:
    - {kind: test, loop: [map, trim, nudge]}
    - {kind: build, loop: [map, trim, nudge, resume]}
    - gates
    - {kind: review, prove: true, loop: [trim]}
    - verify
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
# Two racing runs each invoke gh as a separate process. Lock before reading so one request cannot
# truncate the state file under another, or overwrite its update with a stale copy; the lock is
# released when this request's process exits. The git claim push still decides which run wins.
FAKE_GH = FAKE_GH.replace(
    'import json, os, sys\nstate = os.path.join(os.path.dirname(__file__), "gh-state.json")\ns = ',
    'import fcntl, json, os, sys\nstate = os.path.join(os.path.dirname(__file__), "gh-state.json")\n'
    'lock = open(state + ".lock", "w")\nfcntl.flock(lock, fcntl.LOCK_EX)\ns = ')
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


# land-handoffs-t02: the fake gh also answers the land-handoff calls. GitHub numbers every issue
# comment, so its listing carries each comment's id and one comment is edited in place by that
# id (the `gh api -X PATCH repos/{owner}/{repo}/issues/comments/ID` the land sync makes); labels
# are a PR's to read, add to and take off, and a label is created in the repository, with
# GitHub's already_exists answer for a name it already has. gh's own label commands are refused, as
# the gh 2.4 of Ubuntu 22.04 refuses them. Each handler below matches only the
# calls named here and falls through to the older answers for everything else, and every answer
# keeps its state in the same state file. The chunks are plain strings spliced in front of two
# existing handlers (themselves never edited), so no brace of the locked fixture is re-escaped.

_FAKE_GH_LAND_HELPERS = '''\
def _api_path(args):
    # the endpoint of an api call, wherever gh puts it (api PATH, api --paginate PATH, api -X VERB PATH)
    return next((x for x in args[1:] if x.startswith("repos/")), "")

def _api_fields(args):
    # the -f/--field pairs the call carries, as the api handler below reads them, or the JSON
    # object `--input -` sends
    out = {}
    for i, x in enumerate(args):
        if x in ("-f", "--field", "-F", "--raw-field") and i + 1 < len(args) and "=" in args[i + 1]:
            key, value = args[i + 1].split("=", 1)
            out[key] = value
    if "--input" in args and args[args.index("--input") + 1] == "-":
        out.update(json.loads(sys.stdin.read()))
    return out

def _api_verb(args, fields):
    # gh posts when it carries fields and gets otherwise, unless -X says otherwise
    verb = next((args[i + 1].upper() for i, x in enumerate(args)
                 if x in ("-X", "--method") and i + 1 < len(args)), None)
    return verb or ("POST" if fields else "GET")

def _comment_id(state):
    number = state.get("next_comment_id", 1)
    state["next_comment_id"] = number + 1
    return number

def _pr_by_number(state, num):
    return next((p for p in state["prs"].values() if p["url"].endswith("/" + num)), None)

def _label_objects(state, names):
    # labels as GitHub answers them: one object per label, its color and description included
    known = {l["name"]: l for l in state.get("labels", [])}
    return [{"name": n, "color": known.get(n, {}).get("color"),
             "description": known.get(n, {}).get("description")} for n in names]

if a[:2] == ["pr", "edit"] and ("--add-label" in a or "--remove-label" in a):
    # what gh 2.4 (Ubuntu 22.04's) answers since GitHub retired classic projects: nothing is edited
    save()
    print("GraphQL: Projects (classic) is being deprecated (repository.pullRequest.projectCards)",
          file=sys.stderr)
    sys.exit(1)
'''

_FAKE_GH_LAND_ANSWERS = '''\
if a[:1] == ["label"]:
    # gh got its label command in 2.7; Ubuntu 22.04 ships 2.4
    save(); print('unknown command "label" for "gh"', file=sys.stderr); sys.exit(1)
if a[:1] == ["api"]:
    path = _api_path(a)
    parts = path.split("?", 1)[0].strip("/").split("/")
    fields = _api_fields(a)
    verb = _api_verb(a, fields)
    if "labels" in parts and s.get("refuse_labels"):
        save(); print("gh: Server Error (HTTP 502)", file=sys.stderr); sys.exit(1)
    if (len(parts) == 6 and parts[3] == "issues" and parts[5] == "comments"
            and "body" not in fields and verb == "GET"):
        # a PR's conversation, each comment with its id: land finds its own land comment by that
        # id to edit it in place. A comment from a state file written before ids existed (or by
        # hand) is numbered here, once, so every comment read back carries an id.
        pr = _pr_by_number(s, parts[4])
        if pr is None:
            save(); sys.exit(1)
        for c in pr.get("issue_comments", []):
            if "id" not in c:
                c["id"] = _comment_id(s)
        save(); print(json.dumps(pr.get("issue_comments", []))); sys.exit(0)
    if len(parts) == 6 and parts[3] == "issues" and parts[4] == "comments" and parts[5].isdigit():
        # GitHub's comment edit: the one comment with that id, on whichever PR holds it
        found = next(((p, c) for p in s["prs"].values() for c in p.get("issue_comments", [])
                      if str(c.get("id")) == parts[5]), None)
        if found is None:
            save(); print(json.dumps({"message": "Not Found"})); sys.exit(1)
        pr, comment = found
        comment.update(fields)
        save(); print(json.dumps(comment)); sys.exit(0)
    if len(parts) == 6 and parts[3] == "issues" and parts[5] == "labels" and parts[4].isdigit():
        # the labels on one PR: read back, added (a name the repository does not have is refused,
        # as GitHub refuses it) or cleared
        pr = _pr_by_number(s, parts[4])
        if pr is None:
            save(); sys.exit(1)
        names = [l["name"] for l in pr.get("labels", [])]
        if verb == "DELETE":
            named = [v for k, v in fields.items() if k in ("labels[]", "labels", "label", "name")]
            names = [n for n in names if n not in named] if named else []
            pr["labels"] = _label_objects(s, names)
            save(); print(json.dumps(pr["labels"])); sys.exit(0)
        if verb == "GET":
            save(); print(json.dumps(_label_objects(s, names))); sys.exit(0)
        # only GitHub's own field: gh 2.4 sends `-f labels[]=NAME` as a field called "labels[]"
        wanted = fields.get("labels")
        if not isinstance(wanted, list):
            save(); print(json.dumps({"message": "Invalid request."})); sys.exit(1)
        if any(n not in [l["name"] for l in s.get("labels", [])] for n in wanted):
            save()
            print(json.dumps({"message": "Validation Failed",
                              "errors": [{"resource": "Label", "code": "invalid", "field": "name"}]}))
            sys.exit(1)
        for n in wanted:
            if n not in names:
                names.append(n)
        pr["labels"] = _label_objects(s, names)
        save(); print(json.dumps(pr["labels"])); sys.exit(0)
    if len(parts) == 7 and parts[3] == "issues" and parts[5] == "labels" and parts[4].isdigit():
        # one label taken off a PR, by its name in the path (gh percent-encodes the space in it)
        pr = _pr_by_number(s, parts[4])
        if pr is None:
            save(); sys.exit(1)
        import urllib.parse
        gone = urllib.parse.unquote(parts[6])
        if gone not in [l["name"] for l in pr.get("labels", [])]:
            save(); print(json.dumps({"message": "Label does not exist"}))
            print("gh: Label does not exist (HTTP 404)", file=sys.stderr); sys.exit(1)
        pr["labels"] = _label_objects(s, [n for n in (l["name"] for l in pr.get("labels", []))
                                          if n != gone])
        save(); print(json.dumps(pr["labels"])); sys.exit(0)
    if len(parts) == 5 and parts[3] == "labels" and verb == "PATCH":
        # a label renamed: it keeps its color, and every PR that carries it shows the new name
        import urllib.parse
        old, new = urllib.parse.unquote(parts[4]), fields.get("new_name") or ""
        have = [l["name"] for l in s.get("labels", [])]
        if old not in have or not new or new in have:
            save()
            print("gh: Not Found (HTTP 404)" if old not in have else "gh: Validation Failed (HTTP 422)",
                  file=sys.stderr)
            sys.exit(1)
        for label in [*s["labels"], *(l for pr in s["prs"].values() for l in pr.get("labels", []))]:
            if label["name"] == old:
                label["name"] = new
        save(); print(json.dumps({"name": new})); sys.exit(0)
    if len(parts) == 4 and parts[3] == "labels":
        # the repository's labels: listed, or created, with GitHub's already_exists answer for a
        # name the repository already has
        if verb == "GET":
            save(); print(json.dumps(s.get("labels", []))); sys.exit(0)
        name = fields.get("name") or ""
        if not name:
            save(); sys.exit(1)
        if any(l["name"] == name for l in s.get("labels", [])):
            save()
            print(json.dumps({"message": "Validation Failed",
                              "errors": [{"resource": "Label", "code": "already_exists",
                                           "field": "name"}]}), file=sys.stderr)
            sys.exit(1)
        s.setdefault("labels", []).append({"name": name, "color": fields.get("color") or "ededed",
                                           "description": fields.get("description") or ""})
        save(); print(json.dumps(s["labels"][-1])); sys.exit(0)
'''

# release-review-t04: the fake gh also answers the commit status POST the release review check makes:
# `gh api -X POST repos/{owner}/{repo}/statuses/SHA`, with the state, context, description and
# target_url fields the check sends. GitHub lists a commit's statuses newest first, so the posted
# status goes in first among the commit's statuses, which makes /commits/SHA/status return it — the
# newest run of a context is what a trunk read counts. A test can set `refuse_status_posts` on the
# state file to make the POST fail with GitHub's message for a token that may not set statuses, to
# see what the caller does when the status cannot be posted. As the land answers, the chunk matches
# only the calls named here and falls through to the older answers for everything else.

_FAKE_GH_STATUS_ANSWERS = '''\
if a[:1] == ["api"]:
    # a commit status posted (gh api -X POST repos/{owner}/{repo}/statuses/SHA): first among the
    # commit's statuses, as GitHub lists the newest first, so /commits/SHA/status returns it
    parts = _api_path(a).split("?", 1)[0].strip("/").split("/")
    if len(parts) == 5 and parts[3] == "statuses" and _api_verb(a, _api_fields(a)) == "POST":
        fields = _api_fields(a)
        if s.get("refuse_status_posts"):
            save(); print("Resource not accessible by integration", file=sys.stderr); sys.exit(1)
        entry = {"state": fields.get("state"), "context": fields.get("context"),
                 "description": fields.get("description"), "target_url": fields.get("target_url")}
        s.setdefault("commits", {}).setdefault(parts[4], {}).setdefault("statuses", []).insert(0, entry)
        save(); print(json.dumps(entry)); sys.exit(0)
'''

assert FAKE_GH.count('if a[:2] == ["pr", "edit"]:') == 1     # the two older handlers the new
assert FAKE_GH.count('if a[:1] == ["api"]:') == 1            # answers are spliced in front of
FAKE_GH = FAKE_GH.replace('if a[:2] == ["pr", "edit"]:',
                          _FAKE_GH_LAND_HELPERS + 'if a[:2] == ["pr", "edit"]:', 1)
FAKE_GH = FAKE_GH.replace('if a[:1] == ["api"]:',
                          _FAKE_GH_LAND_ANSWERS + 'if a[:1] == ["api"]:', 1)
# GitHub numbers a comment as it is posted, so reading it back changes nothing
_POSTED = '{"body": fields["body"], "user": {"login": pr.get("author", "you")}}'
assert FAKE_GH.count(_POSTED) == 1
FAKE_GH = FAKE_GH.replace(_POSTED, _POSTED[:-1] + ', "id": _comment_id(s)}')
assert FAKE_GH.count('if a[:1] == ["label"]:') == 1  # the land answers the status answers precede
FAKE_GH = FAKE_GH.replace('if a[:1] == ["label"]:',
                          _FAKE_GH_STATUS_ANSWERS + 'if a[:1] == ["label"]:', 1)

