"""`factory` CLI."""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

from . import config as C
from . import flows as F
from . import board, claims, contracts, deploy, factory_home, github, handoff, land, landstate, promote, repo_root
from . import scheduler, terminal, version
from . import gates as G
from . import prbody
from . import sandbox as S
from . import observe
from .bench import export as bench_export
from .db import ACTIVE, ROLES, open_db, pid_alive
from .log import RunLog, clip, log_path
from .verification import PASS, classify, tests_run


def _db():
    return open_db(factory_home())


def cmd_validate_plan(a) -> int:
    root = repo_root()
    try:
        cfg = C.load(root)
    except C.ConfigError as e:
        print(f"FAIL {C.CONFIG_PATH}: {e}")
        return 1
    plans = [root / p for p in a.plans] if a.plans else contracts.discover_plans(root, cfg)
    try:
        known = contracts.load_all(root)
    except contracts.ContractError as e:
        print(f"FAIL {e}")
        return 1
    bad = 0
    for p in plans:
        if a.plans or contracts.parse_plan(p, root):
            tasks, errs = contracts.validate_plan(p, root)
            if tasks:  # resolve depends_on against every plan: cross-plan dependencies are allowed
                errs = contracts.validate_tasks(tasks, known)
            print(f"{'FAIL' if errs else 'ok  '} {p.relative_to(root)} ({len(tasks)} tasks)")
            for e in errs:
                print(f"     {e}")
            for t in tasks:
                if why := G.manual_reason(t, cfg):
                    print(f"     warn: {t.id} is not factory-runnable: {why}")
            bad += bool(errs)
    return 1 if bad else 0


def cmd_run(a) -> int:
    root = repo_root()
    try:
        tasks = contracts.load_all(root)
        plan = None if a.target in tasks else contracts.find_plan(root, a.target)
    except contracts.ContractError as e:
        print(f"FAIL {e}", file=sys.stderr)
        return 1
    if a.target in tasks:
        a.task_id = a.target
        return cmd_run_one(a)
    if plan is None:
        print(f"{a.target} is neither a task id nor a plan (a path, or a plan's file name without .md)",
              file=sys.stderr)
        return 2
    return cmd_run_plan(a, plan, tasks)


def _child_args(a) -> list[str]:
    """Flags each task's child `factory run` inherits from the plan run's command line."""
    out = []
    for flag, value in (("--base", a.base), ("--model", a.model), ("--skip-gates", a.skip_gates or None),
                        ("--max-cost", a.max_cost), ("--flow", a.flow)):
        if value is not None:
            out += [flag, str(value)]
    out += ["--max-attempts", str(a.max_attempts)]
    for flag, on in (("--network", a.network), ("--no-sandbox", a.no_sandbox), ("--no-pr", a.no_pr),
                     ("--full-e2e", a.full_e2e), ("--notify", a.notify)):
        if on:
            out.append(flag)
    return out


def _refuse_test_step_without_paths(flow, cfg: C.Config) -> bool:
    if any(s.kind == "test" for s in flow.steps) and not cfg.test_paths:
        print(f"flow {flow.name} has a test step: set test_paths in .factory/config.yaml", file=sys.stderr)
        return True
    return False


def _refuse_missing_threat_model(root: Path, cfg: C.Config) -> bool:
    path = cfg.security.threat_model if cfg.security else None
    if path and not (root / path).is_file():
        print(f"security.threat_model: {path} is not a file in the main checkout", file=sys.stderr)
        return True
    return False


def _security_warnings(flow: F.Flow, cfg: C.Config, models: dict[str, str]) -> list[str]:
    """Security setup mistakes that should be visible without stopping the run."""
    security = [s for s in flow.steps if s.kind == "security"]
    if not security:
        return []
    warnings = []
    if cfg.security is None:
        warnings.append(f"flow {flow.name} has a security step but security is not configured: "
                        "the secrets and guarded_paths gates won't run")
    builds = [s for s in flow.steps if s.kind == "build"]
    for step in security:
        for build in builds:
            model = models.get(step.name)
            if model is not None and model == models.get(build.name):
                warnings.append(f"⚠ flow {flow.name}: the security step `{step.name}` and the build step "
                                f"`{build.name}` both run on {model}; the security review shares the builder's blind spots")
                break
    return warnings


def _web_search_preflight(flow: F.Flow, cfg: C.Config) -> bool:
    """Check search configuration before a task or plan creates a run or worktree."""
    if not any(step.web for step in flow.steps) or not cfg.web.search:
        return True
    import http.client

    from . import internet

    engine = cfg.web.search.get("engine", "")
    key = internet.SEARCH_KEYS.get(engine)
    if key and not os.environ.get(key):
        print(f"web search uses {engine}: set {key}", file=sys.stderr, flush=True)
        return False
    if engine == "searxng":
        url = cfg.web.search.get("url", "")
        try:
            internet.probe_searxng(url)
        except (OSError, ValueError, http.client.HTTPException) as e:
            print(f"warning: web search uses searxng at {url}, but it did not answer: {e}",
                  file=sys.stderr, flush=True)
    return True


def cmd_run_plan(a, plan: Path, tasks: dict) -> int:
    """Every task of one plan: one PR each, dependents stacked on their dependencies' open PRs."""
    import os

    from . import scheduler
    from .agents import flow_models, missing_keys

    root = repo_root()
    rel = str(plan.relative_to(root))
    try:
        mine = contracts.plan_order([t for t in tasks.values() if t.plan == rel])
    except contracts.ContractError as e:
        print(f"FAIL {e}", file=sys.stderr)
        return 1
    if not mine:
        print(f"{rel} has no task contracts", file=sys.stderr)
        return 1
    errs = contracts.validate_tasks(mine, tasks)
    if errs:
        print("contracts invalid:\n  " + "\n  ".join(errs), file=sys.stderr)
        return 1
    cfg = C.load(root)
    if _refuse_missing_threat_model(root, cfg):
        return 1
    name = contracts.plan_name(rel)
    try:
        flow = cfg.flow_for(name, a.flow)
    except C.ConfigError as e:
        print(e, file=sys.stderr)
        return 1
    if _refuse_test_step_without_paths(flow, cfg):
        return 1
    if not _web_search_preflight(flow, cfg):
        return 1
    if a.flow is None and name in cfg.plan_flows:
        a.flow = flow.name                         # children resolve the same flow as this plan run
    models = flow_models(root, flow, cfg, a.model)
    missing = missing_keys(models, os.environ)
    if missing:
        print(f"set {', '.join(missing)} first", file=sys.stderr)
        return 1
    db = _db()
    db.sync(tasks)       # the run works from the db; make sure it has the current contracts
    _refresh(db)         # merged dependencies, dead runs, stacked PRs to move
    skip = tuple(x for x in a.skip_gates.split(",") if x)
    manual = {t.id: why for t in mine if (why := G.manual_reason(t, cfg)) and "verification" not in skip}
    p = scheduler.Plan(name=name, tasks=[t.id for t in mine], parallel=a.parallel,
                       network_for=tuple(x for x in (a.network_for or "").split(",") if x),
                       child_args=_child_args(a), manual=manual)
    from .pipeline import Stopped
    try:
        results = scheduler.run(db, p, scheduler.default_launch(root))
    except Stopped:
        print(scheduler.summary(db, p))
        return 1
    print(scheduler.summary(db, p))
    return 0 if all(s in ("pr_open", "merged") for s in results.values()) else 1


def cmd_run_one(a) -> int:
    """Run one task, unless a run of it is alive on this board: then nothing is touched, and the exit code is
    the one of a run that lost its claim."""
    from . import runlock

    with runlock.hold(factory_home(), a.task_id) as holder:
        if holder:
            print(f"{a.task_id} is already running on this board ({holder}); "
                  f"follow it with `factory logs {a.task_id} -f`", file=sys.stderr)
            return 75
        return _run_one(a)


def _run_one(a) -> int:
    import os

    from .agents import LangChainRoles, flow_models, missing_keys, same_model_warning
    from .pipeline import KINDS, Options, Pipeline, PipelineError, Stopped, create_worktree, git, remove_worktree

    root = repo_root()
    home = factory_home()
    cfg = C.load(root)
    if _refuse_missing_threat_model(root, cfg):
        return 1
    task = contracts.find_task(root, a.task_id)
    try:
        flow = cfg.flow_for(contracts.plan_name(task.plan), a.flow)
    except C.ConfigError as e:
        print(e, file=sys.stderr)
        return 1
    fix_flow = flow.name == "fix"
    if _refuse_test_step_without_paths(flow, cfg):
        return 1
    if not _web_search_preflight(flow, cfg):
        return 1
    errs = contracts.validate_tasks([task], contracts.load_all(root))
    if errs:
        print("contract invalid:\n  " + "\n  ".join(errs), file=sys.stderr)
        return 1
    if (why := G.manual_reason(task, cfg)) and "verification" not in a.skip_gates:
        print(f"{task.id}: {why}", file=sys.stderr)
        return 1
    models = flow_models(root, flow, cfg, a.model)
    warn = same_model_warning(flow, models)
    warnings = ([warn] if warn else []) + _security_warnings(flow, cfg, models)
    missing = missing_keys(models, os.environ)
    if missing:
        print(f"set {', '.join(missing)} first (models: {', '.join(f'{r}={m}' for r, m in models.items())})",
              file=sys.stderr)
        return 1
    db = _db()
    db.upsert_task(task)
    row = db.task(task.id)
    if fix_flow and row["status"] not in ("conflict", "ci_failed", "changes_requested"):
        print(f"the fix flow reworks an open PR: {task.id} is {row['status']}", file=sys.stderr)
        return 2
    if row["status"] in ACTIVE + ("pr_open", "merged") and not a.force:
        print(f"{task.id} is {row['status']}; use --force to run again", file=sys.stderr)
        return 1
    stacked, unmet = db.deps(task)
    if unmet and not a.force:
        print(f"{task.id} waits for {', '.join(unmet)}: each dependency needs a merged or an open PR "
              f"(use --force to override)", file=sys.stderr)
        return 1
    old_wt = home / "worktrees" / task.id
    if not (row["status"] in ACTIVE and pid_alive(row["pid"])):
        if old_wt.exists():
            git(root, "worktree", "remove", "--force", str(old_wt))  # a finished run's leftovers
        for number in range(2, 6):
            candidate = home / "worktrees" / f"{task.id}.c{number}"
            if candidate.exists():
                remove_worktree(candidate, root)
    # Whether this run already owns an open PR is decided before --force clears its fields. Such a run
    # claims that PR before its worktree; only a fresh build takes a new branch's claim.
    open_pr_run = row["status"] in ("pr_open", "conflict", "ci_failed", "changes_requested") or \
        (row["status"] == "failed" and bool(row["pr_url"]))
    take_claim = not a.no_pr and not open_pr_run
    claim = resolution = rework = None

    def claim_rework(kind: str, base: str | None = None):
        nonlocal claim
        if a.no_pr:
            return None
        current = db.task(task.id)             # a restack just before the rework may have moved its candidate
        claim = claims.rework(root, home, task, current["candidate_sha"], kind, base=base)
        return claim

    try:
        if row["status"] == "conflict" and (not a.force or fix_flow):  # --force rebuilds only other flows
            wt, base_sha, pr_base, trunk, stacked, resolution = _replay(
                db, root, home, row, claim=lambda base: claim_rework("resolve", base))
        elif row["status"] == "ci_failed" and (not a.force or fix_flow):  # --force rebuilds only other flows
            from .stack import restack
            if (moved := restack(db, root, home, task.id)) and (now := db.task(task.id)["status"]) != "ci_failed":
                # The failure may have been its dependency's: CI judges the new head first.
                print(moved + ("; nothing to fix until CI runs on the new head" if now == "pr_open" else ""))
                return 0
            row = db.task(task.id)                          # a restack may have retargeted the PR
            fix = _ci_fix(root, home, row, claim=lambda base: claim_rework("ci", base))
            if fix is None:
                db.update(task.id, status="pr_open", note=None)
                print(f"{task.id}: CI no longer fails on {row['pr_url']}; nothing to fix")
                return 0
            wt, rework = fix
            base_sha, pr_base = row["base_sha"], row["base_ref"]
            stacked = [d for d in (row["stacked_on"] or "").split(",") if d and db.task(d)["status"] != "merged"]
        elif row["status"] == "changes_requested" and (not a.force or fix_flow):  # --force rebuilds other flows
            from .stack import restack
            if (moved := restack(db, root, home, task.id)) and (now := db.task(task.id)["status"]) != "changes_requested":
                # A dependency merged or moved; if that ended in a conflict, resolve it instead of reworking.
                print(moved)
                return 0
            row = db.task(task.id)                          # a restack may have retargeted the PR
            held = None
            if row["land_hold"] is not None:
                held = db.conn.execute("SELECT report FROM runs WHERE id=? AND task_id=? AND role='land' "
                                       "AND outcome='hold'", (row["land_hold"], task.id)).fetchone()
                if held is None:
                    raise PipelineError(f"{task.id}: land hold {row['land_hold']} has no lander report")
            fix = _review_fix(root, home, row, land=held["report"] if held is not None else None,
                              claim=lambda base: claim_rework("human_review", base))
            if fix is None:
                db.update(task.id, status="pr_open", note=None)
                print(f"{task.id}: no review requests changes on {row['pr_url']}; nothing to address")
                return 0
            wt, rework = fix
            base_sha, pr_base = row["base_sha"], row["base_ref"]
            stacked = [d for d in (row["stacked_on"] or "").split(",") if d and db.task(d)["status"] != "merged"]
        else:
            deps = [db.task(d) for d in stacked]
            if deps:   # build on the open PRs: start from the first, merge the others in; the PR targets the first
                trunk = deps[0]["trunk"] or deps[0]["base_ref"]
                pr_base, start = f"factory/{stacked[0]}", deps[0]["candidate_sha"]
                merge = tuple((d["id"], d["candidate_sha"]) for d in deps[1:])
            else:
                trunk = a.base or cfg.trunk or git(root, "rev-parse", "--abbrev-ref", "HEAD")
                pr_base, start, merge = trunk, _tip_or_local(root, trunk), ()
            if open_pr_run and not a.no_pr and row["candidate_sha"]:
                claim_rework("build", pr_base)  # --force rebuilds from the trunk, but claims the PR's old head first
            elif take_claim:
                claim = claims.create(root, home, task, pr_base, start)
            wt, base_sha = create_worktree(root, home, task.id, start, merge)
    except PipelineError as e:
        print(e, file=sys.stderr)
        return 1
    except claims.ClaimLost as e:
        db.update(task.id, note=str(e))
        print(e, file=sys.stderr)
        return 75
    except claims.ClaimError as e:
        print(e, file=sys.stderr)
        return 1
    # The open PR's head and the base it was built on. A resolution or rework moves both on the board as it
    # goes; if it fails they go back, so the board never pairs the PR's head with a base it wasn't built on.
    pr_head = ({"base_sha": row["base_sha"], "candidate_sha": row["candidate_sha"]}
               if resolution or rework else None)
    if resolution:      # the open PR and its candidate stay until the resolution replaces them
        deps = [db.task(d) for d in stacked]
        db.update(task.id, status="queued", base_ref=pr_base, base_sha=base_sha, trunk=trunk,
                  stacked_on=",".join(stacked) or None, attempts=0, note=None, progress=None)
    elif rework:        # likewise; the PR keeps its base and stack, only its head moves
        deps = [db.task(d) for d in stacked]
        db.update(task.id, status="queued", attempts=0, note=None, progress=None)
    else:
        db.update(task.id, status="queued", branch=f"factory/{task.id}", base_ref=pr_base, base_sha=base_sha,
                  trunk=trunk, stacked_on=",".join(stacked) or None,
                  candidate_sha=(row["candidate_sha"] if claim and open_pr_run else None),
                  pr_url=claim.url if claim else (row["pr_url"] if open_pr_run and not a.no_pr else None),
                  land_hold=None, land_holds=0, land_fixes=0, attempts=0, note=None,
                  progress=None)
        try:
            landstate.delete_task(root, task.id)
        except Exception as e:
            print(f"warning: couldn't delete {task.id}'s shared land record: {e}", file=sys.stderr)
    db.claim(task.id, os.getpid())

    def _stopped(signum, frame):
        raise Stopped("stopped by factory stop")

    previous_sigterm = signal.signal(signal.SIGTERM, _stopped)
    sbx = S.make(wt, home / "cache", sandbox=not a.no_sandbox, network=a.network, cfg=cfg.sandbox)
    opts = Options(base_ref=pr_base, max_attempts=a.max_attempts, open_pr=not a.no_pr,
                   skip_gates=tuple(x for x in a.skip_gates.split(",") if x), full_e2e=a.full_e2e,
                   max_cost=a.max_cost, config=cfg, stacked_on=tuple(f"{d['id']} ({d['pr_url']})" for d in deps),
                   resolution=resolution, rework=rework, flow=flow, claim=claim)
    log = RunLog(log_path(home, task.id), echo=not a.quiet)
    log("run", f"=== {task.id}: worktree {wt} on factory/{task.id} from {pr_base} ({base_sha[:12]})"
               + (f", stacked on {', '.join(stacked)}" if stacked else "")
               + (f", resolving conflicts in {', '.join(resolution.conflicts) or 'nothing (replays cleanly)'}"
                  if resolution else "")
               + (f", {KINDS[rework.kind].log(rework)}" if rework else "")
               + f"; models {', '.join(f'{r}={m}' for r, m in models.items())}")
    if flow is F.FALLBACK:
        log("run", "no flows are configured; the fallback runs build, review and gates")
    for warning in warnings:
        log("run", warning)
        print(warning, file=sys.stderr)
    print(f"log: {log.path}  (follow elsewhere: factory logs {task.id} -f)", flush=True)
    if claim:
        claims.ClaimHeartbeat(root, claim, log).start()
    claim_lost = False
    try:
        try:
            result = Pipeline(db, LangChainRoles(root, a.model, cfg=cfg), task, wt, base_sha, sbx, opts, log=log,
                              transcript_dir=home / "transcripts" / task.id).run()
        except (Stopped, KeyboardInterrupt):
            result = {"outcome": "stopped"}
        except claims.ClaimLost as e:
            claim_lost = True
            db.update(task.id, status="failed", progress=None, note=str(e))
            result = {"outcome": "failed"}
    finally:
        if claim:
            claims.stop_heartbeat(claim)
        signal.signal(signal.SIGTERM, previous_sigterm)
        if pr_head and db.task(task.id)["status"] == "failed":
            db.update(task.id, **pr_head)
        row = db.task(task.id)
        try:
            if resolution and row["status"] == "failed":
                db.update(task.id, note=f"{row['note']}\n\nThe PR still holds {resolution.old_candidate[:12]}, which conflicts "
                                        f"with {resolution.onto}. Running the task again rebuilds it from scratch.")
                row = db.task(task.id)
            if rework and row["status"] == "failed":
                db.update(task.id, note=f"{row['note']}\n\n" + KINDS[rework.kind].failure_note(rework))
                row = db.task(task.id)
            if claim and row["status"] == "failed" and not claim_lost:
                try:
                    claims.end(root, home, claim, row["note"])
                    if claim.body is None:
                        # The draft is closed and its branch gone: the next run is a fresh build, not a rework.
                        db.update(task.id, pr_url=None, candidate_sha=None)
                    elif claim.old_head:
                        # A failed candidate may have been recorded while it built; the PR and board stay on the old head.
                        db.update(task.id, candidate_sha=claim.old_head)
                except claims.ClaimLost as e:
                    db.update(task.id, note=str(e))
                except claims.ClaimError as e:
                    log("claim", f"could not end the claim: {e}")
                    print(f"warning: could not end the claim: {e}", file=sys.stderr)
                row = db.task(task.id)
        finally:
            for message in db.drop_messages(task.id):
                log("run", "not delivered, the run ended first: " + clip(message["text"], 240))
            log.close()
    summary = (f"{task.id}: {row['status']} after {row['attempts']} build(s)"
               + (f" — {row['pr_url']}" if row["pr_url"] else "")
               + (f" — ${row['cost_usd']:.2f}" if row["cost_usd"] is not None else ""))
    print(summary + (f"\n{row['note']}" if row["note"] else ""))
    if a.notify:
        _notify(f"factory: {task.id} {row['status']}", row["pr_url"] or observe.failing_summary(row["note"]))
    return 0 if result.get("outcome") in ("pr_open", "verified") else 1


