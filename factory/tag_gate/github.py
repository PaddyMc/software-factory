"""A local, stateful stand-in for the GitHub CLI used by tag-gate fixtures."""

from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import urllib.parse
from dataclasses import asdict, is_dataclass
from typing import Any

from factory import sandbox as S
from factory.config import SandboxConfig

REPOSITORY = "local/notes"
DEFAULT_BRANCH = "main"
USER = "you"
PAGE_SIZE = 2


def install(bin_dir: Path, state: Path, origin: Path, ci_commands: list[str],
            sandbox_config: SandboxConfig, sandboxed: bool) -> None:
    """Install a ``gh`` launcher and initialize its persistent repository state."""
    bin_dir, state, origin = Path(bin_dir), Path(state), Path(origin)
    bin_dir.mkdir(parents=True, exist_ok=True)
    state.parent.mkdir(parents=True, exist_ok=True)
    config = {
        "origin": str(origin.resolve()),
        "state": str(state.resolve()),
        "ci_commands": list(ci_commands),
        "sandbox_config": asdict(sandbox_config) if is_dataclass(sandbox_config) else dict(sandbox_config),
        "sandboxed": bool(sandboxed),
    }
    launcher = bin_dir / "gh"
    launcher.write_text(
        f"#!{sys.executable}\n"
        "from factory.tag_gate.github import _installed\n"
        f"raise SystemExit(_installed({json.dumps(config)!r}))\n",
        encoding="utf-8")
    launcher.chmod(0o755)
    state.write_text(json.dumps(_initial_state(), indent=2) + "\n", encoding="utf-8")


def _initial_state() -> dict[str, Any]:
    return {
        "repository": REPOSITORY,
        "default_branch": DEFAULT_BRANCH,
        "user": USER,
        "permissions": {USER: "admin"},
        "prs": {},
        "labels": {},
        "comments": {},
        "reviews": {},
        "review_comments": {},
        "next_comment_id": 1,
        "checks": {},
        "logs": {},
        "next_check_id": 1,
        "statuses": {},
        "calls": [],
        "unsupported": [],
    }


class UnsupportedCall(Exception):
    pass


class ReplyError(Exception):
    def __init__(self, message: str = "", *, stdout: bool = False):
        self.message = message
        self.stdout = stdout