def _tip_or_local(root: Path, trunk: str) -> str:
    """Start from the trunk as origin has it; the local branch only when origin cannot be reached."""
    from .pipeline import PipelineError, trunk_tip
    try:
        return trunk_tip(root, trunk)
    except PipelineError as e:
        print(f"warning: building on the local {trunk}, which may be behind origin: {e}", file=sys.stderr)
        return trunk


def _replay(db, root: Path, home: Path, row, claim=None):
    """A conflicting PR's change replayed onto where it now belongs: its one open dependency's candidate, or
    the trunk as origin has it. Returns (worktree, base sha, PR base, trunk, still-open dependencies, Resolution)."""
    from .pipeline import PipelineError, branch_name, replay_worktree, trunk_tip
    from .stack import retarget
    deps = [d for d in (row["stacked_on"] or "").split(",") if d and db.task(d)["status"] != "merged"]
    trunk = row["trunk"] or row["base_ref"]
    if len(deps) > 1:
        raise PipelineError(f"{row['id']} is stacked on several open PRs ({', '.join(deps)}); merge them, "
                            f"`factory status --refresh`, then run it again")
    if deps:
        onto, label = db.task(deps[0])["candidate_sha"], branch_name(deps[0])
    else:
        onto, label = trunk_tip(root, trunk), trunk
    if claim:
        claim(label)
    wt, resolution = replay_worktree(root, home, row["id"], row["base_sha"], row["candidate_sha"], onto, label)
    if row["base_ref"] != label:        # its dependency merged while it waited: the PR moves to the trunk
        retarget(root, row["pr_url"], label)
    return wt, onto, label, trunk, deps, resolution


def _ci_fix(root: Path, home: Path, row, claim=None):
    """The open PR's branch at the candidate its CI failed on, and what failed: (worktree, Rework). None when CI
    no longer fails there (a job was re-run, or is running again)."""
    from . import ci
    from .pipeline import PipelineError, Rework, branch_name, create_worktree, git
    pr = _pr_state(row["pr_url"])
    if not pr:
        raise PipelineError(f"can't read the checks of {row['pr_url']} from GitHub")
    red = ci.red(pr, row["candidate_sha"])
    if red is None:
        raise PipelineError(f"{row['pr_url']} has head {(pr.get('headRefOid') or '?')[:12]}, not the factory's candidate "
                            f"{row['candidate_sha'][:12]}: someone pushed to it. Fix CI there, or --force to rebuild")
    if not red:
        return None
    git(root, "fetch", "-q", "origin", branch_name(row["id"]), check=False)   # a PR taken up from another board
    if claim:
        claim(row["base_ref"])
    wt, _ = create_worktree(root, home, row["id"], row["candidate_sha"])
    return wt, Rework(kind="ci", old_candidate=row["candidate_sha"], what=tuple(c.name for c in red),
                     brief=ci.brief(root, row["pr_url"], row["candidate_sha"], red))


def _review_fix(root: Path, home: Path, row, land: str | None = None, claim=None):
    """The open PR's branch at the candidate its lander or human reviews held: (worktree, Rework). None when
    only human reviews applied and no unaddressed one requests changes (they were approved or dismissed)."""
    from . import reviews
    from .pipeline import PipelineError, Rework, create_worktree, branch_name, git
    pr = _pr_state(row["pr_url"])
    if not pr:
        raise PipelineError(f"can't read the reviews of {row['pr_url']} from GitHub")
    if pr.get("headRefOid") and pr["headRefOid"] != row["candidate_sha"]:
        raise PipelineError(f"{row['pr_url']} has head {(pr.get('headRefOid') or '?')[:12]}, not the factory's "
                            f"candidate {row['candidate_sha'][:12]}: someone pushed to it. Address the reviews "
                            f"there, or --force to rebuild")
    snap = reviews.fetch(root, row["pr_url"])
    if snap is None:
        raise PipelineError(f"can't read the reviews of {row['pr_url']} from GitHub")
    reqs = reviews.requests(snap, row["reviews_addressed"])
    if not reqs and land is None:
        return None
    through = max((r.get("id") or 0 for r in reviews.covered(snap, row["reviews_addressed"])), default=0) \
        if reqs else None
    what = tuple(dict.fromkeys(reviews._login(r) for r in reqs))
    briefs = []
    if land is not None:
        briefs.append(f"# Address the lander\n\nThe lander held this PR at {row['candidate_sha']}. "
                      f"Address its findings on the PR's branch at that commit.\n\n"
                      f"{land or 'The lander gave no detailed report.'}")
    if reqs:
        briefs.append(reviews.brief(root, row["pr_url"], snap, row["reviews_addressed"]))
    git(root, "fetch", "-q", "origin", branch_name(row["id"]), check=False)   # a PR taken up from another board
    if claim:
        claim(row["base_ref"])
    wt, _ = create_worktree(root, home, row["id"], row["candidate_sha"])
    return wt, Rework(kind="land" if land is not None else "human_review", old_candidate=row["candidate_sha"],
                      what=what, brief="\n\n".join(briefs), through=through)


def _notify(title: str, body: str) -> None:
    import shutil
    if shutil.which("notify-send"):
        subprocess.run(["notify-send", title, body or ""], capture_output=True)


def _pr_state(url: str) -> dict:
    """GitHub's view of a PR: its state, mergeability, head, checks, base and changed files, or {} when gh fails.
    GitHub computes `mergeable` lazily: UNKNOWN now is usually known by the next refresh."""
    # The head comes from `commits`: older gh (2.4, Ubuntu's) has no `headRefOid` field and rejects the call.
    p = subprocess.run(["gh", "pr", "view", url, "--json",
                        "state,mergeable,mergeStateStatus,commits,statusCheckRollup,baseRefName,files,title,body,isDraft,reviews"],
                       capture_output=True, text=True)
    try:
        pr = json.loads(p.stdout) if p.returncode == 0 else {}
    except json.JSONDecodeError:
        return {}
    if commits := pr.pop("commits", None):
        pr["headRefOid"] = commits[-1].get("oid")
    return pr


def _factory_pr_list(root: Path) -> list[dict] | None:
    """Every factory PR on GitHub, closed ones too, including the claim and candidate markers in its body.
    None when gh fails."""
    p = subprocess.run(["gh", "pr", "list", "--state", "all", "--limit", "1000", "--json",
                        "headRefName,url,state,baseRefName,mergedAt,isDraft,body"],
                       cwd=root, capture_output=True, text=True)
    try:
        prs = json.loads(p.stdout) if p.returncode == 0 else None
    except json.JSONDecodeError:
        return None
    return None if prs is None else [pr for pr in prs if pr["headRefName"].startswith("factory/")]


def _factory_prs(prs: list[dict] | None) -> dict[str, dict]:
    """The factory PRs by task id, an open one ahead of a merged one. Closed PRs are left out (a board reset
    leaves old ones behind)."""
    found: dict[str, dict] = {}
    for pr in prs or []:
        task_id = pr["headRefName"].removeprefix("factory/")
        if task_id != pr["headRefName"] and pr["state"] in ("OPEN", "MERGED") and \
                found.get(task_id, {}).get("state") != "OPEN":
            found[task_id] = pr
    return found


def _save_claim(db, row, pr: dict, home: Path) -> bool:
    """Record another board's block (and its URL); never record this board's own claim."""
    block = claims.parse(pr.get("body"))
    claim = None
    if block is not None and block.get("board") != claims.board_id(home):
        # A queued task keeps its old pr_url, so readiness takes the claimed PR's URL from here.
        claim = json.dumps({**block, "url": pr.get("url")}, separators=(",", ":"))
    fields = {"claim": claim}
    if claim and row["status"] in ("conflict", "ci_failed", "changes_requested"):
        fields.update(status="pr_open", note=None)
    if claim != row["claim"] or "status" in fields:
        db.update(row["id"], **fields)
    return claim is not None


def _record_failed_claim(db, row, pr: dict) -> None:
    """Keep the latest timestamp from a failed-claim block at the start of a closed PR body."""
    if pr.get("state") != "CLOSED":
        return
    at = claims.failed_at(pr.get("body"))
    if not at:
        return
    try:
        current = dt.datetime.fromisoformat(at.replace("Z", "+00:00"))
        current = current.replace(tzinfo=dt.timezone.utc) if current.tzinfo is None else current
        previous_at = row["claim_failed_at"]
        if previous_at:
            previous = dt.datetime.fromisoformat(previous_at.replace("Z", "+00:00"))
            previous = previous.replace(tzinfo=dt.timezone.utc) if previous.tzinfo is None else previous
            if current.astimezone(dt.timezone.utc) <= previous.astimezone(dt.timezone.utc):
                return
    except ValueError:
        return
    if at != row["claim_failed_at"]:
        db.update(row["id"], claim_failed_at=at)


def _take_marked_candidate(db, row, pr: dict, root: Path, remote: str = "origin"):
    """Take up a different head only when the PR body's final marker names that exact head."""
    from .pipeline import PipelineError, branch_name, git
    head = pr.get("headRefOid")
    if not head or head == row["candidate_sha"] or prbody.candidate_sha(pr.get("body")) != head:
        return row
    base = pr.get("baseRefName") or row["base_ref"] or row["trunk"] or "main"
    try:
        git(root, "fetch", "-q", remote, branch_name(row["id"]), base)
        base_sha = git(root, "merge-base", head, f"{remote}/{base}")
    except PipelineError as e:
        print(f"{row['id']}: can't take up its marked head {head[:12]}: {e}", file=sys.stderr)
        return row
    db.update(row["id"], candidate_sha=head, base_sha=base_sha)
    return db.task(row["id"])


def _adopt(db, root: Path, home: Path, remote: str = "origin") -> None:
    """Take up factory PRs this board didn't open: another maintainer's runs, or this board's before a reset.
    A queued or failed task without a PR takes up an open or merged one on factory/<task>. A foreign claim on
    a waiting draft or a failed task's existing open PR is only recorded, leaving its status and candidate alone.
    Holds (abandoned) and running tasks are left alone."""
    from . import reviews
    from .pipeline import PipelineError, branch_name, git
    from .stack import landing
    rows = db.tasks()
    waiting = [r for r in rows if r["status"] in ("queued", "failed") and not r["pr_url"]]
    failed_with_prs = [r for r in rows if r["status"] == "failed" and r["pr_url"]]
    listed = _factory_pr_list(root) if rows else None
    by_id = {row["id"]: row for row in rows}
    for pr in listed or []:
        if pr["state"] == "CLOSED" and (row := by_id.get(pr["headRefName"].removeprefix("factory/"))):
            _record_failed_claim(db, row, pr)
    if listed is None:
        return                           # an outage says nothing about which claims still exist
    prs = _factory_prs(listed)
    for row in failed_with_prs:
        pr = prs.get(row["id"])
        if pr is not None and pr["state"] == "OPEN":
            _save_claim(db, row, pr, home)
        elif row["claim"]:
            db.update(row["id"], claim=None)
    for row in waiting:
        pr = prs.get(row["id"])
        if pr is None:
            if row["claim"]:
                db.update(row["id"], claim=None)
            continue
        if pr["state"] == "OPEN" and pr.get("isDraft"):
            _save_claim(db, row, pr, home)
            continue             # drafts become candidates here only once their PR is ready
        branch = branch_name(row["id"])
        if pr["state"] == "MERGED":
            # Another board's merge is history this board can't judge: a PR merged into a factory branch
            # may still have reached the trunk some other way. It is taken up, with a warning.
            where = landing(listed, pr)
            then = "has yet to merge" if where == "waiting" else "had merged or closed first"
            note = None if where == "trunk" else \
                f"{pr['url']} merged into {pr['baseRefName']}, which {then}: check its changes reached the trunk"
            db.update(row["id"], status="merged", branch=branch, pr_url=pr["url"], note=note, progress=None, claim=None)
            print(f"{row['id']}: merged in {pr['url']} (taken up from GitHub)" + (f"; but {note}" if note else ""),
                  file=sys.stderr)
            continue
        if row["claim"]:
            db.update(row["id"], claim=None)
        base = pr["baseRefName"]
        try:            # the task's own changes are those after where its branch left its base
            git(root, "fetch", "-q", remote, branch, base)
            candidate = git(root, "rev-parse", f"{remote}/{branch}")
            base_sha = git(root, "merge-base", candidate, f"{remote}/{base}")
        except PipelineError as e:
            print(f"{row['id']}: can't take up {pr['url']}: {e}", file=sys.stderr)
            continue
        dep = base.removeprefix("factory/") if base.startswith("factory/") else None
        trunk, hops = base, 0
        while trunk.startswith("factory/") and (up := prs.get(trunk.removeprefix("factory/"))) and hops < 20:
            trunk, hops = up["baseRefName"], hops + 1       # a stack ends on the trunk
        addressed = {}
        snap = reviews.fetch(root, pr["url"], paginate_single=True)
        if snap is not None:
            addressed["reviews_addressed"] = max((r.get("id") or 0 for r in snap.reviews), default=0)
        db.update(row["id"], status="pr_open", branch=branch, pr_url=pr["url"], base_ref=base, base_sha=base_sha,
                  candidate_sha=candidate, trunk=None if trunk.startswith("factory/") else trunk, stacked_on=dep,
                  note="PR opened outside this board; taken up from GitHub", progress=None, claim=None, **addressed)
        print(f"{row['id']}: PR open at {pr['url']}" + (f", stacked on {dep}" if dep else "")
              + " (taken up from GitHub)", file=sys.stderr)


def _merged(db, row, prs: list[dict] | None) -> None:
    """The task's PR merged. The task is merged once the PR's changes reached the trunk: a stacked PR merged
    before refresh retargeted it lands in its dependency's branch, and only that branch's own PR, merged
    later, carries it on. Merged after that PR, its changes are stranded: the task becomes `conflict`, and
    running it replays them onto the trunk in a new PR. Changes on the trunk by other means count."""
    from .pipeline import PipelineError, git
    from .stack import landing, on_trunk
    tid, url = row["id"], row["pr_url"]
    pr = next((p for p in prs or [] if p["url"] == url), None)
    if pr is None:          # gh can't list the PRs now: a PR on the trunk is merged, a stacked one waits
        if not (row["base_ref"] or "").startswith("factory/"):
            db.update(tid, status="merged")
        return
    where = landing(prs, pr)
    if where == "trunk":
        db.update(tid, status="merged")
        return
    root, base, trunk = repo_root(), pr["baseRefName"], row["trunk"] or "main"
    try:
        git(root, "fetch", "-q", "origin", trunk)
    except PipelineError:
        pass                # judge against the trunk as last fetched; the next refresh looks again
    if row["base_sha"] and row["candidate_sha"] and \
            on_trunk(root, row["base_sha"], row["candidate_sha"], f"origin/{trunk}"):
        db.update(tid, status="merged", note=f"{url} merged into {base}, not {trunk}, but its changes are on {trunk}")
        print(f"{tid}: merged ({url} merged into {base}, and its changes are on {trunk})", file=sys.stderr)
        return
    if where == "waiting":
        note = f"{url} merged into {base}: it reaches {trunk} when the PR of {base} merges"
        if row["note"] != note:
            db.update(tid, note=note)
            print(f"{tid}: {note}", file=sys.stderr)
        return
    note = (f"{url} merged into {base} after the PR of {base} had merged or closed, so its changes never "
            f"reached {trunk}: `factory run {tid}` replays them onto {trunk} in a new PR")
    if row["status"] != "conflict" or row["note"] != note:
        db.update(tid, status="conflict", base_ref=trunk, note=note)
        print(f"{tid}: not merged: {note}", file=sys.stderr)


def _refresh(db) -> None:
    from . import ci
    from . import reviews
    home = factory_home()
    _adopt(db, repo_root(), home)
    prs: list[dict] | None = None
    listed = False
    for row in db.tasks():
        if row["status"] in ACTIVE and row["pid"] and not pid_alive(row["pid"]):
            db.update(row["id"], status="failed", progress=None,
                      note=f"process {row['pid']} exited mid-run (killed or crashed); `factory clean` then rerun")
        if row["status"] in ("pr_open", "conflict", "ci_failed", "changes_requested") and row["pr_url"]:
            pr = _pr_state(row["pr_url"])
            if pr.get("state") == "OPEN":
                row = _take_marked_candidate(db, row, pr, repo_root())
                if _save_claim(db, row, pr, home):
                    continue                 # no checks, reviews or restack while another board holds it
            elif pr.get("state") == "CLOSED":
                _record_failed_claim(db, row, pr)
            if pr.get("state") in ("MERGED", "CLOSED") and row["claim"]:
                db.update(row["id"], claim=None)
            is_open = row["status"] in ("pr_open", "ci_failed", "changes_requested")
            status_now = row["status"]
            if pr.get("state") == "MERGED":
                if not listed:      # once per refresh, and only when something merged
                    prs, listed = _factory_pr_list(repo_root()), True
                _merged(db, row, prs)
                if row["candidate_sha"] and db.task(row["id"])["status"] == "merged":
                    from . import merges
                    merges.record(db, repo_root(), row, pr.get("headRefOid"))
            elif pr.get("state") == "CLOSED":
                db.update(row["id"], status="abandoned", land_hold=None, note="PR closed without merge")
            # A stacked PR is checked against its dependency by restack below, not by GitHub.
            elif pr.get("mergeable") == "CONFLICTING" and is_open and not row["stacked_on"]:
                if row["note"] != land.fix_cap_note(row):
                    db.update(row["id"], status="conflict",
                              note=f"its PR conflicts with {row['base_ref']}: `factory run {row['id']}` resolves it")
                print(f"{row['id']}: conflicts with {row['base_ref']} (`factory run {row['id']}` resolves them)",
                      file=sys.stderr)
            elif is_open and pr.get("headRefOid"):
                if pr["headRefOid"] != row["candidate_sha"]:
                    # Someone else pushed to the branch: not ours to fix or review.
                    db.update(row["id"], land_hold=None)
                    if row["status"] == "ci_failed":
                        db.update(row["id"], status="pr_open",
                                  note=f"its head {pr['headRefOid'][:12]} isn't the factory's candidate; its CI is left "
                                       f"to whoever pushed it")
                        print(f"{row['id']}: someone pushed to its PR; its CI is theirs now", file=sys.stderr)
                        status_now = "pr_open"
                    if row["status"] == "changes_requested":
                        db.update(row["id"], status="pr_open",
                                  note=f"its head {pr['headRefOid'][:12]} isn't the factory's candidate; its reviews "
                                       f"are left to whoever pushed it")
                        print(f"{row['id']}: someone pushed to its PR; its reviews are theirs now", file=sys.stderr)
                        status_now = "pr_open"
                else:
                    snap = reviews.fetch(repo_root(), row["pr_url"], paginate_single=True)
                    reqs = reviews.requests(snap, row["reviews_addressed"]) if snap else None
                    if row["land_hold"] is not None and status_now != "changes_requested":
                        db.update(row["id"], status="changes_requested")
                        status_now = "changes_requested"
                    if reqs is not None:
                        logins = ", ".join("@" + l for l in dict.fromkeys(reviews._login(r) for r in reqs))
                        if reqs and status_now != "changes_requested":
                            if row["note"] != land.fix_cap_note(row):
                                db.update(row["id"], status="changes_requested",
                                          note=f"a review requests changes ({logins}): `factory run {row['id']}` addresses them")
                            print(f"{row['id']}: changes requested by {logins} (`factory run {row['id']}` addresses them)",
                                  file=sys.stderr)
                            status_now = "changes_requested"
                        elif reqs and status_now == "changes_requested":
                            if row["note"] != land.fix_cap_note(row):
                                db.update(row["id"],
                                          note=f"a review requests changes ({logins}): `factory run {row['id']}` addresses them")
                        elif reqs == [] and status_now == "changes_requested" and row["land_hold"] is None:
                            db.update(row["id"], status="pr_open", note=None)
                            print(f"{row['id']}: no review requests changes now", file=sys.stderr)
                            status_now = "pr_open"
                    red = ci.red(pr, row["candidate_sha"])
                    if red and status_now == "pr_open":
                        db.update(row["id"], status="ci_failed",
                                  note=f"CI fails on its head: {ci.names(red)}: `factory run {row['id']}` fixes it")
                        print(f"{row['id']}: CI fails ({ci.names(red)}) (`factory run {row['id']}` fixes it)",
                              file=sys.stderr)
                    elif red == [] and status_now == "ci_failed":
                        db.update(row["id"], status="pr_open", note=None)
                        print(f"{row['id']}: CI no longer fails", file=sys.stderr)
    from .pipeline import PipelineError
    from .stack import restack
    tasks = db.tasks()
    claimed = {row["id"] for row in tasks if row["claim"]}
    for row in tasks:               # by id, so a plan's stack moves bottom-up
        if row["status"] in ("pr_open", "ci_failed", "changes_requested") and row["stacked_on"] and not row["claim"] \
                and not claimed.intersection(row["stacked_on"].split(",")):
            try:
                msg = restack(db, repo_root(), home, row["id"])
            except PipelineError as e:      # a failed fetch or push: this PR waits, the others carry on
                msg = f"{row['id']}: couldn't restack its PR, the next refresh tries again: {' '.join(str(e).split())}"
            if msg:
                print(msg, file=sys.stderr)
    root = repo_root()
    if C.load(root).land:
        try:
            snapshot = landstate.fetch(root)
        except Exception as e:
            print(f"warning: couldn't fetch shared land records: {type(e).__name__}: {e}", file=sys.stderr)
        else:
            landstate.cache(db, snapshot, _land_now())


def _claim_land(home: Path) -> bool:
    """Atomically claim this board's land pid file, removing one left by a dead process."""
    path = home / "land.pid"
    home.mkdir(parents=True, exist_ok=True)
    for _ in range(3):
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            with os.fdopen(fd, "w") as f:
                f.write(str(os.getpid()))
            return True
        except FileExistsError:
            try:
                pid = int(path.read_text().strip())
            except (OSError, ValueError):
                pid = None
            if pid_alive(pid):
                print(f"factory land is already running on this board (pid {pid})", file=sys.stderr)
                return False
            try:
                path.unlink()
            except FileNotFoundError:
                pass
    print("factory land is already running on this board (pid unknown)", file=sys.stderr)
    return False


def _land_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