class StandIn:
    def __init__(self, config: dict[str, Any], state: dict[str, Any], args: list[str]):
        self.config = config
        self.state = state
        self.args = args
        self.origin = Path(config["origin"])
        for key, value in _initial_state().items():
            self.state.setdefault(key, value.copy() if isinstance(value, (dict, list)) else value)

    def dispatch(self) -> tuple[int, str, str]:
        if not self.args:
            raise UnsupportedCall()
        if self.args[0] == "api":
            return self._api(self.args[1:])
        if self.args[0] == "repo" and self.args[1:2] == ["view"]:
            return self._reply({"nameWithOwner": REPOSITORY})
        if self.args[0] == "pr":
            return self._pr(self.args[1:])
        if self.args[0] == "label":
            return self._label(self.args[1:])
        if self.args[0] == "issue" and self.args[1:2] == ["edit"]:
            number = self._issue_number(self.args[2:])
            self._edit_labels(str(number), self.args[2:])
            return 0, "", ""
        raise UnsupportedCall()

    def _pr(self, args: list[str]) -> tuple[int, str, str]:
        command = args[0] if args else ""
        rest = args[1:]
        if command == "create":
            return self._pr_create(rest)
        if command == "view":
            positional = self._positional(rest, {"--json", "-q", "--jq"})
            ref = positional[0] if positional else None
            pr = self._find_pr(ref)
            if pr is None:
                raise ReplyError(f"no pull request found for {ref or 'the current branch'}")
            fields = self._fields(rest)
            if not fields:
                return 0, pr["url"] + "\n", ""
            selected = self._view(pr, fields)
            query = self._option(rest, "-q") or self._option(rest, "--jq")
            if query:
                return self._query(selected, query)
            return self._reply(selected)
        if command == "list":
            return self._pr_list(rest)
        if command == "edit":
            positional = self._positional(rest, {
                "--add-label", "--remove-label", "--title", "--body", "--base",
            })
            pr = self._find_pr(positional[0] if positional else None)
            if pr is None:
                raise ReplyError("pull request not found")
            for name in self._options(rest, "--add-label"):
                self._add_label(pr, name)
            for name in self._options(rest, "--remove-label"):
                pr["labels"] = [label for label in pr["labels"] if label["name"] != name]
            for option, key in (("--title", "title"), ("--body", "body"), ("--base", "base")):
                value = self._option(rest, option)
                if value is not None:
                    pr[key] = value
            return 0, "", ""
        if command == "comment":
            positional = self._positional(rest, {"--body", "-b", "--body-file", "-F"})
            pr = self._find_pr(positional[0] if positional else None)
            if pr is None:
                raise ReplyError("pull request not found")
            body = self._option(rest, "--body") or self._option(rest, "-b") or ""
            self._new_comment(pr["number"], body)
            return 0, "", ""
        raise UnsupportedCall()

    def _pr_create(self, args: list[str]) -> tuple[int, str, str]:
        head = self._option(args, "--head") or DEFAULT_BRANCH
        base = self._option(args, "--base") or DEFAULT_BRANCH
        for pr in self._prs():
            if pr["state"] == "OPEN" and pr["head"] == head and pr["base"] == base:
                raise ReplyError(f"a pull request for {head!r} already exists: {pr['url']}")
        number = max((int(key) for key in self.state["prs"]), default=0) + 1
        url = f"https://github.test/{REPOSITORY}/pull/{number}"
        pr = {
            "number": number,
            "id": f"PR_{number}",
            "url": url,
            "head": head,
            "base": base,
            "title": self._option(args, "--title") or "",
            "body": self._option(args, "--body") or "",
            "state": "OPEN",
            "draft": "--draft" in args,
            "labels": [],
            "reviews": [],
            "mergeCommit": None,
            "mergedAt": None,
            "createdAt": _now(),
            "lastHeadRefOid": self._head_oid(head),
        }
        if pr["lastHeadRefOid"] is None:
            raise ReplyError(f"head ref not found: {head}")
        self.state["prs"][str(number)] = pr
        return 0, url + "\n", ""

    def _pr_list(self, args: list[str]) -> tuple[int, str, str]:
        head, base = self._option(args, "--head"), self._option(args, "--base")
        wanted_state = (self._option(args, "--state") or "open").upper()
        prs = [pr for pr in self._prs()
               if (head is None or pr["head"] == head)
               and (base is None or pr["base"] == base)
               and (wanted_state == "ALL" or pr["state"] == wanted_state)]
        prs.sort(key=lambda pr: pr["number"])
        limit = self._option(args, "--limit")
        if limit is not None:
            prs = prs[:int(limit)]
        fields = self._fields(args)
        selected = [self._view(pr, fields) for pr in prs]
        query = self._option(args, "-q") or self._option(args, "--jq")
        if query:
            return self._query(selected, query)
        return self._reply(selected)

    def _view(self, pr: dict[str, Any], fields: list[str]) -> dict[str, Any]:
        head = self._head_oid(pr["head"]) or pr.get("lastHeadRefOid")
        if head:
            pr["lastHeadRefOid"] = head
        mergeable = None
        if "mergeable" in fields or "mergeStateStatus" in fields:
            mergeable = self._mergeability(pr["base"], pr["head"])
        values = {
            "number": pr["number"],
            "id": pr["id"],
            "url": pr["url"],
            "title": pr["title"],
            "body": pr["body"],
            "state": pr["state"],
            "isDraft": pr["draft"],
            "headRefName": pr["head"],
            "headRefOid": head,
            "baseRefName": pr["base"],
            "mergedAt": pr.get("mergedAt"),
            "mergeCommit": pr.get("mergeCommit"),
            "labels": pr["labels"],
            "reviews": self.state["reviews"].get(str(pr["number"]), pr.get("reviews", [])),
            "createdAt": pr.get("createdAt"),
            "author": {"login": USER},
            "mergeable": mergeable[0] if mergeable else None,
            "mergeStateStatus": mergeable[1] if mergeable else None,
        }
        if "commits" in fields:
            values["commits"] = self._commits(pr["base"], pr["head"])
        if "files" in fields:
            values["files"] = self._files(pr["base"], pr["head"])
        if "statusCheckRollup" in fields:
            values["statusCheckRollup"] = [self._check_for(head)] if head else []
        return {field: values.get(field) for field in fields}

    def _label(self, args: list[str]) -> tuple[int, str, str]:
        command = args[0] if args else ""
        if command == "list":
            labels = sorted(self.state["labels"].values(), key=lambda label: label["name"])
            fields = self._fields(args[1:])
            selected = [{field: label.get(field) for field in fields} for label in labels]
            return self._reply(selected)
        if command == "create":
            positional = self._positional(args[1:], {"--color", "--description"})
            if not positional:
                raise ReplyError("label name is required")
            name = positional[0]
            if name in self.state["labels"]:
                return 1, "", f"label {name} already_exists\n"
            self._ensure_label(name, self._option(args[1:], "--color") or "ededed",
                               self._option(args[1:], "--description") or "")
            return 0, "", ""
        raise UnsupportedCall()

    def _api(self, args: list[str]) -> tuple[int, str, str]:
        fields = self._api_fields(args)
        if "-f" in args or "--raw-field" in args or "-F" in args or "--field" in args:
            query = fields.get("query", "")
            if "mutation" in query and ("convertPullRequestToDraft" in query
                                       or "markPullRequestReadyForReview" in query):
                return self._graphql(fields, query)
        path = self._api_path(args)
        verb = (self._option(args, "-X") or self._option(args, "--method")
                or ("POST" if fields else "GET")).upper()
        parts = [urllib.parse.unquote(part) for part in path.split("?")[0].strip("/").split("/")]
        if path.startswith("graphql"):
            raise UnsupportedCall()
        if len(parts) >= 4 and parts[0] == "repos":
            tail = parts[3:]
            if tail and tail[0] == "issues":
                return self._api_issues(tail[1:], verb, fields, "--paginate" in args)
            if tail and tail[0] == "pulls":
                return self._api_pulls(tail[1:], verb, fields, args, "--paginate" in args)
            if tail and tail[0] == "commits":
                return self._api_commit(tail[1:], verb, "--paginate" in args)
            if tail and tail[0] == "statuses":
                return self._api_statuses(tail[1:], verb, fields)
            if tail and tail[0] == "collaborators" and len(tail) == 3 and tail[2] == "permission":
                permission = self.state["permissions"].get(tail[1], "write")
                return self._reply({"permission": permission})
            if tail and tail[0] == "labels":
                return self._api_labels(tail[1:], verb, fields)
            if tail and tail[0] == "actions" and len(tail) == 4 \
                    and tail[1:2] == ["jobs"] and tail[3] == "logs":
                log = self.state["logs"].get(tail[2])
                if log is None:
                    return 1, "", ""
                return 0, log + ("" if log.endswith("\n") else "\n"), ""
        raise UnsupportedCall()

    def _api_issues(self, parts: list[str], verb: str, fields: dict[str, Any],
                    paginate: bool) -> tuple[int, str, str]:
        if len(parts) == 2 and parts[0] == "comments" and parts[1].isdigit() and verb == "PATCH":
            for comments in self.state["comments"].values():
                for comment in comments:
                    if comment["id"] == int(parts[1]):
                        comment.update({key: value for key, value in fields.items() if key in ("body",)})
                        return self._reply(comment)
            raise ReplyError("comment not found")
        if not parts or not parts[0].isdigit():
            raise UnsupportedCall()
        number = parts[0]
        if len(parts) == 2 and parts[1] == "comments":
            comments = self.state["comments"].setdefault(number, [])
            if verb == "GET":
                return self._listing(comments, paginate)
            if verb == "POST":
                self._new_comment(number, str(fields.get("body", "")))
                return 0, "", ""
        if len(parts) == 2 and parts[1] == "labels":
            pr = self._find_pr(number)
            if pr is None:
                raise ReplyError("issue not found")
            if verb == "GET":
                return self._reply(pr["labels"])
            if verb in ("POST", "PUT"):
                for name in fields.get("labels", []):
                    self._add_label(pr, str(name))
                return self._reply(pr["labels"])
            if verb == "DELETE":
                for name in fields.get("labels", []):
                    pr["labels"] = [label for label in pr["labels"] if label["name"] != name]
                return self._reply(pr["labels"])
        if len(parts) == 3 and parts[1] == "labels" and verb == "DELETE":
            pr = self._find_pr(number)
            if pr is None:
                raise ReplyError("issue not found")
            pr["labels"] = [label for label in pr["labels"] if label["name"] != parts[2]]
            return self._reply(pr["labels"])
        raise UnsupportedCall()

    def _api_pulls(self, parts: list[str], verb: str, fields: dict[str, Any], args: list[str],
                   paginate: bool) -> tuple[int, str, str]:
        if not parts or not parts[0].isdigit():
            raise UnsupportedCall()
        number = parts[0]
        pr = self._find_pr(number)
        if pr is None:
            raise ReplyError("pull request not found")
        if len(parts) == 1:
            if verb == "GET":
                return self._reply({"user": {"login": USER}})
            if verb == "PATCH":
                for source, target in (("base", "base"), ("title", "title"), ("body", "body")):
                    if source in fields:
                        pr[target] = fields[source]
                if "state" in fields:
                    pr["state"] = str(fields["state"]).upper()
                return 0, "", ""
        if len(parts) == 2 and parts[1] in ("reviews", "comments") and verb == "GET":
            key = "reviews" if parts[1] == "reviews" else "review_comments"
            return self._listing(self.state[key].setdefault(number, []), paginate)
        if len(parts) == 2 and parts[1] == "merge" and verb == "PUT":
            return self._merge(pr, fields)
        raise UnsupportedCall()

    def _api_commit(self, parts: list[str], verb: str, paginate: bool) -> tuple[int, str, str]:
        if len(parts) != 2 or verb != "GET":
            raise UnsupportedCall()
        sha, endpoint = parts
        if endpoint == "check-runs":
            run = self._check_for(sha)
            result = {"total_count": 1, "check_runs": [run]}
            # gh's object endpoint remains one JSON document even with --paginate.
            return self._reply(result)
        if endpoint == "status":
            statuses = self.state["statuses"].get(sha, [])
            combined = "pending"
            if statuses and all(status.get("state") == "success" for status in statuses):
                combined = "success"
            return self._reply({"state": combined, "statuses": statuses,
                                "total_count": len(statuses), "sha": sha})
        raise UnsupportedCall()

    def _api_statuses(self, parts: list[str], verb: str, fields: dict[str, Any]) -> tuple[int, str, str]:
        if len(parts) != 1 or verb != "POST":
            raise UnsupportedCall()
        sha = parts[0]
        status = {"id": len(self.state["statuses"].get(sha, [])) + 1, **fields}
        self.state["statuses"].setdefault(sha, []).append(status)
        return self._reply(status)

    def _api_labels(self, parts: list[str], verb: str, fields: dict[str, Any]) -> tuple[int, str, str]:
        if len(parts) == 1 and verb == "PATCH" and fields.get("new_name"):
            old, new = parts[0], str(fields["new_name"])
            if old not in self.state["labels"]:
                raise ReplyError("gh: Not Found (HTTP 404)")
            if new in self.state["labels"]:
                raise ReplyError("gh: Validation Failed (HTTP 422)")
            label = self.state["labels"].pop(old)
            label["name"] = new
            self.state["labels"][new] = label
            for pr in self.state["prs"].values():
                for carried in pr["labels"]:
                    if carried["name"] == old:
                        carried["name"] = new
            return self._reply(label)
        if parts:
            raise UnsupportedCall()
        if verb == "GET":
            return self._reply(sorted(self.state["labels"].values(), key=lambda label: label["name"]))
        if verb == "POST" and fields.get("name"):
            name = str(fields["name"])
            label = self._ensure_label(name, str(fields.get("color", "ededed")))
            return self._reply(label)
        raise UnsupportedCall()

    def _graphql(self, fields: dict[str, Any], query: str) -> tuple[int, str, str]:
        number = _graphql_number(fields, query)
        pr = self._find_pr(number) if number else None
        if "convertPullRequestToDraft" in query:
            if pr is not None:
                pr["draft"] = True
        elif "markPullRequestReadyForReview" in query:
            if pr is not None:
                pr["draft"] = False
        else:
            raise UnsupportedCall()
        return self._reply({"data": {}})

    def _merge(self, pr: dict[str, Any], fields: dict[str, Any]) -> tuple[int, str, str]:
        if pr["state"] != "OPEN":
            raise ReplyError(json.dumps({"message": "Pull Request is not mergeable"}), stdout=True)
        expected = fields.get("sha")
        head = self._head_oid(pr["head"])
        if expected is not None and expected != head:
            raise ReplyError(json.dumps({"message": "Head branch was modified. Review and try the merge again."}),
                             stdout=True)
        if head is None:
            raise ReplyError(json.dumps({"message": "Head branch not found"}), stdout=True)
        method = str(fields.get("merge_method", "merge")).lower()
        if method not in ("merge", "squash", "rebase"):
            raise ReplyError(json.dumps({"message": "Invalid merge method"}), stdout=True)
        try:
            sha = self._merge_in_origin(pr, method)
        except subprocess.CalledProcessError:
            raise ReplyError(json.dumps({"message": "Pull Request is not mergeable"}), stdout=True) from None
        pr["state"] = "MERGED"
        pr["mergedAt"] = _now()
        pr["mergeCommit"] = {"oid": sha}
        pr["lastHeadRefOid"] = head
        return self._reply({"merged": True, "sha": sha, "message": "Pull Request successfully merged"})

    def _merge_in_origin(self, pr: dict[str, Any], method: str) -> str:
        base, head, number = pr["base"], pr["head"], pr["number"]
        with tempfile.TemporaryDirectory(prefix="gh-merge-") as tmp:
            work = Path(tmp) / "work"
            self._git("clone", "-q", "--no-tags", str(self.origin), str(work))
            self._git("checkout", "-q", "-B", base, f"origin/{base}", cwd=work)
            if method == "merge":
                self._git("merge", "--no-ff", "-m", f"Merge pull request #{number} from {head}",
                          f"origin/{head}", cwd=work)
            elif method == "squash":
                self._git("merge", "--squash", f"origin/{head}", cwd=work)
                self._git("commit", "-q", "-m", f"{pr['title']} (#{number})", cwd=work)
            else:
                self._git("checkout", "-q", "-B", head, f"origin/{head}", cwd=work)
                self._git("rebase", f"origin/{base}", cwd=work)
            sha = self._git("rev-parse", "HEAD", cwd=work).strip()
            self._git("push", "-q", "origin", f"HEAD:refs/heads/{base}", cwd=work)
            return sha

    def _mergeability(self, base: str, head: str) -> tuple[str, str]:
        with tempfile.TemporaryDirectory(prefix="gh-trial-") as tmp:
            work = Path(tmp) / "work"
            self._git("clone", "-q", "--no-tags", str(self.origin), str(work))
            self._git("checkout", "-q", "-B", base, f"origin/{base}", cwd=work)
            trial = self._git("merge", "--no-commit", "--no-ff", f"origin/{head}", cwd=work, check=False)
            if trial.returncode != 0:
                return "CONFLICTING", "DIRTY"
        ancestor = self._git("merge-base", "--is-ancestor", f"refs/heads/{base}", f"refs/heads/{head}",
                             cwd=self.origin, check=False)
        return ("MERGEABLE", "BEHIND") if ancestor.returncode else ("MERGEABLE", "CLEAN")

    def _check_for(self, sha: str) -> dict[str, Any]:
        full_sha = self._git("rev-parse", f"{sha}^{{commit}}", cwd=self.origin).strip()
        cached = self.state["checks"].get(full_sha)
        if cached is not None:
            return cached
        check_id = int(self.state["next_check_id"])
        self.state["next_check_id"] = check_id + 1
        url = f"https://github.test/{REPOSITORY}/actions/runs/{check_id}/job/{check_id}"
        output, succeeded = self._run_checks(full_sha)
        run = {
            "id": check_id,
            "databaseId": check_id,
            "name": "ci",
            "status": "COMPLETED",
            "conclusion": "SUCCESS" if succeeded else "FAILURE",
            "head_sha": full_sha,
            "detailsUrl": url,
            "url": url,
            "app": {"id": 1},
            "check_suite": {"id": check_id},
            "startedAt": _now(),
            "completedAt": _now(),
        }
        self.state["checks"][full_sha] = run
        self.state["logs"][str(check_id)] = output
        return run

    def _run_checks(self, sha: str) -> tuple[str, bool]:
        with tempfile.TemporaryDirectory(prefix="gh-checks-") as tmp:
            work = Path(tmp) / "work"
            self._git("clone", "-q", "--no-tags", "--no-checkout", str(self.origin), str(work))
            self._git("checkout", "-q", "--detach", sha, cwd=work)
            raw_config = self.config.get("sandbox_config") or {}
            sandbox_config = SandboxConfig(**raw_config)
            cache = Path(self.config["state"]).parent / "cache"
            try:
                box = S.make(work, cache, sandbox=bool(self.config.get("sandboxed")),
                             network=False, cfg=sandbox_config)
                results = [box.run(command, timeout=600) for command in self.config["ci_commands"]]
            except Exception as exc:
                return f"ci setup failed: {exc}\n", False
        chunks = []
        for command, result in zip(self.config["ci_commands"], results):
            chunks.append(f"$ {command}\n{result.output}")
            if result.output and not result.output.endswith("\n"):
                chunks.append("\n")
        return "".join(chunks), all(result.code == 0 for result in results)

    def _commits(self, base: str, head: str) -> list[dict[str, Any]]:
        output = self._git("log", "--reverse", "--format=%H%x00%s%x00%cI",
                           f"refs/heads/{base}..refs/heads/{head}", cwd=self.origin)
        commits = []
        for line in output.splitlines():
            oid, _, remainder = line.partition("\0")
            subject, _, committed = remainder.partition("\0")
            if oid:
                commits.append({"oid": oid, "messageHeadline": subject, "committedDate": committed})
        return commits

    def _files(self, base: str, head: str) -> list[dict[str, Any]]:
        output = self._git("diff", "--name-only", "--find-renames",
                           f"refs/heads/{base}...refs/heads/{head}", cwd=self.origin)
        return [{"path": line} for line in output.splitlines() if line]

    def _head_oid(self, head: str) -> str | None:
        result = self._git("rev-parse", "--verify", f"refs/heads/{head}", cwd=self.origin, check=False)
        return result.stdout.strip() if result.returncode == 0 else None

    def _git(self, *args: str, cwd: Path | None = None,
             check: bool = True) -> str | subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        for key, value in (("GIT_AUTHOR_NAME", "Factory Tag Gate"),
                           ("GIT_AUTHOR_EMAIL", "tag-gate@localhost"),
                           ("GIT_COMMITTER_NAME", "Factory Tag Gate"),
                           ("GIT_COMMITTER_EMAIL", "tag-gate@localhost")):
            env.setdefault(key, value)
        result = subprocess.run(["git", "-c", "commit.gpgsign=false", *args], cwd=cwd, env=env,
                                capture_output=True, text=True)
        if check and result.returncode:
            raise subprocess.CalledProcessError(result.returncode, result.args,
                                                output=result.stdout, stderr=result.stderr)
        return result.stdout if check else result

    def _find_pr(self, ref: Any) -> dict[str, Any] | None:
        if ref is None:
            return None
        text = str(ref)
        number: int | None = None
        match = re.search(r"(?:^PR_|/pull/|^)(\d+)/?$", text)
        if match:
            number = int(match.group(1))
        if number is not None and str(number) in self.state["prs"]:
            return self.state["prs"][str(number)]
        matches = [pr for pr in self._prs() if pr["head"] == text]
        matches.sort(key=lambda pr: (pr["state"] == "OPEN", pr["number"]), reverse=True)
        return matches[0] if matches else None

    def _prs(self) -> list[dict[str, Any]]:
        return list(self.state["prs"].values())

    def _new_comment(self, number: int | str, body: str) -> dict[str, Any]:
        comment_id = int(self.state["next_comment_id"])
        self.state["next_comment_id"] = comment_id + 1
        comment = {"id": comment_id, "body": body, "user": {"login": USER}, "created_at": _now()}
        self.state["comments"].setdefault(str(number), []).append(comment)
        return comment

    def _ensure_label(self, name: str, color: str = "ededed", description: str = "") -> dict[str, Any]:
        label = self.state["labels"].get(name)
        if label is None:
            label = {"name": name, "color": color, "description": description}
            self.state["labels"][name] = label
        return label

    def _add_label(self, pr: dict[str, Any], name: str) -> None:
        self._ensure_label(name)
        if name not in {label["name"] for label in pr["labels"]}:
            pr["labels"].append(dict(self.state["labels"][name]))

    def _edit_labels(self, number: str, args: list[str]) -> None:
        pr = self._find_pr(number)
        if pr is None:
            raise ReplyError("issue not found")
        for name in self._options(args, "--add-label"):
            self._add_label(pr, name)
        for name in self._options(args, "--remove-label"):
            pr["labels"] = [label for label in pr["labels"] if label["name"] != name]

    def _issue_number(self, args: list[str]) -> int:
        positional = self._positional(args, {"--add-label", "--remove-label"})
        if not positional or not positional[0].isdigit():
            raise ReplyError("issue number is required")
        return int(positional[0])

    @staticmethod
    def _api_path(args: list[str]) -> str:
        value_options = {"-X", "--method", "-f", "--raw-field", "-F", "--field", "--hostname", "--input"}
        positional = StandIn._positional(args, value_options)
        if not positional:
            raise UnsupportedCall()
        return positional[0]

    @staticmethod
    def _api_fields(args: list[str]) -> dict[str, Any]:
        fields: dict[str, Any] = {}
        for option in ("-f", "--raw-field", "-F", "--field"):
            for value in StandIn._options(args, option):
                key, separator, field_value = value.partition("=")
                if separator:
                    fields[key] = field_value
        if StandIn._option(args, "--input") == "-":
            fields.update(json.loads(sys.stdin.read()))
        return fields

    @staticmethod
    def _positional(args: list[str], value_options: set[str]) -> list[str]:
        positional, skip = [], False
        for arg in args:
            if skip:
                skip = False
            elif arg in value_options:
                skip = True
            elif arg == "--":
                continue
            elif not arg.startswith("-"):
                positional.append(arg)
        return positional

    @staticmethod
    def _option(args: list[str], option: str) -> str | None:
        for index, arg in enumerate(args):
            if arg == option and index + 1 < len(args):
                return args[index + 1]
            if arg.startswith(option + "="):
                return arg.split("=", 1)[1]
        return None

    @staticmethod
    def _options(args: list[str], option: str) -> list[str]:
        values = []
        for index, arg in enumerate(args):
            if arg == option and index + 1 < len(args):
                values.append(args[index + 1])
            elif arg.startswith(option + "="):
                values.append(arg.split("=", 1)[1])
        return values

    @staticmethod
    def _fields(args: list[str]) -> list[str]:
        value = StandIn._option(args, "--json")
        return value.split(",") if value else []

    @staticmethod
    def _reply(value: Any) -> tuple[int, str, str]:
        return 0, json.dumps(value) + "\n", ""

    @staticmethod
    def _query(value: Any, query: str) -> tuple[int, str, str]:
        query = query.strip()
        list_match = re.fullmatch(r"\.\s*\[\s*0\s*\]\s*\.\s*(\w+)(?:\s*//\s*empty)?", query)
        if list_match:
            if not value:
                return 0, "", ""
            value = value[0].get(list_match.group(1))
        else:
            field_match = re.fullmatch(r"\.(\w+)", query)
            if not field_match:
                raise UnsupportedCall()
            if isinstance(value, list):
                value = [item.get(field_match.group(1)) for item in value]
            else:
                value = value.get(field_match.group(1))
        if isinstance(value, (dict, list)):
            output = json.dumps(value)
        elif value is None:
            output = ""
        else:
            output = str(value)
        return 0, output + ("\n" if output else ""), ""

    @staticmethod
    def _listing(values: list[Any], paginate: bool) -> tuple[int, str, str]:
        if not paginate:
            return StandIn._reply(values)
        pages = [values[index:index + PAGE_SIZE] for index in range(0, len(values), PAGE_SIZE)] or [[]]
        return 0, "".join(json.dumps(page) + "\n" for page in pages), ""