class _LandHandoffs:
    """The shared records and notifications around land's existing judgement and merge pass."""

    def __init__(self, root: Path, home: Path, db, cfg: C.Config, ordered: list[contracts.Task],
                 fixes: land.Fixes, watching: bool, poll: int | None):
        self.root, self.home, self.db, self.cfg = root, home, db, cfg
        self.fixes = fixes
        self.board = claims.board_id(home)
        self.order = [task.id for task in ordered]
        self.watching, self.poll = watching, poll if poll is not None else 120
        self.started_at = _land_now()
        self.trunk = land.TrunkState("none", self._head())
        self.snapshot = landstate.Snapshot()
        self.previous: dict[str, handoff.Handoff] = {}
        self.last_reminder: dt.datetime | None = None
        self.unsynced: set[str] | None = None     # PRs whose comment or label may be out of date
        self.failed = False

    def _head(self) -> str:
        try:
            return land.git(self.root, "rev-parse", self.cfg.trunk).strip()
        except Exception:
            return ""

    def _failure(self, error: Exception) -> None:
        """Reporting is best-effort, and one broken shared ref must not flood every watch pass."""
        if self.failed:
            return
        self.failed = True
        land.event(f"land handoff: {type(error).__name__}: {error}")

    def fetch(self) -> landstate.Snapshot:
        self.failed = False
        try:
            return landstate.fetch(self.root)
        except Exception as e:
            self._failure(e)
            return landstate.Snapshot()

    def adopt(self, fetched: landstate.Snapshot) -> None:
        """Make this board's caps at least as high as every count just fetched."""
        for task_id, record in fetched.tasks.items():
            row = self.db.task(task_id)
            if row is None:
                continue
            holds = max(row["land_holds"] or 0, len(record.counts.holds))
            fixes = max(row["land_fixes"] or 0, record.counts.fixes)
            if holds != row["land_holds"] or fixes != row["land_fixes"]:
                self.db.update(task_id, land_holds=holds, land_fixes=fixes)

    def _promotion(self) -> tuple[str | None, int] | None:
        """Read the open promotion PR once; None means its old value should be kept."""
        if not self.cfg.land.release:
            return None, 0
        response = subprocess.run(
            ["gh", "pr", "list", "--head", self.cfg.trunk, "--base", self.cfg.land.release,
             "--state", "open", "--limit", "1", "--json", "url,body"],
            cwd=self.root, capture_output=True, text=True)
        if response.returncode != 0:
            return None
        try:
            prs = json.loads(response.stdout)
        except json.JSONDecodeError:
            return None
        if not isinstance(prs, list) or not prs:
            return None, 0
        pr = prs[0]
        return pr.get("url"), (pr.get("body") or "").count("landed by factory land")

    def _trunk_commit(self) -> str:
        subject = land.git(self.root, "log", "-1", "--format=%s", self.trunk.sha).strip()
        match = re.search(r"\(#(\d+)\)$", subject)
        if match is not None:
            number = match.group(1)
            task = next((row for row in self.db.tasks()
                         if (row["pr_url"] or "").rstrip("/").endswith(f"/{number}")), None)
            if task is not None:
                landed = self.db.conn.execute(
                    "SELECT 1 FROM runs WHERE task_id = ? AND role = 'land' AND outcome = 'merged'",
                    (task["id"],)).fetchone()
                who = "landed by factory land" if landed is not None else "merged by a person"
                return f"{self.trunk.sha[:12]} is #{number} ({task['id']}), {who}"
        return f"{self.trunk.sha[:12]} is {json.dumps(subject, ensure_ascii=False)}"

    def _instance(self, previous: handoff.Instance | None = None, *,
                  stop_reason: str | None = None) -> handoff.Instance:
        now = _land_now()
        stopped_at = now if stop_reason is not None else None
        same_wait = previous is not None and previous.trunk_sha == self.trunk.sha and \
            previous.trunk_state == self.trunk.state
        trunk_since = previous.trunk_since if same_wait else now
        if self.trunk.state not in ("red", "none"):
            trunk_since = None
        failed = self.trunk.failed_links or tuple(
            (name if name.startswith("factory /") else f"factory / {name}", "")
            for name in self.trunk.failed)
        promotion = self._promotion() if stop_reason is None else None
        if promotion is None:
            promotion = ((previous.promotion_url, previous.promotion_tasks)
                         if previous is not None else (None, 0))
        return handoff.Instance(
            board=self.board, host=socket.gethostname(), pid=os.getpid(), watching=self.watching,
            poll=self.poll, started_at=self.started_at, checked_at=now,
            stopped_at=stopped_at, stop_reason=stop_reason, trunk=self.cfg.trunk,
            trunk_sha=self.trunk.sha, trunk_state=self.trunk.state,
            trunk_failed=failed if self.trunk.state == "red" else (), trunk_since=trunk_since,
            trunk_commit=self._trunk_commit() if self.trunk.state == "red" else "",
            promotion_url=promotion[0], promotion_tasks=promotion[1])

    def _write_instance(self, instances: dict[str, handoff.Instance],
                        *, stop_reason: str | None = None) -> None:
        try:
            instances[self.board] = landstate.write_board(
                self.root, self._instance(instances.get(self.board), stop_reason=stop_reason))
        except Exception as e:
            self._failure(e)

    def publish(self, fetched: landstate.Snapshot, entries: list[tuple],
                closed: set[str], updates: dict[str, handoff.Handoff] | None = None) -> landstate.Snapshot:
        """Write this pass's records, then cache the complete fetched-and-written snapshot."""
        shared = dict(fetched.tasks)
        shared.update(updates or {})
        records = dict(shared)
        try:
            judged = land.handoff_records(
                self.db, self.cfg, entries, shared, board=self.board, fixes=self.fixes)
        except Exception as e:
            self._failure(e)
            judged = {}
        if self.unsynced is None:               # an earlier land may have failed to update these
            self.unsynced = {task_id for task_id, record in fetched.tasks.items() if record.state == "you"}
        for task_id, record in judged.items():
            old = fetched.tasks.get(task_id)
            try:
                written = landstate.write_task(
                    self.root, task_id, lambda current, record=record: handoff.carry(current, record))
                records[task_id] = written
            except Exception as e:
                self._failure(e)
                continue
            changed = old is None or (old.state, old.code, old.reason) != \
                (written.state, written.code, written.reason)
            if changed and (written.state == "you" or (old is not None and old.state == "you")):
                self.unsynced.add(task_id)
            if task_id in self.unsynced:
                try:
                    landstate.sync_comment(self.root, written.link, written)
                    self.unsynced.discard(task_id)
                except Exception as e:          # the next pass tries again
                    self._failure(e)
        for task_id in sorted(closed):
            if task_id not in records:
                continue
            try:
                landstate.delete_task(self.root, task_id)
                records.pop(task_id, None)
            except Exception as e:
                self._failure(e)
        try:
            self.trunk = land.trunk_state(self.root, self.cfg)
        except Exception as e:
            self._failure(e)
        instances = dict(fetched.instances)
        self._write_instance(instances)
        self.snapshot = landstate.Snapshot(tasks=records, instances=instances)
        try:
            landstate.cache(self.db, self.snapshot, _land_now())
        except Exception as e:
            self._failure(e)
        return self.snapshot

    def finish(self, reason: str) -> None:
        """A signal or exception is shared before the land process exits."""
        instances = dict(self.snapshot.instances)
        self._write_instance(instances, stop_reason=reason)
        self.snapshot = landstate.Snapshot(tasks=self.snapshot.tasks, instances=instances)

    def _block(self, record: handoff.Handoff) -> None:
        lines = handoff.render(record, record.link)
        land.event(lines[0])
        for line in lines[1:]:
            print(line, flush=True)

    def announce(self, snapshot: landstate.Snapshot) -> None:
        """Print changes once across watch passes, whoever wrote the shared record."""
        current = snapshot.tasks
        order = self.order + sorted(set(current) - set(self.order))
        for task_id in order:
            record = current.get(task_id)
            old = self.previous.get(task_id)
            if record is not None and record.state == "you" and (
                    old is None or old.state != "you" or
                    (old.code, old.reason) != (record.code, record.reason)):
                self._block(record)
            elif record is not None and old is not None and old.state == "you" and \
                    record.state != "you":
                land.event(f"{task_id}: no longer needs you ({record.state})")
        for task_id, old in self.previous.items():
            if old.state == "you" and task_id not in current:
                land.event(f"{task_id}: no longer needs you (merged)")
        self.previous = dict(current)
        needs = [current[task_id] for task_id in order
                 if task_id in current and current[task_id].state == "you"]
        now = dt.datetime.now(dt.timezone.utc)
        if not needs:
            self.last_reminder = None
            return
        if self.last_reminder is not None and (now - self.last_reminder).total_seconds() < 30 * 60:
            return
        names = []
        for record in needs:
            try:
                since = dt.datetime.fromisoformat(record.since)
                if since.tzinfo is None:
                    since = since.replace(tzinfo=dt.timezone.utc)
                minutes = max(0, int((now - since).total_seconds() // 60))
            except (TypeError, ValueError):
                minutes = 0
            names.append(f"{record.task_id} ({minutes}m)")
        land.event(f"still needs you: {', '.join(names)}: factory status lists them")
        self.last_reminder = now

    def summary(self) -> None:
        """A one-shot pass ends with everything in its selected plans that needs a person."""
        needs = [self.snapshot.tasks[task_id] for task_id in self.order
                 if task_id in self.snapshot.tasks and self.snapshot.tasks[task_id].state == "you"]
        if not needs:
            land.event("nothing needs you")
            return
        for record in needs:
            self._block(record)


def _land_live(a, root: Path, cfg: C.Config, ordered: list[contracts.Task]) -> int:
    """Run real land passes under the board lock; dry-run never reaches this path."""
    from .pipeline import Stopped

    home = factory_home()
    if not _claim_land(home):
        return 1
    db = open_db(home)
    fixes = land.Fixes(db, root, cfg, scheduler.default_launch(root), log=land.event)
    sharing = _LandHandoffs(root, home, db, cfg, ordered, fixes, a.watch, a.poll)
    reasons: dict[str, str] = {}
    refused = False
    previous = None

    def stop(signum, frame) -> None:
        raise Stopped()

    try:
        previous = signal.signal(signal.SIGTERM, stop)
    except ValueError:
        pass                         # a caller embedded off the main thread can't install handlers

    def collect() -> tuple[list[tuple], set[str]]:
        entries = []
        closed = set()
        for task in ordered:
            row = db.task(task.id)
            if row is None or not row["pr_url"]:
                continue
            pr = _pr_state(row["pr_url"])
            if pr.get("state") == "OPEN":
                entries.append((task, row, pr))
            elif pr.get("state") in ("MERGED", "CLOSED"):
                closed.add(task.id)
        return entries, closed

    def one_pass() -> land.PassResult:
        fetched = sharing.fetch()       # every pass reads the shared records before it judges
        sharing.adopt(fetched)
        if a.watch:
            fixes.reap()
        _refresh(db)                 # exactly the refresh factory status --refresh performs
        entries, _ = collect()
        if not entries:
            land.event("no open factory PRs")
        result = land.run_pass(db, root, home, cfg, entries, refresh=lambda: _refresh(db),
                               model=a.model, no_sandbox=a.no_sandbox, log=land.event, reasons=reasons,
                               shared=fetched.tasks)
        fixes.start(entries)
        try:
            current, closed = collect()
        except Exception as e:
            sharing._failure(e)
            current, closed = entries, set()
        before = {task.id: row["candidate_sha"] for task, row, _ in entries}
        replayed = []
        for task, row, pr in current:
            if task.id in before and before[task.id] != row["candidate_sha"]:
                pr = {**pr, "headRefOid": row["candidate_sha"]}
            replayed.append((task, row, pr))
        snapshot = sharing.publish(fetched, replayed, closed, result.records)
        if a.watch:
            sharing.announce(snapshot)
        return result

    try:
        while True:
            result = one_pass()
            refused |= result.refused
            if result.merged:
                try:
                    promoted = promote.run(root, cfg, db, review=False)
                    if promoted.warning:
                        land.event(promoted.warning)
                    if promoted.url:
                        land.event(f"promotion PR: {promoted.url}")
                except Exception as e:
                    land.event(f"promote failed: {type(e).__name__}: {e}")
            if not a.watch:
                sharing.summary()
                return 1 if refused else 0
            poll = a.poll if a.poll is not None else 120
            land.event(f"next land pass in {poll:g}s")
            time.sleep(poll)
    except (KeyboardInterrupt, Stopped):
        sharing.finish("stopped")
        land.event("factory land stopped")
        return 1 if refused else 0
    except Exception as e:
        reason = f"{type(e).__name__}: {e}"
        sharing.finish(reason)
        land.event(f"factory land failed: {reason}")
        return 1
    finally:
        db.close()
        if previous is not None:
            signal.signal(signal.SIGTERM, previous)
        try:
            (home / "land.pid").unlink()
        except FileNotFoundError:
            pass


def cmd_land(a) -> int:
    root = repo_root()
    cfg = C.load(root)
    if cfg.land is None:
        print("land: is not configured in .factory/config.yaml: factory land merges only into a configured trunk",
              file=sys.stderr)
        return 1
    paths = contracts.discover_plans(root, cfg)
    names = {p.stem for p in paths}
    for name in a.plan:
        if name not in names:
            print(f"{name} is not a plan (a plan's file name without .md)", file=sys.stderr)
            return 1
    selected = set(a.plan) if a.plan else names
    tasks = contracts.load_all(root, paths)
    ordered = []
    for path in paths:
        if path.stem not in selected:
            continue
        plan = str(path.relative_to(root))
        ordered.extend(contracts.plan_order([t for t in tasks.values() if t.plan == plan]))

    if not a.dry_run:
        return _land_live(a, root, cfg, ordered)

    home = factory_home()
    try:
        fetched = landstate.fetch(root)
    except Exception as e:
        land.event(f"land handoff: {type(e).__name__}: {e}")
        fetched = landstate.Snapshot()
    if not (home / "factory.db").is_file():
        print("no open factory PRs")
        return 0

    state = land.trunk_state(root, cfg)
    summary = {"green": "green",
               "red": f"red ({', '.join(state.failed)} failed)",
               "running": f"checks running ({state.pending} of {state.total} pending)",
               "none": "no checks yet"}[state.state]
    print(f"trunk {cfg.trunk} at {state.sha[:12]}: {summary}")
    db = open_db(home, readonly=True)
    entries = []
    try:
        for task in ordered:
            row = db.task(task.id)
            if row is None or not row["pr_url"]:
                continue
            pr = _pr_state(row["pr_url"])
            if pr.get("state") == "OPEN":
                entries.append((task, row, pr))
        records = land.handoff_records(db, cfg, entries, fetched.tasks, board="")
        for task, row, pr in entries:
            record = records[task.id]
            verdict, reason = land.readiness(row, task, pr, cfg)
            blocker = land.fix_blocker(row, cfg)
            if verdict == "waits" and reason == f"behind {cfg.trunk}":
                reason = f"{reason} (land replays it)"
            if record.state == "you":
                detail = f"needs you: {record.reason}"
            elif record.code == "blocked":
                detail = f"blocked by {record.blocked_by}"
            elif record.code == "waits" and verdict == "human":
                detail = f"waits: {record.reason}"
            elif verdict == "waits" and blocker is not None and row["land_fixes"] < cfg.land.max_fixes \
                    and not (row["pid"] and pid_alive(row["pid"])):
                detail = f"would fix: {blocker}"
            else:
                detail = "ready" if verdict == "ready" else \
                    f"waits: {reason}" if verdict == "waits" else f"waits for a human: {reason}"
            print(f"{task.id:<30} {detail} {row['pr_url']}")
            if record.state == "you" and record.next_step:
                print(f"  do: {record.next_step}")
    finally:
        db.close()
    if not entries:
        print("no open factory PRs")
    return 0


def cmd_tag_gate(a) -> int:
    from .tag_gate.run import main as tag_gate_main

    return tag_gate_main(a)


def cmd_promote(a) -> int:
    if a.show:
        db = _db()
        try:
            print(promote.show(db))
            return 0
        finally:
            db.close()
    root = repo_root()
    cfg = C.load(root)
    if cfg.land is None:
        print("land: is not configured in .factory/config.yaml: factory land merges only into a configured trunk",
              file=sys.stderr)
        return 1
    db = _db()
    try:
        result = promote.run(root, cfg, db, dry_run=a.dry_run, review=not a.no_review, model=a.model)
    except Exception as e:
        print(f"factory promote failed: {e}", file=sys.stderr)
        return 1
    finally:
        db.close()
    if result.warning:
        print(result.warning)
    if result.nothing:
        print(f"nothing to promote: {cfg.land.release} has everything on {cfg.trunk}")
    elif a.dry_run:
        print(f"{result.title}\n\n{result.body}")
    elif result.url:
        print(result.url)
    if result.review_failed:
        print(f"release review failed: {result.review_failed}", file=sys.stderr)
        return 1
    return 0


def _detail(db, r, record=None) -> str:
    return observe.detail(db, r, record)


def _local_config() -> C.Config:
    """Read the checkout's config without making a read-only board command call git."""
    directory = Path.cwd().resolve()
    for root in (directory, *directory.parents):
        if (root / C.CONFIG_PATH).is_file():
            return C.load(root)
    return C.load(directory)


def _land_configured() -> bool:
    return _local_config().land is not None


def _land_seconds(value: str | None, now: dt.datetime) -> float | None:
    if not value:
        return None
    try:
        stamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=dt.timezone.utc)
        return max(0, (now - stamp).total_seconds())
    except (TypeError, ValueError):
        return None


def _land_clock(value: str | None) -> str:
    try:
        return dt.datetime.fromisoformat((value or "").replace("Z", "+00:00")).strftime("%H:%M")
    except ValueError:
        return value or "unknown time"


def _print_land_status(groups, snapshot, fetched_at, records, now) -> None:
    instances = []
    for instance in snapshot.instances.values():
        active_at = instance.stopped_at or instance.checked_at
        age = _land_seconds(active_at, now)
        if age is not None and age <= 24 * 3600:
            instances.append((instance, age))
    if not snapshot.instances:
        print("land: no land has shared its state with this board")
    fetched = observe.human_secs(_land_seconds(fetched_at, now)) if fetched_at else None
    for instance, age in instances:
        if instance.stopped_at or instance.stop_reason:
            stopped = _land_clock(instance.stopped_at or instance.checked_at)
            state = f"stopped {stopped}: {instance.stop_reason or 'stopped'}"
        elif instance.watching:
            state = f"watching, last pass {observe.human_secs(age)} ago"
        else:
            state = f"one pass {observe.human_secs(age)} ago"
        line = (f"land on {instance.host}: {state} · {instance.trunk} {instance.trunk_state} "
                f"at {instance.trunk_sha[:7]}")
        if fetched is not None:
            line += f" · fetched {fetched} ago"
        print(line)

    rows = [row for _name, rs in groups for row in rs]
    open_prs = sum(row["status"] == "pr_open" for row in rows)
    cases = handoff.board_cases(snapshot.instances.values(), open_prs, now)
    needs = [(row, records[row["id"]]) for row in rows
             if row["id"] in records and records[row["id"]].state == "you"]
    if not cases and not needs:
        return
    print("needs you:")
    for code, reason, next_step in cases:
        print(f"NEEDS YOU {code}")
        print(f"    why:    {reason}")
        if next_step:
            print(f"    do:     {next_step}")
    for row, record in needs:
        for line in handoff.render(record, row["pr_url"] or record.link or ""):
            print(line)


def cmd_status(a) -> int:
    db = _db()
    if a.refresh:
        _refresh(db)
    rows = observe.in_plan(db.tasks(), a.plan)
    cfg = _local_config()
    land_configured = cfg.land is not None
    snapshot, fetched_at, records = landstate.Snapshot(), None, {}
    if land_configured:
        snapshot, fetched_at = landstate.cached(db)
        records = landstate.current(db, snapshot)
    if a.json:
        result = []
        for row in rows:
            item = dict(row) | {"detail": _detail(db, row)}
            if row["id"] in records:
                item["land"] = dataclasses.asdict(records[row["id"]])
            result.append(item)
        print(json.dumps(result, indent=2))
        return 0
    if not a.plan and not a.verbose:
        now = dt.datetime.now(dt.timezone.utc)
        b = board.load(db, factory_home(), land_configured, now)
        style = terminal.Style.detect(sys.stdout, no_color=a.no_color)
        print(terminal.status_view(b, style, name=cfg.name, now=now, empty=not rows))
        return 0
    groups = observe.plan_groups(db, rows)
    if worker := observe.worker_line(db, factory_home()):
        print(worker)
    if land_configured:
        _print_land_status(groups, snapshot, fetched_at, records, dt.datetime.now(dt.timezone.utc))
    if not rows:
        print(f"no tasks in {a.plan}" if a.plan else "no tasks yet — `factory sync` loads every contract from the plans")
    for name, rs in groups:
        print(f"{name}  {observe.strip(db, rs)}  {observe.counts(db, rs)}")
        for r in rs:
            cost = f"${r['cost_usd']:.2f}" if r["cost_usd"] is not None else ""
            status = "DEAD" if observe.liveness(r) else r["status"]
            print(f"  {r['id']:<32} {status:<10} builds={r['attempts']:<2} {cost:>6} "
                  f"{_detail(db, r, records.get(r['id']))}")
    return 0


def cmd_top(a) -> int:
    import time
    home = factory_home()
    db = _db()
    try:
        while True:
            screen = observe.render_top(db, home, events=a.events, plan=a.plan)
            if a.once:
                print(screen)
                return 0
            sys.stdout.write("\033[H\033[2J" + screen + f"\n\n(refreshing every {a.interval}s · Ctrl-C to exit)\n")
            sys.stdout.flush()
            time.sleep(a.interval)
    except KeyboardInterrupt:
        return 0


def cmd_web(a) -> int:
    from .web.server import App, make_server

    home = factory_home()
    root = repo_root()
    open_db(home).close()       # migrate once; requests use their own read-only connections
    app = App(home, root)
    explicit_port = a.port is not None
    try:
        srv = make_server(app, a.port if explicit_port else 8765)
    except OSError:
        if explicit_port:
            print(f"port {a.port} is in use; pick another with --port", file=sys.stderr)
            return 1
        srv = make_server(app, 0)
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    print(f"factory web: {url} (Ctrl-C to stop)", flush=True)
    if not a.no_open:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


def cmd_trace(a) -> int:
    db = _db()
    runs = [r for r in db.runs(a.task_id) if r["transcript"]
            and (not a.role or r["role"] == a.role) and (a.attempt is None or r["attempt"] == a.attempt)
            and (not a.step or r["step"] == a.step)]
    if not runs:
        print(f"no transcripts for {a.task_id}" + (f" role={a.role}" if a.role else ""), file=sys.stderr)
        return 1
    for r in (runs if a.all else runs[-1:]):
        print(f"=== {a.task_id} · {r['role']} #{r['attempt']} — {r['outcome'] or 'running'} ===")
        if Path(r["transcript"]).is_file():
            print(observe.render_trace(Path(r["transcript"])))
        print()
    return 0


def _print_thought_groups(task_id: str, groups, *, flush: bool = False) -> None:
    for index, group in enumerate(groups):
        if index:
            print()
        print(f"=== run {group.run_id} · role {group.role} · flow step {group.step} "
              f"· attempt {group.attempt} ===")
        if group.missing:
            print(f"transcript unavailable: {group.transcript}")
        for entry in group.entries:
            label = f"reply {entry.reply}"
            if entry.recorded_at:
                label += f" · recorded {entry.recorded_at}"
            print(label)
            if entry.thought.strip():
                print(f"thought: {entry.thought}")
            elif entry.thinking_tokens > 0:
                print(f"thought: {entry.thinking_tokens} thinking tokens; "
                      "the model did not share its reasoning")
            if entry.tool_names:
                print("tools: " + ", ".join(entry.tool_names))
            elif entry.reply_excerpt:
                print("reply: " + entry.reply_excerpt)
        print(f"factory transcript {task_id} --run-id {group.run_id} --full")
    if flush and groups:
        sys.stdout.flush()


def _follow_thoughts(db, a) -> int:
    cursor = observe.ThoughtCursor(db, a.task_id, role=a.role, step=a.step, attempt=a.attempt)
    shown = False
    try:
        # The reader records positions before returning the snapshot, so an append just after this
        # read is picked up by the first poll rather than skipped by seeking to the current EOF.
        groups = observe.thought_timeline(db, a.task_id, role=a.role, step=a.step, attempt=a.attempt,
                                         _cursor=cursor)
        while True:
            if groups:
                shown = True
                _print_thought_groups(a.task_id, groups, flush=True)
            row = db.task(a.task_id)
            following = row is not None and (
                row["status"] == "queued"
                or (row["status"] in ACTIVE and not observe.liveness(row)))
            if not following:
                # Completion and a dead worker can coincide with the last append or a newly visible run.
                groups = cursor.read(final=True)
                if groups:
                    shown = True
                    _print_thought_groups(a.task_id, groups, flush=True)
                break
            time.sleep(0.5)
            groups = cursor.read()
    except KeyboardInterrupt:
        return 0
    if not shown:
        print(f"no thoughts for {a.task_id}")
    return 0


def cmd_thoughts(a) -> int:
    db = _db()
    if db.task(a.task_id) is None:
        print(f"unknown task {a.task_id}", file=sys.stderr)
        return 1
    if a.follow:
        return _follow_thoughts(db, a)
    groups = observe.thought_timeline(db, a.task_id, role=a.role, step=a.step, attempt=a.attempt)
    if not groups:
        print(f"no thoughts for {a.task_id}")
        return 0
    _print_thought_groups(a.task_id, groups)
    return 0


def cmd_transcript(a) -> int:
    db = _db()
    runs = [r for r in db.runs(a.task_id) if r["transcript"]
            and (a.run_id is None or r["id"] == a.run_id)
            and (not a.role or r["role"] == a.role) and (a.attempt is None or r["attempt"] == a.attempt)
            and (not a.step or r["step"] == a.step)]
    if not runs:
        print(f"no transcripts for {a.task_id}" + (f" role={a.role}" if a.role else ""), file=sys.stderr)
        return 1
    if a.run_id is None and not a.all:
        runs = runs[-1:]
    for r in runs:
        path = Path(r["transcript"])
        cost = f", ${r['cost_usd']:.4f}" if r["cost_usd"] is not None else ""
        print(f"=== {r['role']} #{r['attempt']} — {r['outcome'] or 'running'} ({r['model'] or '-'}, "
              f"{r['steps']} steps, {r['tokens_in']} in / {r['tokens_out']} out{cost}, {r['refused']} refused) ===")
        print(f"    {path}")
        if path.is_file():
            print(observe.render_transcript(path, full=a.full, active=r["outcome"] is None))
        print()
    return 0


def cmd_start(a) -> int:
    """Run every selected plan as one persistent foreground board worker."""
    from . import worker

    root = repo_root()
    try:
        cfg = C.load(root)
        worker.selected_plans(root, cfg, a.plan)
    except (C.ConfigError, contracts.ContractError) as e:
        print(e, file=sys.stderr)
        return 1
    return worker.run(root, factory_home(), a)


def cmd_sync(a) -> int:
    root = repo_root()
    cfg = C.load(root)
    plans = contracts.discover_plans(root, cfg)
    try:
        tasks = contracts.load_all(root, plans)
    except contracts.ContractError as e:
        print(f"FAIL {e}", file=sys.stderr)
        return 1
    errs = contracts.validate_tasks(list(tasks.values()))
    if errs:
        print("contracts invalid (fix, then sync):\n  " + "\n  ".join(errs), file=sys.stderr)
        return 1
    db = _db()
    try:
        added, updated, orphaned = db.sync(tasks)
        print(f"synced {len(tasks)} tasks from the plans: {len(added)} added, {len(updated)} updated")
        for t in orphaned:
            print(f"  note: {t} is in the db but no longer in any plan")
        loaded = {p.stem for p in plans}
        for name in sorted(set(cfg.plan_flows) - loaded):
            print(f"warning: plan_flows names {name}, which matches no plan", file=sys.stderr)
        ready = [r["id"] for r in db.tasks() if r["status"] == "queued" and db.ready(r["id"])]
        print("ready to run: " + (", ".join(ready) if ready else "none"))
        print("run a whole plan: factory run <plan>   (e.g. factory run "
              + contracts.plan_name(next(iter(tasks.values())).plan) + ")" if tasks else "")
        return 0
    finally:
        db.close()


def cmd_logs(a) -> int:
    import time

    if a.all or not a.task_id:
        try:
            observe.follow_all(factory_home(), a.lines, a.follow)
        except KeyboardInterrupt:
            pass
        return 0
    path = log_path(factory_home(), a.task_id)
    if not path.exists():
        print(f"no log yet for {a.task_id} ({path})", file=sys.stderr)
        return 1
    db = _db()
    with path.open() as f:
        lines = f.readlines()
        sys.stdout.writelines(lines[-a.lines:] if a.lines else lines)
        sys.stdout.flush()
        if not a.follow:
            return 0
        idle = 0.0
        while True:
            line = f.readline()
            if line:
                sys.stdout.write(line)
                sys.stdout.flush()
                idle = 0.0
                continue
            time.sleep(0.5)
            idle += 0.5
            row = db.task(a.task_id)
            if idle >= 2 and (row is None or row["status"] not in ACTIVE + ("queued",)):
                print(f"-- {a.task_id} is {row['status'] if row else 'gone'}; stopped following --")
                return 0


def cmd_say(a) -> int:
    db = _db()
    row = db.task(a.task_id)
    if row is None:
        print(f"{a.task_id} isn't on the board", file=sys.stderr)
        return 1
    if row["status"] not in ACTIVE or not pid_alive(row["pid"]):
        print(f"{a.task_id} isn't running ({row['status']}); there's nothing to tell", file=sys.stderr)
        return 1
    text = sys.stdin.read() if a.message == ["-"] else " ".join(a.message)
    text = text.strip()
    if not text:
        print("the message is empty", file=sys.stderr)
        return 1
    if len(text) > 4_000:
        print(f"the message is {len(text):,} characters; the limit is 4,000", file=sys.stderr)
        return 1
    db.add_message(a.task_id, text)
    print(f"sent to {a.task_id}: the agent gets it before its next model call")
    return 0


def cmd_show(a) -> int:
    db = _db()
    row = db.task(a.task_id)
    if row is None:
        print(f"{a.task_id} is not in the factory", file=sys.stderr)
        return 1
    print(f"# {row['id']} — {row['status']}\n")
    for k in ("plan", "branch", "base_ref", "base_sha", "candidate_sha", "pr_url", "attempts", "note"):
        print(f"- {k}: {row[k]}")
    if row["cost_usd"] is not None:
        print(f"- cost: ${row['cost_usd']:.4f}")
    if row["status"] in ACTIVE:
        print(f"- process: {row['pid']} ({'alive' if pid_alive(row['pid']) else 'GONE'}), now: {row['activity']}")
    messages = db.run_messages(a.task_id)
    if messages:
        print("\n## Messages this run")
        for message in messages:
            sent = dt.datetime.fromisoformat(message["sent_at"].replace("Z", "+00:00"))
            sent = sent.replace(tzinfo=dt.timezone.utc) if sent.tzinfo is None else sent.astimezone(dt.timezone.utc)
            fate = db.message_fate(message)
            print(f"- {sent:%H:%M:%S} UTC — {fate} — {message['text']}")
    record = None
    if _land_configured():
        snapshot, _fetched_at = landstate.cached(db)
        record = landstate.current(db, snapshot).get(a.task_id)
    if record is not None:
        counts = record.counts
        print("\n## land\n")
        print(f"- state: {record.state}")
        print(f"- reason: {record.reason}")
        print(f"- next step: {record.next_step or '-'}")
        print(f"- since: {record.since}")
        print(f"- blocks: {', '.join(record.blocks) or '-'}")
        print(f"- counts: holds={','.join(counts.holds) or '0'}, fixes={counts.fixes}, "
              f"no_verdict={json.dumps(counts.no_verdict, sort_keys=True)}, refused={counts.refused}")
        print(f"- board: {record.board}")
        print(f"- checked_at: {record.checked_at}")
    for r in db.runs(a.task_id):
        if a.role and r["role"] != a.role:
            continue
        if a.step and r["step"] != a.step:
            continue
        stats = f"{r['steps']} steps, {r['tokens_in']} in / {r['tokens_out']} out"
        stats += f", ${r['cost_usd']:.4f}" if r["cost_usd"] is not None else ""
        stats += f", {r['refused']} tool calls refused" if r["refused"] else ""
        candidate = ""
        if r["candidate"] is not None:
            total = db.conn.execute(
                "SELECT MAX(candidate) FROM runs WHERE task_id=? AND flow IS ? AND attempt=? "
                "AND candidate IS NOT NULL", (a.task_id, r["flow"], r["attempt"])).fetchone()[0]
            candidate = f" · candidate {r['candidate']} of {total}"
            if r["sha"] is not None and r["sha"] == row["candidate_sha"]:
                candidate += " · chosen"
        print(f"\n## {r['role']} #{r['attempt']} — {r['outcome']} (flow {r['flow'] or '-'}, "
              f"step {r['step'] or r['role']}, {r['model'] or '-'}, prompt {r['prompt_version'] or '-'}, "
              f"{r['started_at']}; {stats}){candidate}")
        if r["transcript"]:
            hint = f"factory transcript {a.task_id} --role {r['role']} --attempt {r['attempt']}"
            if r["step"]:
                hint += f" --step {r['step']}"
            print(f"transcript: {hint}")
        print()
        print(r["report"] or "")
    return 0


def cmd_stats(a) -> int:
    from . import stats
    try:
        data = stats.collect(_db(), a.since, a.until, a.plan)
    except ValueError as e:
        print(f"FAIL {e}", file=sys.stderr)
        return 2
    if data is None:
        print("no runs in the window")
        return 0
    print(json.dumps(data, indent=2) if a.json else stats.render(data))
    return 0


def cmd_gates(a) -> int:
    """Gates for a ref, in a throwaway detached worktree (for reviewing hand-written work)."""
    from .pipeline import git

    root = repo_root()
    home = factory_home()
    cfg = C.load(root)
    task = contracts.find_task(root, a.task_id)
    sha = git(root, "rev-parse", "--verify", f"{a.ref}^{{commit}}")
    row = _db().task(task.id)
    stacked = a.base is None and row is not None and row["stacked_on"] and row["base_sha"]
    a.base = row["base_sha"] if stacked else (a.base or cfg.trunk or "main")  # stacked PRs use their dependency
    base = git(root, "merge-base", a.base, sha)
    wt = home / "review" / f"{task.id}-{sha[:12]}"
    if not wt.exists():
        git(root, "worktree", "add", "-q", "--detach", str(wt), sha)
    try:
        sbx = S.make(wt, home / "cache", sandbox=not a.no_sandbox, cfg=cfg.sandbox)
        gs = G.run_gates(task, wt, base, sha, sbx, cfg, skip=tuple(x for x in a.skip.split(",") if x),
                         full_e2e=a.full_e2e)
    finally:
        git(root, "worktree", "remove", "--force", str(wt), check=False)
    print(f"# Gates · {task.id} · {a.ref} ({sha[:12]}) vs {a.base} (merge-base {base[:12]})\n")
    print(G.table(gs))
    print(f"\n{'PASS' if G.passed(gs) else 'FAIL'}")
    return 0 if G.passed(gs) else 1


def _stop_pid(pid: int, wait: float) -> bool:
    """SIGTERM a process, then SIGKILL it after `wait` seconds. Return whether the kill was needed."""
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    deadline = time.monotonic() + max(0.0, wait)
    while pid_alive(pid):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(0.1, remaining))
    if not pid_alive(pid):
        return False
    try:
        pgid = os.getpgid(pid)
        if pgid == pid:
            os.killpg(pgid, signal.SIGKILL)
        else:
            os.kill(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    return True


def _stop_task(db, row, wait: float) -> int:
    tid, pid = row["id"], row["pid"]
    if row["status"] not in ACTIVE or not pid_alive(pid):
        print(f"{tid} is {row['status']}; nothing to stop", file=sys.stderr)
        return 1
    killed = _stop_pid(pid, wait)
    current = db.task(tid)
    if current is not None and current["status"] in ACTIVE:
        from .pipeline import stopped_note
        db.update(tid, status="failed", progress=None, note=stopped_note())
    print(f"stopped {tid} (pid {pid})" + (" (killed)" if killed else ""))
    return 0


def _stop_plan(db, home: Path, root: Path, plan: Path, wait: float) -> int:
    from .scheduler import plan_pid_file

    rel = str(plan.relative_to(root))
    name = contracts.plan_name(rel)
    stopped = 0
    pid_file = plan_pid_file(home, name)
    if pid_file.exists():
        try:
            pid = int(pid_file.read_text().strip())
            if pid <= 0:
                raise ValueError("not a process id")
        except ValueError:
            pid = None
        if pid is not None and pid_alive(pid):
            killed = _stop_pid(pid, wait)
            print(f"stopped plan run {name} (pid {pid})" + (" (killed)" if killed else ""))
            stopped += 1
        pid_file.unlink(missing_ok=True)
    for row in db.tasks():
        if row["plan"] == rel and row["status"] in ACTIVE and pid_alive(row["pid"]):
            stopped += _stop_task(db, row, wait) == 0
    if not stopped:
        print(f"nothing to stop: {name} has no running plan run or task")
    return 0


def cmd_stop(a) -> int:
    if a.target == "worker":
        from . import worker

        home = factory_home()
        current = worker.live_worker(home)
        path = home / worker.WORKER_FILE
        if current is None:
            path.unlink(missing_ok=True)
            print("nothing to stop: no worker is running")
            return 0
        _stop_pid(current["pid"], a.wait)
        path.unlink(missing_ok=True)
        print(f"stopped worker (pid {current['pid']})")
        return 0

    db = _db()
    row = db.task(a.target)
    if row is not None:
        return _stop_task(db, row, a.wait)
    root = repo_root()
    try:
        plan = contracts.find_plan(root, a.target)
    except contracts.ContractError as e:
        print(f"FAIL {e}", file=sys.stderr)
        return 1
    if plan is None:
        print(f"{a.target} is neither a task on the board nor a plan "
              "(a path, or a plan's file name without .md)", file=sys.stderr)
        return 1
    return _stop_plan(db, factory_home(), root, plan, a.wait)


def cmd_clean(a) -> int:
    from .pipeline import git, remove_worktree

    root = repo_root()
    home = factory_home()
    wt = home / "worktrees" / a.task_id
    if wt.exists():
        git(root, "worktree", "remove", "--force", str(wt))
        print(f"removed {wt}")
    for number in range(2, 6):
        candidate = home / "worktrees" / f"{a.task_id}.c{number}"
        if candidate.exists():
            remove_worktree(candidate, root)
            print(f"removed {candidate}")
    db = _db()
    if db.task(a.task_id) and db.task(a.task_id)["status"] in ACTIVE + ("queued",):
        db.update(a.task_id, status="failed", note="cleaned while in progress")
    return 0


def cmd_abandon(a) -> int:
    _db().update(a.task_id, status="abandoned", note=a.note)
    return 0


def cmd_requeue(a) -> int:
    """Put failed or abandoned tasks back to `queued`, so the next plan run picks them up. Running tasks,
    open PRs and merged tasks are left alone; the next run replaces any leftover worktree itself."""
    db = _db()
    rc = 0
    for tid in a.task_ids:
        row = db.task(tid)
        if row is None:
            print(f"{tid}: not on the board (run `factory sync` first)")
            rc = 1
        elif row["status"] in ACTIVE and pid_alive(row["pid"]):
            print(f"{tid}: running ({row['status']}, pid {row['pid']}); leaving it")
            rc = 1
        elif row["status"] in ("pr_open", "conflict", "ci_failed", "changes_requested", "merged"):
            print(f"{tid}: {row['status']}; nothing to requeue")
            rc = 1
        elif row["status"] == "queued":
            if observe.liveness(row):
                # Older requeues kept the dead pid. Preserve any claim made since we read it.
                with db.conn:
                    db.conn.execute("UPDATE tasks SET pid=NULL WHERE id=? AND status='queued' AND pid=?",
                                    (tid, row["pid"]))
            print(f"{tid}: already queued")
        else:
            db.update(tid, status="queued", note=None, progress=None, pid=None)
            print(f"{tid}: {row['status']} -> queued")
    return rc


def cmd_init(a) -> int:
    """Set this repository up for the factory: .factory/config.yaml, the workflow skills, a starter plan,
    the session-log directory and a section in the agent guidance. Existing files are kept unless --force."""
    from . import scaffold

    root = repo_root()
    try:
        done = scaffold.init(root, force=a.force, skills=not a.no_skills,
                             session_log=None if a.no_session_log else a.session_log, wiki=a.wiki)
    except C.ConfigError as e:
        print(f"{C.CONFIG_PATH}: {e}", file=sys.stderr)
        return 1
    for action, rel, note in done:
        print(f"{action:<6} {rel}" + (f" ({note})" if note else ""))
    print("\nnext:\n"
          "  1. review .factory/config.yaml (`factory config` prints the effective settings)\n"
          "  2. plan work with /plan-workstream (Codex: $plan-workstream), or replace the example plan\n"
          "  3. factory validate-plan && factory sync\n"
          "  4. export OPENROUTER_API_KEY=… and `factory run <plan>`")
    return 0


def cmd_prompt(a) -> int:
    """A role's or a flow step's prompt as the agents get it: the repository's override, else the shipped one."""
    from .agents import (ROLE_FILES, flow_models, load_step, prompt_source, role_model, same_model_warning,
                         step_limit, step_model, step_prompt_source)

    root = repo_root()
    cfg = C.load(root)
    try:
        flow = cfg.flow_for(None, a.flow)
    except C.ConfigError as e:
        print(e, file=sys.stderr)
        return 2
    if warn := same_model_warning(flow, flow_models(root, flow, cfg)):
        print(warn, file=sys.stderr)
    role = next((r for r, f in ROLE_FILES.items() if a.role in (r, f)), None)
    if role is not None:
        src = prompt_source(root, role)
        print(f"# {src} · model {role_model(root, role, cfg)}\n")
        print(src.read_text().rstrip())
        return 0
    step = next((s for s in flow.steps if s.name == a.role and s.kind != "gates"), None)
    if step is None:
        print(f"unknown role {a.role}; one of {', '.join(ROLE_FILES)}", file=sys.stderr)
        return 2
    src = step_prompt_source(root, step)
    meta, instructions = load_step(root, step)
    print(f"# {src} · model {step_model(root, step, cfg)} · max {step_limit(step, cfg, meta)} steps\n")
    print(src.read_text().rstrip())
    if step.kind == "review" and "VERDICT:" not in instructions:
        print(f"⚠ {step.name}'s prompt has no VERDICT: line; every review will count as CHANGES", file=sys.stderr)
    return 0


def cmd_deploy(a) -> int:
    """Provision, bootstrap, plan or destroy the devbox in this repository's settings."""
    try:
        root = repo_root()
        cfg = C.load(root)
        ipv4 = deploy.provision(cfg, cfg.home_dir(), root=root, dry_run=a.dry_run,
                                destroy=a.destroy, yes=a.yes)
        if ipv4 is not None:
            deploy.bootstrap(root, cfg, cfg.home_dir(), ipv4)
    except (C.ConfigError, deploy.DeployError) as e:
        print(e, file=sys.stderr)
        return 1
    if a.destroy:
        print(f"{cfg.deploy.name} is gone")
    elif ipv4 is not None:
        print(f"{cfg.deploy.name} is up: ssh factory@{ipv4}")
        print(f"ssh factory@{ipv4}")
        print(f"cd {root.name} && factory start --budget USD")
        print(f"ssh -L 8765:127.0.0.1:8765 factory@{ipv4}, then factory web --no-open on the box")
    return 0


def cmd_config(a) -> int:
    """The effective project settings (defaults filled in)."""
    import dataclasses

    import yaml
    root = repo_root()
    try:
        cfg = C.load(root)
    except C.ConfigError as e:
        print(f"{C.CONFIG_PATH}: {e}", file=sys.stderr)
        return 1

    def plain(v):
        if dataclasses.is_dataclass(v):
            return {k: plain(x) for k, x in dataclasses.asdict(v).items()}
        if isinstance(v, (list, tuple)):
            return [plain(x) for x in v]
        if isinstance(v, dict):
            return {k: plain(x) for k, x in v.items()}
        return v

    source = C.CONFIG_PATH if (root / C.CONFIG_PATH).is_file() else "defaults (no config file)"
    print(f"# {source}; state in {factory_home()}; GitHub: {github.describe(os.environ)}")
    print(yaml.safe_dump(plain(cfg), sort_keys=False).rstrip())
    return 0


def cmd_wiki_check(a) -> int:
    """Check wiki structure and report pages whose sources changed since verification."""
    from . import wiki

    root = repo_root()
    try:
        cfg = C.load(root)
    except C.ConfigError as e:
        print(f"{C.CONFIG_PATH}: {e}", file=sys.stderr)
        return 1
    if not cfg.wiki:
        print(f"no wiki configured; set wiki: DIR in {C.CONFIG_PATH}")
        return 2
    report = wiki.check(root, cfg, a.ref)
    for error in report.errors:
        print(f"error: {error}")
    for page, commits in report.stale.items():
        print(f"stale: {page}")
        for commit in commits:
            print(f"  {commit}")
    if not report.errors and not report.stale:
        print("wiki check: ok")
    return 1 if report.errors else 0


def cmd_wiki_ingest(a) -> int:
    from .wiki_ingest import ingest
    return ingest(repo_root(), factory_home(), a.paths, base=a.base, model=a.model, no_pr=a.no_pr,
                  limit=a.limit)


def cmd_wiki_lint(a) -> int:
    from .wiki_lint import lint
    return lint(repo_root(), factory_home(), base=a.base, model=a.model, no_pr=a.no_pr,
                max_pages=a.max_pages)


def cmd_wiki_status(a) -> int:
    from .wiki_ingest import status
    return status(repo_root(), factory_home())


def cmd_check_output(a) -> int:
    out = Path(a.log).read_text(errors="replace")
    outcome = classify(a.cmd, a.exit, out)
    print(f"{outcome}: {a.cmd} (tests run: {tests_run(out)})")
    return 0 if outcome == PASS else 1


def cmd_version(a) -> int:
    print(version.line())
    return 0


class _VersionAction(argparse.Action):
    """Compute the version only when --version is used, not while building the parser."""

    def __init__(self, option_strings, dest="==SUPPRESS==", default="==SUPPRESS==", help=None):
        super().__init__(option_strings=option_strings, dest=dest, nargs=0, default=default, help=help)

    def __call__(self, parser, namespace, values, option_string=None):
        print(version.line())
        parser.exit()


def cmd_bench_run(a) -> int:
    from .bench.run import BenchError, run_bench

    try:
        root = repo_root()
    except (subprocess.CalledProcessError, FileNotFoundError):
        print("factory bench run must be invoked in a git repository", file=sys.stderr)
        return 1
    try:
        return run_bench(root, cases_dir=a.cases, case_ids=a.case_ids, flow_names=a.flow_names,
                         models=a.models, repeat=a.repeat, max_cost=a.max_cost,
                         max_attempts=a.max_attempts, dry_run=a.dry_run, no_sandbox=a.no_sandbox,
                         parallel=a.parallel, require_solved=a.require_solved,
                         split=a.split, baseline=a.baseline, note=a.note, screen=a.screen)
    except BenchError as e:
        print(e, file=sys.stderr)
        return 1


def cmd_bench_ledger(a) -> int:
    from .bench import report as R

    try:
        entries = R.ledger_entries(factory_home(), a.fingerprint)
    except (R.ReportError, OSError) as e:
        print(e, file=sys.stderr)
        return 1
    if a.json:
        print(json.dumps(entries, indent=2))
        return 0
    if not entries:
        print("no bench runs yet")
        return 0
    for entry in entries:
        cases = ", ".join(entry.get("cases", []))
        note = f" · note: {entry['note']}" if entry.get("note") else ""
        print(f"{entry.get('id', '?')} · {entry.get('started_at', '?')} · "
              f"{entry.get('split', '?')} · {entry.get('suite', '?')} · cases: {cases}{note}")
        for variant_id, variant in entry.get("variants", {}).items():
            solved = variant.get("solved", {})
            print(f"  {variant_id} · {variant.get('fingerprint', '?')} · "
                  f"solved {float(solved.get('rate', 0.0)):.1%}")
    return 0


def cmd_bench_report(a) -> int:
    from .bench import report as R

    try:
        run_dir = R.resolve(factory_home(), a.run)
        results = R.load(run_dir)
        if a.json:
            print(json.dumps(R.report_data(run_dir.name, results, run_dir=run_dir), indent=2))
            return 0
        print(R.header(results))
        print()
        print(R.summary(results))
        swe = R.swe_rebench_summary(results, run_dir=run_dir)
        if swe:
            print()
            print(swe)
        if a.cells:
            print()
            lines = R.cell_lines(results, run_dir)
            if lines:
                print("\n".join(lines))
    except R.ReportError as e:
        print(e, file=sys.stderr)
        return 1
    return 0


def cmd_bench_export(a) -> int:
    from .bench import report as R

    try:
        run_dir = R.resolve(factory_home(), a.run)
        results = R.load(run_dir)
        count = bench_export.write_predictions(run_dir, results, Path(a.out), a.variant)
    except (R.ReportError, bench_export.ExportError) as e:
        print(e, file=sys.stderr)
        return 1
    print(f"wrote {count} SWE-bench predictions to {a.out}")
    return 0


def cmd_bench_compare(a) -> int:
    from .bench import report as R

    def side(value: str):
        run_id, separator, variant = value.partition(":")
        run_dir = R.resolve(factory_home(), run_id)
        return run_dir.name, variant if separator else None, R.load(run_dir)

    try:
        a_id, a_variant, a_results = side(a.run_a)
        b_id, b_variant, b_results = side(a.run_b)
        if a.json:
            data = R.compare_data(a_id, a_results, b_id, b_results,
                                  a_variant=a_variant, b_variant=b_variant)
        else:
            data = R.compare(a.run_a, a_results, a.run_b, b_results,
                             a_variant=a_variant, b_variant=b_variant)
    except R.ReportError as e:
        print(e, file=sys.stderr)
        return 1
    print(json.dumps(data, indent=2) if a.json else data)
    return 0


def cmd_bench_list(a) -> int:
    from .bench import report as R

    rows = []
    for run_dir in reversed(R.runs(factory_home())):
        try:
            results = R.load(run_dir)
        except R.ReportError as e:
            print(e, file=sys.stderr)
            continue
        rows.append(R.list_row(run_dir.name, results))
    print("\n".join(rows) if rows else "no bench runs yet")
    return 0


def cmd_bench_cases(a) -> int:
    from .bench import cases

    try:
        loaded = cases.load_cases([a.cases] if a.cases else None)
    except cases.CaseError as e:
        print(e, file=sys.stderr)
        return 1
    for case in loaded:
        if case.swe_rebench is not None:
            counts = (f"{len(case.swe_rebench.fail_to_pass)} fail-to-pass · "
                      f"{len(case.swe_rebench.pass_to_pass)} pass-to-pass · "
                      f"{case.swe_rebench.instance}")
        else:
            counts = (f"{len(case.hidden)} fail-to-pass · {len(case.pass_to_pass)} pass-to-pass · "
                      f"{len(case.protected)} protected")
        print(f"{case.id:<18} {case.kind:<12} {counts}  {case.title}")
    return 0


def _budget(value: str) -> float:
    try:
        budget = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a number") from None
    if budget <= 0:
        raise argparse.ArgumentTypeError("must be greater than 0")
    return budget


def cmd_bench_mine(a) -> int:
    from .bench.mine import MineError, mine_cases

    try:
        root = repo_root()
        return mine_cases(root, Path(a.out) if a.out else None,
                          task_ids=a.task_ids, since=a.since, home=factory_home())
    except (subprocess.CalledProcessError, FileNotFoundError):
        print("factory bench mine must be invoked in a git repository", file=sys.stderr)
        return 1
    except MineError as e:
        print(e, file=sys.stderr)
        return 1


def cmd_bench_prepare(a) -> int:
    from .bench.prepare import PrepareError, prepare

    try:
        return prepare(a.source, a.month, a.out, a.instances)
    except PrepareError as e:
        print(f"FAIL {e}", file=sys.stderr)
        return 1


def cmd_bench_check(a) -> int:
    from .bench import cases, check

    try:
        loaded = check.select_cases(a.cases, a.case_ids)
        results = check.check_cases(loaded, a.mutants)
    except (cases.CaseError, check.CheckError) as e:
        print(e, file=sys.stderr)
        return 1
    if a.json:
        print(json.dumps({"cases": [result.record() for result in results]}, indent=2))
    else:
        for result in results:
            print(result.line())
    return int(any(result.verdict == "broken" for result in results))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="factory", description="plan -> build -> review -> verify -> PR, per task; "
                                                         "`factory run <plan>` runs a whole plan")
    p.add_argument("--version", action=_VersionAction, help="print the factory's version and exit")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", help="set this repository up: config, skills, starter plan, session log, guidance")
    s.add_argument("--force", action="store_true", help="overwrite existing files")
    s.add_argument("--no-skills", action="store_true", help="skip workflow skills in .claude/skills and Codex links in .agents/skills")
    s.add_argument("--session-log", default="docs/sessions", metavar="DIR",
                   help="require a session log entry per task in DIR (default docs/sessions)")
    s.add_argument("--no-session-log", action="store_true", help="don't require session logs")
    s.add_argument("--wiki", metavar="DIR", help="scaffold a repository wiki in DIR and configure it")
    s.set_defaults(fn=cmd_init)

    s = sub.add_parser("prompt", help="print a role's or flow step's prompt (the repository's override, else the shipped one)")
    s.add_argument("role", help="plan | build | review | verify (or planner, builder, …), or a step of --flow")
    s.add_argument("--flow", help="the flow a step name belongs to (default: the config's `flow`)")
    s.set_defaults(fn=cmd_prompt)

    s = sub.add_parser("config", help="print the effective project settings")
    s.set_defaults(fn=cmd_config)

    s = sub.add_parser("wiki", help="check the repository wiki")
    wiki_sub = s.add_subparsers(dest="wiki_cmd", required=True)
    s = wiki_sub.add_parser("check", help="report wiki structure errors and stale pages")
    s.add_argument("--ref", default="HEAD", help="commit sources and freshness are checked against (default: HEAD)")
    s.set_defaults(fn=cmd_wiki_check)
    s = wiki_sub.add_parser("ingest", help="ingest code paths, docs, and merged tasks into the standing wiki PR")
    s.add_argument("--base", help=("base branch or commit; a SHA targets the configured trunk for the PR "
                                   "(default: the configured trunk or current branch)"))
    s.add_argument("--model", help="ingester model override")
    s.add_argument("--limit", type=int, default=10,
                   help="maximum merged tasks for an ingest with no source (default: 10)")
    s.add_argument("--no-pr", action="store_true",
                   help="commit locally from the base tip without pushing or opening a PR")
    s.add_argument("paths", nargs="*", metavar="SOURCE", help="repository paths or task:<id> sources")
    s.set_defaults(fn=cmd_wiki_ingest)
    s = wiki_sub.add_parser("lint", help="re-check wiki errors and stale pages in the standing wiki PR")
    s.add_argument("--base", help=("base branch or commit; a SHA targets the configured trunk for the PR "
                                   "(default: the configured trunk or current branch)"))
    s.add_argument("--model", help="linter model override")
    s.add_argument("--no-pr", action="store_true",
                   help="commit locally from the base tip without pushing or opening a PR")
    s.add_argument("--max-pages", type=int, default=15,
                   help="maximum stale pages per lint, stalest first (default: 15)")
    s.set_defaults(fn=cmd_wiki_lint)
    s = wiki_sub.add_parser("status", help="show the standing PR, pending tasks, stale pages, and recent runs")
    s.set_defaults(fn=cmd_wiki_status)

    s = sub.add_parser("deploy", help="provision the configured Hetzner devbox")
    action = s.add_mutually_exclusive_group()
    action.add_argument("--dry-run", action="store_true", help="show the engine plan without applying it")
    action.add_argument("--destroy", action="store_true", help="delete the devbox and everything on it")
    s.add_argument("--yes", action="store_true", help="confirm --destroy")
    s.set_defaults(fn=cmd_deploy)

    s = sub.add_parser("validate-plan", help="validate task contracts (never edits the plan)")
    s.add_argument("plans", nargs="*")
    s.set_defaults(fn=cmd_validate_plan)

    s = sub.add_parser("run", help="run every task of a plan (one PR each) or a single task")
    s.add_argument("target", help="a plan (path, or file name without .md) or a task id")
    s.add_argument("--parallel", type=int, default=3, help="plan run: max tasks running at once")
    s.add_argument("--network-for", help="plan run: comma list of task ids that get --network")
    s.add_argument("--max-cost", type=float,
                   help="abort a task's run once it has spent this many USD (earlier runs don't count)")
    s.add_argument("--base", help="base branch for the worktree and PR (default: trunk, else current branch)")
    s.add_argument("--model", help="override every role's model, e.g. openrouter:z-ai/glm-5.3")
    s.add_argument("--max-attempts", type=int, default=3, help="max build attempts (review/gate loops)")
    s.add_argument("--network", action="store_true", help="allow network inside the sandbox")
    s.add_argument("--no-sandbox", action="store_true", help="run commands without bubblewrap (unsafe)")
    s.add_argument("--no-pr", action="store_true", help="stop after gates pass; do not push or open a PR")
    s.add_argument("--skip-gates", default="", help="comma list, e.g. e2e_tests (recorded in the PR body)")
    s.add_argument("--full-e2e", action="store_true", help="run the whole e2e suite (e2e.run_all)")
    s.add_argument("--force", action="store_true", help="run despite its status or dependencies without PRs")
    s.add_argument("--quiet", action="store_true", help="log to file only (no terminal echo)")
    s.add_argument("--notify", action="store_true", help="desktop notification (notify-send) when the run ends")
    s.add_argument("--flow", help="the agent flow to run (a key of `flows`; default: the config's `flow`)")
    s.set_defaults(fn=cmd_run)

    s = sub.add_parser("start", help="keep every selected plan moving as a foreground board worker")
    s.add_argument("--budget", type=_budget, required=True, metavar="USD",
                   help="required total spend per UTC day, in USD (greater than 0)")
    s.add_argument("--plan", action="append", default=[], metavar="NAME",
                   help="only this plan (a plan's file name without .md); repeatable")
    s.add_argument("--parallel", type=int, default=3, metavar="N", help="max task runs at once (default: 3)")
    s.add_argument("--poll", type=float, default=120, metavar="SECONDS",
                   help="seconds between contract syncs and GitHub refreshes (default: 120)")
    s.add_argument("--until-idle", action="store_true", help="exit 0 once nothing runs or can start")
    s.add_argument("--base", help="base branch for the worktree and PR (default: trunk, else current branch)")
    s.add_argument("--flow", help="the agent flow to run (a key of `flows`; default: each plan's flow)")
    s.add_argument("--model", help="override every role's model, e.g. openrouter:z-ai/glm-5.3")
    s.add_argument("--max-cost", type=float,
                   help="abort a task's run once it has spent this many USD (earlier runs don't count)")
    s.add_argument("--max-attempts", type=int, default=3, help="max build attempts (review/gate loops)")
    s.add_argument("--network", action="store_true", help="allow network inside every task's sandbox")
    s.add_argument("--network-for", help="comma list of task ids that get --network")
    s.add_argument("--skip-gates", default="", help="comma list, e.g. e2e_tests (recorded in the PR body)")
    s.add_argument("--no-sandbox", action="store_true", help="run commands without bubblewrap (unsafe)")
    s.set_defaults(fn=cmd_start, no_pr=False, full_e2e=False, notify=False)

    s = sub.add_parser("bench", help="evaluate agent flows and models on fixture cases")
    bench_sub = s.add_subparsers(dest="bench_cmd", required=True)
    s = bench_sub.add_parser("mine", help="turn this board's merged tasks into checked replay cases")
    s.add_argument("out", nargs="?", metavar="OUT",
                   help="suite directory (default: $FACTORY_HOME/bench/suites/NAME)")
    s.add_argument("--task", dest="task_ids", action="append", metavar="ID",
                   help="merged task to mine (repeatable; default: every merged task)")
    s.add_argument("--since", metavar="DATE", help="only tasks merged on or after DATE (YYYY-MM-DD)")
    s.set_defaults(fn=cmd_bench_mine)

    s = bench_sub.add_parser("prepare", help="build checked SWE-rebench cases from local leaderboard rows")
    s.add_argument("--source", required=True, metavar="FILE", help="leaderboard JSONL or JSON list")
    s.add_argument("--month", required=True, metavar="YYYY-MM")
    s.add_argument("--out", required=True, metavar="DIR")
    s.add_argument("--instances", action="append", default=[], metavar="ID",
                   help="prepare exactly this instance id; repeatable")
    s.set_defaults(fn=cmd_bench_prepare)

    s = bench_sub.add_parser("run", help="run every selected case under every variant")
    s.add_argument("--case", dest="case_ids", action="append", metavar="ID",
                   help="case to run (repeatable; default: every case)")
    s.add_argument("--cases", metavar="DIR", help="load cases from DIR instead of the shipped suite")
    s.add_argument("--split", choices=("dev", "holdout", "all"), default="all",
                   help="select this suite split (default: all)")
    s.add_argument("--baseline", metavar="RUN", help="reuse unchanged cells from this bench run")
    s.add_argument("--flow", dest="flow_names", action="append", metavar="NAME",
                   help="flow to run (repeatable; default: the config's flow)")
    s.add_argument("--model", dest="models", action="append", metavar="SPEC",
                   help="override every agent step's model (repeatable)")
    s.add_argument("--repeat", type=int, default=1, metavar="N", help="repeat each variant and case N times")
    s.add_argument("--max-cost", type=float, metavar="USD", help="required total budget in USD")
    s.add_argument("--max-attempts", type=int, default=3, metavar="N", help="max build attempts per cell")
    s.add_argument("--parallel", type=int, default=1, metavar="N",
                   help="max cells running at once, each a child process (default 1: sequential)")
    s.add_argument("--note", default="", metavar="TEXT", help="record TEXT with this run in the bench ledger")
    s.add_argument("--screen", type=int, metavar="N", help="screen the split down to its N most informative cases")
    s.add_argument("--dry-run", action="store_true", help="print variants, keys and cells without running anything")
    s.add_argument("--no-sandbox", action="store_true", help="run commands without bubblewrap (unsafe)")
    s.add_argument("--require-solved", action="store_true", help="fail unless every cell solves its case")
    s.set_defaults(fn=cmd_bench_run)

    s = bench_sub.add_parser("export", help="export a run as SWE-bench prediction JSONL")
    s.add_argument("run", metavar="RUN")
    s.add_argument("--out", required=True, metavar="FILE", help="prediction JSONL file to write")
    s.add_argument("--variant", metavar="ID", help="variant to export (required for multi-variant runs)")
    s.set_defaults(fn=cmd_bench_export)

    s = bench_sub.add_parser("ledger", help="list recorded bench runs, newest first")
    s.add_argument("--json", action="store_true", help="print ledger entries as a JSON array")
    s.add_argument("--fingerprint", metavar="F", help="list runs containing this variant fingerprint")
    s.set_defaults(fn=cmd_bench_ledger)

    s = bench_sub.add_parser("report", help="one run's scores per variant and case (default: the newest run)")
    s.add_argument("run", nargs="?", metavar="RUN")
    s.add_argument("--cells", action="store_true", help="list every cell and its directory")
    s.add_argument("--json", action="store_true", help="print statistics and comparisons as JSON")
    s.set_defaults(fn=cmd_bench_report)

    s = bench_sub.add_parser("compare", help="compare two runs' scores and setups")
    s.add_argument("run_a", metavar="RUN_A")
    s.add_argument("run_b", metavar="RUN_B")
    s.add_argument("--json", action="store_true", help="print statistics and comparisons as JSON")
    s.set_defaults(fn=cmd_bench_compare)

    s = bench_sub.add_parser("list", help="list past runs, newest first")
    s.set_defaults(fn=cmd_bench_list)

    s = bench_sub.add_parser("cases", help="list the available bench cases")
    s.add_argument("--cases", metavar="DIR", help="load cases from DIR instead of the shipped suite")
    s.set_defaults(fn=cmd_bench_cases)

    s = bench_sub.add_parser("check", help="prove cases sound and measure their hidden tests with mutants")
    s.add_argument("case_ids", nargs="*", metavar="CASE", help="case to check (default: every case)")
    s.add_argument("--cases", metavar="DIR", help="load cases from DIR instead of the shipped suite")
    s.add_argument("--mutants", type=int, default=20, metavar="N",
                   help="maximum mutants per case (default: 20)")
    s.add_argument("--json", action="store_true", help="print one JSON object containing every case verdict")
    s.set_defaults(fn=cmd_bench_check)

    s = sub.add_parser("stop", help="stop a running task, or a plan run and every task it started")
    s.add_argument("target", help="a task on the board, or a plan (path, or file name without .md)")
    s.add_argument("--wait", type=float, default=10.0, metavar="SECONDS",
                   help="seconds to wait for each process before SIGKILL (default: 10)")
    s.set_defaults(fn=cmd_stop)

    s = sub.add_parser("say", help="send a message to a running task's agent")
    s.add_argument("task_id", metavar="TASK")
    s.add_argument("message", nargs="+", metavar="MESSAGE", help="the message, or - to read it from stdin")
    s.set_defaults(fn=cmd_say)

    s = sub.add_parser("top", help="live dashboard: plans with their task counters, running tasks, recent events")
    s.add_argument("plan", nargs="?", help="only this plan (name or path)")
    s.add_argument("--interval", type=float, default=2.0)
    s.add_argument("--events", type=int, default=12, help="recent log lines to show (0 = none)")
    s.add_argument("--once", action="store_true", help="print one frame and exit")
    s.set_defaults(fn=cmd_top)

    s = sub.add_parser("web", help="serve the live board on this machine and open it in a browser")
    s.add_argument("--port", type=int, default=None, metavar="N", help="loopback port (default: 8765, or a free port)")
    s.add_argument("--no-open", action="store_true", help="don't open the board in a browser")
    s.set_defaults(fn=cmd_web)

    s = sub.add_parser("trace", help="per-step timing, context size, tokens, cost and tool calls of an agent loop")
    s.add_argument("task_id")
    s.add_argument("--role", choices=ROLES)
    s.add_argument("--attempt", type=int)
    s.add_argument("--step", help="only runs of this flow step")
    s.add_argument("--all", action="store_true", help="every matching run, not just the latest")
    s.set_defaults(fn=cmd_trace)

    s = sub.add_parser("thoughts", help="one task's saved model thoughts, in run and reply order")
    s.add_argument("task_id")
    s.add_argument("--role", choices=ROLES)
    s.add_argument("--attempt", type=int)
    s.add_argument("--step", help="only runs of this flow step")
    s.add_argument("-f", "--follow", action="store_true", help="keep printing replies until the task ends")
    s.set_defaults(fn=cmd_thoughts)

    s = sub.add_parser("transcript", help="full agent transcript (every message, tool call and result)")
    s.add_argument("task_id")
    s.add_argument("--run-id", type=int, help="select this exact run of the task")
    s.add_argument("--role", choices=ROLES)
    s.add_argument("--attempt", type=int)
    s.add_argument("--step", help="only runs of this flow step")
    s.add_argument("--all", action="store_true", help="every matching run, not just the latest")
    s.add_argument("--full", action="store_true", help="do not truncate long messages / tool output")
    s.set_defaults(fn=cmd_transcript)

    s = sub.add_parser("sync", help="load every contract from the plans into the db (status kept)")
    s.set_defaults(fn=cmd_sync)

    s = sub.add_parser("logs", help="a task's live log, or every task's merged (--all)")
    s.add_argument("task_id", nargs="?")
    s.add_argument("--all", action="store_true", help="merge every task's log, prefixed with the task id")
    s.add_argument("-f", "--follow", action="store_true", help="keep printing until the run ends")
    s.add_argument("-n", "--lines", type=int, default=0, help="only the last N lines first")
    s.set_defaults(fn=cmd_logs)

    s = sub.add_parser("land", help="review and merge ready factory PRs onto the configured trunk")
    s.add_argument("--dry-run", action="store_true", help="report readiness without changing the board or GitHub")
    s.add_argument("--plan", action="append", default=[], metavar="NAME",
                   help="only this plan (a plan's file name without .md); repeatable")
    s.add_argument("--watch", action="store_true", help="repeat the pass until SIGTERM or Ctrl-C")
    s.add_argument("--poll", type=float, default=None, metavar="SECONDS",
                   help="seconds between --watch passes (default: 120)")
    s.add_argument("--model", default=None, help="override the lander's model")
    s.add_argument("--no-sandbox", action="store_true")
    s.set_defaults(fn=cmd_land)

    s = sub.add_parser("tag-gate", help="build, land and score the notes project in a disposable directory")
    s.add_argument("--max-cost", type=float, default=10.0, metavar="USD",
                   help="total board spend cap (default: 10)")
    s.add_argument("--out", metavar="DIR",
                   help="run directory (default: FACTORY_HOME/tag-gate/<UTC timestamp>)")
    s.add_argument("--model", metavar="SPEC", help="override every factory role's model")
    s.add_argument("--timeout", type=float, default=90.0, metavar="MINUTES",
                   help="whole-gate timeout (default: 90)")
    s.add_argument("--dry-run", action="store_true",
                   help="materialize and validate the project, list the run, but call no model")
    s.add_argument("--no-sandbox", action="store_true", help="run factory and check commands without bubblewrap")
    s.set_defaults(fn=cmd_tag_gate)

    s = sub.add_parser("promote", help="open or update the PR from the land trunk to the release branch")
    s.add_argument("--dry-run", action="store_true", help="print the PR title and body without changing GitHub")
    s.add_argument("--no-review", action="store_true", help="write the PR without running a release review")
    s.add_argument("--model", default=None, metavar="SPEC", help="override the releaser's model")
    s.add_argument("--show", action="store_true", help="print the newest release review in full")
    s.set_defaults(fn=cmd_promote)

    s = sub.add_parser("status", help="task board, grouped by plan")
    s.add_argument("plan", nargs="?", help="only this plan (name or path)")
    s.add_argument("--refresh", action="store_true",
                   help="pick up merged/closed PRs and PRs opened elsewhere from GitHub, move stacked PRs "
                        "whose dependencies merged, and mark PRs that conflict or fail CI")
    s.add_argument("-v", "--verbose", action="store_true", help="list every plan and task, including finished ones")
    s.add_argument("--no-color", action="store_true", help="disable colours and hyperlinks")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_status)

    s = sub.add_parser("show", help="a task's runs and reports")
    s.add_argument("task_id")
    s.add_argument("--role", choices=("plan", "build", "resolve", "ci", "human_review", "review", "security", "verify",
                                      "pr", "merge", "land"))
    s.add_argument("--step", help="only runs of this flow step")
    s.set_defaults(fn=cmd_show)

    s = sub.add_parser("stats", help="how the factory is doing over a window: outcomes, attempts, cost per PR, "
                                     "gate failures, reworks, per-step runs")
    s.add_argument("--since", metavar="DATE")
    s.add_argument("--until", metavar="DATE")
    s.add_argument("--plan", metavar="PLAN")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_stats)

    s = sub.add_parser("gates", help="run the deterministic gates for a ref (no agents)")
    s.add_argument("task_id")
    s.add_argument("--ref", default="HEAD")
    s.add_argument("--base", help="default: the PR a stacked task is built on, else trunk or main")
    s.add_argument("--skip", default="")
    s.add_argument("--full-e2e", action="store_true")
    s.add_argument("--no-sandbox", action="store_true")
    s.set_defaults(fn=cmd_gates)

    s = sub.add_parser("clean", help="remove a task's worktree")
    s.add_argument("task_id")
    s.set_defaults(fn=cmd_clean)

    s = sub.add_parser("abandon", help="mark a task abandoned")
    s.add_argument("task_id")
    s.add_argument("--note", default="")
    s.set_defaults(fn=cmd_abandon)

    s = sub.add_parser("requeue", help="put failed or abandoned tasks back to queued for the next plan run")
    s.add_argument("task_ids", nargs="+", metavar="TASK")
    s.set_defaults(fn=cmd_requeue)

    s = sub.add_parser("check-output", help="classify a test log; zero tests is not a pass")
    s.add_argument("--cmd", required=True)
    s.add_argument("--exit", type=int, required=True)
    s.add_argument("log")
    s.set_defaults(fn=cmd_check_output)

    s = sub.add_parser("version", help="print the factory's version (plus its checkout's git describe when installed editable)")
    s.set_defaults(fn=cmd_version)

    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