def _graphql_number(fields: dict[str, Any], query: str) -> int | None:
    value = str(fields.get("id", ""))
    match = re.fullmatch(r"PR_(\d+)", value)
    if match:
        return int(match.group(1))
    match = re.search(r"PR_(\d+)", query)
    return int(match.group(1)) if match else None


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def _installed(raw_config: str) -> int:
    """Entry point used by the generated executable; its argv is the gh argv."""
    config = json.loads(raw_config)
    args = sys.argv[1:]
    state_path = Path(config["state"])
    with state_path.open("r+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        state = json.load(handle)
        state.setdefault("calls", []).append(list(args))
        unsupported = False
        try:
            code, stdout, stderr = StandIn(config, state, args).dispatch()
        except UnsupportedCall:
            code, stdout, stderr = 2, "", f"gh stand-in: unsupported call: {shlex.join(args)}\n"
            unsupported = True
        except ReplyError as exc:
            code = 1
            stdout, stderr = (exc.message + "\n", "") if exc.stdout else ("", exc.message + "\n")
        except subprocess.CalledProcessError as exc:
            code = 1
            stdout = exc.stdout or ""
            stderr = exc.stderr or str(exc) + "\n"
        except Exception as exc:
            code, stdout, stderr = 1, "", f"gh stand-in: {exc}\n"
        if unsupported:
            state.setdefault("unsupported", []).append(list(args))
        handle.seek(0)
        handle.truncate()
        json.dump(state, handle, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    sys.stdout.write(stdout)
    sys.stderr.write(stderr)
    return code
