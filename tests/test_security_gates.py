"""The `security:` config, the `secrets` gate (security-review-t02) and the `guarded_paths`
gate (security-review-t03).

Every sample credential below is assembled at runtime, so no file in this repository — this
one included — holds a string a SECRET_PATTERNS regex matches. That is what
test_no_tracked_file_holds_a_literal_secret enforces: the task that adds the gate would pass
the gate itself.

guarded_paths fails a candidate that changes a guarded path — CI, the factory's own config
and prompt overrides, the skills that steer later agent sessions, the guidance files, the
lockfiles, and whatever `security.guarded_paths` adds — unless the task's contract names the
path in its goal, a spec_ref or an acceptance criterion. Naming it there is the human's
authorization: non_goals and verification commands never count, because they name a path to
forbid it or to run it, never to change it.
"""

import re
import shutil
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from factory import config as C
from factory import gates as G
from factory import security as S
from factory.cli import main
from factory.contracts import parse_plan
from factory.globs import matches_any
from factory.sandbox import Unsandboxed
from conftest import DEMO_CONFIG, git

E2E = "#[test]\nfn greeting_e2e() {\n    assert!(true);\n}\n"
SKIP = ("unit_tests", "e2e_tests")            # the toy repo has no Cargo workspace
CLI_SKIP = "unit_tests,e2e_tests"
SANDBOX = [] if shutil.which("bwrap") else ["--no-sandbox"]
GOOD = {"src/greet.txt": "hello\n", "crates/e2e/tests/greet.rs": E2E, "docs/sessions/2026-10-09.md": "## log\n"}

# One sample per credential shape the plan names, built at runtime (never written out).
PRIVATE_KEY = "-----BEGIN " + "OPENSSH" + " PRIVATE KEY-----"
AWS_KEY = "AKIA" + "A" * 16
AWS_TEMPORARY_KEY = "ASIA" + "A" * 16
GITHUB_TOKEN = "ghp_" + "a" * 36
GITHUB_FINE_GRAINED_PAT = "github_pat_" + "a" * 40
ANTHROPIC_KEY = "sk-ant-" + "a" * 40
OPENAI_KEY = "sk-" + "a" * 40
OPENAI_PROJECT_KEY = "sk-proj-" + "a" * 40
OPENROUTER_KEY = "sk-or-v1-" + "0" * 64
SLACK_TOKEN = "xoxb-" + "a" * 30
GOOGLE_KEY = "AIza" + "a" * 35

SAMPLES = (
    ("private-key", PRIVATE_KEY),
    ("aws-access-key-id", AWS_KEY),
    ("aws-access-key-id", AWS_TEMPORARY_KEY),
    ("github-token", GITHUB_TOKEN),
    ("github-token", GITHUB_FINE_GRAINED_PAT),
    ("anthropic-key", ANTHROPIC_KEY),
    ("openai-key", OPENAI_KEY),
    ("openai-key", OPENAI_PROJECT_KEY),
    ("openrouter-key", OPENROUTER_KEY),
    ("slack-token", SLACK_TOKEN),
    ("google-api-key", GOOGLE_KEY),
)

# A unified diff as git writes it: an added line inside context (new-file line 2), a hunk that
# starts past line 1, a credential on a context line and one on a removed line (neither is a line
# this change added), and a binary file, which contributes no added lines at all.
PATCH = "\n".join([
    "diff --git a/src/greet.txt b/src/greet.txt",
    "index 1111111..2222222 100644",
    "--- a/src/greet.txt",
    "+++ b/src/greet.txt",
    "@@ -1,2 +1,3 @@",
    " hello",
    "+" + SLACK_TOKEN,
    " world",
    "diff --git a/src/creds.py b/src/creds.py",
    "index 3333333..4444444 100644",
    "--- a/src/creds.py",
    "+++ b/src/creds.py",
    "@@ -2,2 +2,3 @@",
    " token = " + AWS_KEY,          # a context line: the change didn't add it
    "-" + GITHUB_TOKEN,             # a removed line: the change didn't add it
    "+x = 1",
    "+" + GOOGLE_KEY,
    "diff --git a/src/blob.bin b/src/blob.bin",
    "index 5555555..6666666 100644",
    "Binary files a/src/blob.bin and b/src/blob.bin differ",
    "",
])


def _task(repo):
    return parse_plan(repo / "docs/plans/demo/demo.md", repo)[0]


def _commit(repo, files):
    base = git(repo, "rev-parse", "HEAD")
    for path, text in files.items():
        p = repo / path
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(text, bytes):
            p.write_bytes(text)
        else:
            p.write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "change")
    return base, git(repo, "rev-parse", "HEAD")


def _by_name(gs):
    return {g.name: g for g in gs}


def _sec(repo, **security):
    """The demo config with `security:` on; called with no keyword it is `security: {}`."""
    raw = yaml.safe_load((repo / ".factory/config.yaml").read_text())
    return C.parse({**raw, "security": security})


def test_security_config_parses_and_rejects_unknown_keys(repo, monkeypatch, capsys):
    # `security` is unset by default; any mapping turns it on, `security: {}` with the defaults
    assert C.parse({}).security is None
    empty = C.parse({"security": {}}).security
    assert empty is not None
    assert empty.guarded_paths == () and empty.allow_secrets == () and empty.threat_model is None
    full = C.parse({"security": {"guarded_paths": ["deploy/**"],
                                 "allow_secrets": ["tests/fixtures/keys/**"],
                                 "threat_model": "docs/security.md"}}).security
    assert full.guarded_paths == ("deploy/**",) and full.allow_secrets == ("tests/fixtures/keys/**",)
    assert full.threat_model == "docs/security.md"

    # an unknown key, or a value of the wrong type, is refused naming the key
    for bad, key in [
        ({"security": {"secrets": []}}, "secrets"),
        ({"security": {"guarded_paths": [1]}}, "guarded_paths"),
        ({"security": {"allow_secrets": 17}}, "allow_secrets"),
        ({"security": {"threat_model": ["docs/security.md"]}}, "threat_model"),
        ({"security": "strict"}, "security"),
    ]:
        with pytest.raises(C.ConfigError, match=key):
            C.parse(bad)

    # `factory config` prints it
    (repo / ".factory/config.yaml").write_text(
        DEMO_CONFIG + "security:\n  guarded_paths: [deploy/**]\n"
                      "  allow_secrets: [tests/fixtures/keys/**]\n  threat_model: docs/security.md\n")
    monkeypatch.chdir(repo)
    assert main(["config"]) == 0
    out = capsys.readouterr().out
    assert "security:" in out and "guarded_paths:" in out and "deploy/**" in out
    assert "allow_secrets:" in out and "tests/fixtures/keys/**" in out
    assert "threat_model: docs/security.md" in out


def test_secrets_gate_fails_on_an_added_key_and_does_not_repeat_it(repo, home, monkeypatch, capsys):
    task = _task(repo)
    cfg = _sec(repo)

    # SECRET_PATTERNS: a tuple of (name, compiled regex) pairs covering every provider shape
    assert isinstance(S.SECRET_PATTERNS, tuple)
    assert all(isinstance(p, re.Pattern) for _, p in S.SECRET_PATTERNS)
    named = {n for n, _ in S.SECRET_PATTERNS}
    assert {"private-key", "aws-access-key-id", "github-token", "anthropic-key", "openai-key",
            "openrouter-key", "slack-token", "google-api-key"} <= named

    # the gate sits directly after plan_untouched and passes on a change without credentials
    # (security-review-t03 adds guarded_paths directly after secrets)
    base, sha = _commit(repo, GOOD)
    gs = G.run_gates(task, repo, base, sha, Unsandboxed(repo), cfg, skip=SKIP)
    assert [g.name for g in gs] == ["clean", "diff", "conflict_markers", "plan_untouched", "secrets",
                                    "guarded_paths", "session_log", "e2e_written", "verification",
                                    "unit_tests", "e2e_tests"]
    assert G.passed(gs) and _by_name(gs)["secrets"].ok is True

    # … and directly after acceptance_untouched when that gate is present
    base = git(repo, "rev-parse", "HEAD")
    _, test_sha = _commit(repo, {"tests/test_greet.py": "first\n"})
    _, sha = _commit(repo, {"tests/test_greet.py": "first\nsecond\n", "crates/e2e/tests/acc.rs": E2E,
                            "docs/sessions/2026-10-10.md": "## log\n"})
    gs = G.run_gates(task, repo, base, sha, Unsandboxed(repo), cfg, skip=SKIP,
                     test_commit=test_sha, test_files=("tests/test_greet.py",),
                     test_red=("python3 -m unittest tests.test_greet",))
    names = [g.name for g in gs]
    assert names[names.index("acceptance_untouched") + 1] == "secrets"
    assert _by_name(gs)["acceptance_untouched"].ok is True and _by_name(gs)["secrets"].ok is True

    # every provider's shape, added on line 2 of a new file, fails the gate; the detail says
    # where and which pattern, never what it matched
    for i, (name, key) in enumerate(SAMPLES):
        files = {**GOOD, "src/creds.py": "header = 1\n" + key + "\n",
                 f"crates/e2e/tests/sample{i}.rs": E2E, f"docs/sessions/2026-10-{11 + i}.md": "## log\n"}
        base, sha = _commit(repo, files)
        gs = G.run_gates(task, repo, base, sha, Unsandboxed(repo), cfg, skip=SKIP)
        secrets = _by_name(gs)["secrets"]
        assert secrets.ok is False, (name, G.table(gs))
        assert f"src/creds.py:2 {name}" in secrets.detail
        assert key not in secrets.detail
        assert "remove the credential and read it from the environment" in secrets.detail
        assert [g.name for g in gs if g.ok is False] == ["secrets"], G.table(gs)

    # at most 20 matches are listed; the rest are only counted
    many = "\n".join(["x = 1"] * 99 + [AWS_KEY] * 24) + "\n"      # 24 matches, on lines 100..123
    base, sha = _commit(repo, {**GOOD, "src/many.py": many, "crates/e2e/tests/many.rs": E2E,
                               "docs/sessions/2026-10-30.md": "## log\n"})
    secrets = _by_name(G.run_gates(task, repo, base, sha, Unsandboxed(repo), cfg, skip=SKIP))["secrets"]
    assert secrets.ok is False
    assert all(f"src/many.py:{n} aws-access-key-id" in secrets.detail for n in range(100, 120))
    assert "src/many.py:120 aws-access-key-id" not in secrets.detail
    assert re.search(r"(?<!\d)4(?!\d)", secrets.detail), secrets.detail    # the 4 matches past 20
    assert AWS_KEY not in secrets.detail

    # `factory gates TASK --ref REF` runs the secrets gate too, from the config on disk
    (repo / ".factory/config.yaml").write_text(DEMO_CONFIG + "security: {}\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "turn on the secrets gate")
    git(repo, "checkout", "-q", "-b", "cand")
    (repo / "src/creds.py").write_text(AWS_KEY + "\n")
    (repo / "crates/e2e/tests/cli.rs").write_text(E2E.replace("greeting_e2e", "cli_e2e"))
    (repo / "docs/sessions/2026-10-31.md").write_text("## demo-t01\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "a credential")
    monkeypatch.chdir(repo)
    assert main(["gates", "demo-t01", "--ref", "HEAD", "--skip", CLI_SKIP, *SANDBOX]) == 1
    out = capsys.readouterr().out
    assert out.count("| FAIL |") == 1 and "| secrets | FAIL |" in out
    assert "src/creds.py:1 aws-access-key-id" in out
    assert "remove the credential and read it from the environment" in out
    assert AWS_KEY not in out


def test_secrets_gate_reports_the_new_files_line_numbers(repo):
    # the scan reports (path, line, pattern) for added lines only, numbered in the new file
    found = S.secret_lines(PATCH)
    assert set(found) == {("src/greet.txt", 2, "slack-token"), ("src/creds.py", 4, "google-api-key")}

    task = _task(repo)
    # a credential already in the base stays a context line: only the added line is reported,
    # at its line in the new file (not the hunk's start)
    _commit(repo, {"src/creds.txt": "one\n" + AWS_KEY + "\nthree\nfour\nfive\n"})
    base, sha = _commit(repo, {**GOOD, "src/creds.txt":
                               "one\n" + AWS_KEY + "\nthree\nfour\nfive\nsix\nseven\n" + GITHUB_TOKEN + "\n"})
    gs = G.run_gates(task, repo, base, sha, Unsandboxed(repo), _sec(repo), skip=SKIP)
    secrets = _by_name(gs)["secrets"]
    assert secrets.ok is False, G.table(gs)
    assert "src/creds.txt:8 github-token" in secrets.detail
    assert "src/creds.txt:2" not in secrets.detail          # the context line is not scanned
    assert [g.name for g in gs if g.ok is False] == ["secrets"], G.table(gs)
    assert GITHUB_TOKEN not in secrets.detail and AWS_KEY not in secrets.detail

    # a binary file is skipped: git shows no added lines for it, so no credential is reported
    base, sha = _commit(repo, {**GOOD, "src/creds.bin": b"\x00" + AWS_KEY.encode() + b"\x00",
                               "crates/e2e/tests/bin.rs": E2E, "docs/sessions/2026-10-10.md": "## log\n"})
    gs = G.run_gates(task, repo, base, sha, Unsandboxed(repo), _sec(repo), skip=SKIP)
    assert _by_name(gs)["secrets"].ok is True, G.table(gs)
    assert G.passed(gs), G.table(gs)


def test_allow_secrets_paths_are_counted_not_failed(repo):
    task = _task(repo)
    cfg = _sec(repo, allow_secrets=["tests/fixtures/keys/**"])

    # a match inside an allowed path is counted in the detail but does not fail the gate
    base, sha = _commit(repo, {**GOOD, "tests/fixtures/keys/demo.py": "key = " + GITHUB_TOKEN + "\n"})
    gs = G.run_gates(task, repo, base, sha, Unsandboxed(repo), cfg, skip=SKIP)
    secrets = _by_name(gs)["secrets"]
    assert secrets.ok is True, G.table(gs)
    assert "tests/fixtures/keys/demo.py:1 github-token" in secrets.detail
    assert GITHUB_TOKEN not in secrets.detail
    assert G.passed(gs), G.table(gs)

    # a match outside the allowed paths still fails, and both matches are listed
    base, sha = _commit(repo, {**GOOD, "tests/fixtures/keys/demo.py": "x = 1\n" + SLACK_TOKEN + "\n",
                               "src/creds.py": AWS_KEY + "\n", "crates/e2e/tests/allow.rs": E2E,
                               "docs/sessions/2026-10-10.md": "## log\n"})
    gs = G.run_gates(task, repo, base, sha, Unsandboxed(repo), cfg, skip=SKIP)
    secrets = _by_name(gs)["secrets"]
    assert secrets.ok is False, G.table(gs)
    assert "src/creds.py:1 aws-access-key-id" in secrets.detail
    assert "tests/fixtures/keys/demo.py:2 slack-token" in secrets.detail
    assert "remove the credential and read it from the environment" in secrets.detail


def test_without_security_there_is_no_secrets_gate(repo):
    cfg = C.load(repo)
    assert cfg.security is None
    base, sha = _commit(repo, {**GOOD, "src/creds.py": AWS_KEY + "\n"})
    gs = G.run_gates(_task(repo), repo, base, sha, Unsandboxed(repo), cfg, skip=SKIP)
    # today's gates, in today's order — and the credential-shaped line flags nothing
    assert [g.name for g in gs] == ["clean", "diff", "conflict_markers", "plan_untouched",
                                    "session_log", "e2e_written", "verification", "unit_tests", "e2e_tests"]
    assert "secrets" not in _by_name(gs)
    assert G.passed(gs), G.table(gs)


def test_no_tracked_file_holds_a_literal_secret():
    """SECRET_PATTERNS over every file this repository tracks: nothing may match, or this repo
    could not turn its own gate on. The message names the place and the pattern, never the
    string it matched."""
    root = Path(__file__).resolve().parent.parent
    tracked = git(root, "ls-files").split()
    assert tracked
    dirty = []
    for rel in set(tracked) | {"tests/test_security_gates.py"}:
        p = root / rel
        if not p.is_file():
            continue                                  # a submodule's gitlink, for instance
        data = p.read_bytes()
        if b"\0" in data:
            continue                                  # binary files are not scanned
        for lineno, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
            dirty += [f"{rel}:{lineno} {name}" for name, pattern in S.SECRET_PATTERNS
                      if pattern.search(line)]
    assert not dirty, "tracked files hold credential-shaped strings: " + "; ".join(dirty[:20])


# --- the guarded_paths gate (security-review-t03) --------------------------------------------


def _guard(path: str, cfg: C.Config) -> str:
    """The first guarded glob `path` matches — the one the gate's detail should pair with it."""
    return next(g for g in S.guarded_globs(cfg) if matches_any(path, [g]))


def test_guarded_globs_are_the_defaults_guidance_lockfiles_and_config():
    # GUARDED: the shipped defaults, exactly as the plan lists them
    assert tuple(S.GUARDED) == (".github/**", ".gitlab-ci.yml", ".factory/**", ".claude/**", ".agents/**")

    # guarded_globs: those defaults, then each guidance file, then each lockfiles name at any
    # depth, then the globs security.guarded_paths adds — every one a factory/globs.py glob
    cfg = C.parse({"security": {}})
    globs = list(S.guarded_globs(cfg))
    assert globs[:len(S.GUARDED)] == list(S.GUARDED)
    assert cfg.guidance == ("AGENTS.md", "CLAUDE.md")
    assert globs[len(S.GUARDED):len(S.GUARDED) + len(cfg.guidance)] == ["AGENTS.md", "CLAUDE.md"]
    lock = globs[len(S.GUARDED) + len(cfg.guidance):]         # `security: {}` adds no globs
    for name in cfg.lockfiles:
        assert matches_any(name, lock) and matches_any(f"crates/demo/{name}", lock), name
    assert not matches_any("crates/demo/Cargo.toml", lock)
    for path in (".github/workflows/ci.yml", ".gitlab-ci.yml", ".factory/config.yaml",
                 ".claude/skills/demo/SKILL.md", ".agents/skills/demo/SKILL.md",
                 "AGENTS.md", "CLAUDE.md", "Cargo.lock", "crates/demo/uv.lock"):
        assert matches_any(path, globs), path                 # every guarded family, root and below
    for path in ("src/greet.txt", "docs/plans/demo/demo.md", "github/workflows/ci.yml"):
        assert not matches_any(path, globs), path

    # a configured project: its guidance and its lockfiles follow the defaults, and the globs
    # `security.guarded_paths` names come last, in config order
    cfg = C.parse({"guidance": ["CONTRIBUTING.md", "AGENTS.md"],
                   "lockfiles": ["Cargo.lock", "pnpm-lock.yaml"],
                   "security": {"guarded_paths": ["deploy/**", "infra/secrets.env"]}})
    globs = list(S.guarded_globs(cfg))
    assert globs[:len(S.GUARDED)] == list(S.GUARDED)
    assert globs[len(S.GUARDED):len(S.GUARDED) + 2] == ["CONTRIBUTING.md", "AGENTS.md"]
    assert globs[-2:] == ["deploy/**", "infra/secrets.env"]
    lock = globs[len(S.GUARDED) + 2:-2]
    assert lock and matches_any("pnpm-lock.yaml", lock) and matches_any("web/pnpm-lock.yaml", lock)
    assert not matches_any("src/lib.rs", lock)
    assert matches_any("deploy/prod.yaml", globs) and matches_any("infra/secrets.env", globs)


def test_an_unnamed_guarded_change_fails_the_gate(repo):
    task = _task(repo)                  # the demo contract names no guarded path anywhere
    cfg = _sec(repo, guarded_paths=["deploy/**"])

    # a change that touches nothing guarded passes and says so; the gate sits directly after
    # secrets, in the order the plan sets out
    base, sha = _commit(repo, GOOD)
    gs = G.run_gates(task, repo, base, sha, Unsandboxed(repo), cfg, skip=SKIP)
    assert [g.name for g in gs] == ["clean", "diff", "conflict_markers", "plan_untouched", "secrets",
                                    "guarded_paths", "session_log", "e2e_written", "verification",
                                    "unit_tests", "e2e_tests"], G.table(gs)
    gate = _by_name(gs)["guarded_paths"]
    assert gate.ok is True and re.search(r"no guarded paths? changed", gate.detail), gate.detail

    # every guarded family: a change the contract doesn't name fails the gate, and only it
    # (each commit adds its own e2e test and session log, so the other gates still pass)
    guarded = {
        ".github/workflows/ci.yml": "name: ci\n",         # .github/**
        ".gitlab-ci.yml": "stages: [test]\n",             # a guarded path of its own
        ".factory/config.yaml": "name: demo\n",           # .factory/**
        ".claude/skills/demo/SKILL.md": "# demo\n",       # .claude/**
        ".agents/skills/demo/SKILL.md": "# demo\n",       # .agents/**
        "AGENTS.md": "# rewritten\n",                      # a guidance file
        "CLAUDE.md": "# a second one\n",                   # the other guidance file
        "Cargo.lock": "version = 3\n",                    # a lockfile, at the root …
        "crates/demo/Cargo.lock": "version = 3\n",         # … and at any depth
        "deploy/prod.yaml": "image: demo\n",              # a configured security.guarded_paths glob
    }
    for i, (path, text) in enumerate(guarded.items()):
        base, sha = _commit(repo, {**GOOD, path: text, f"crates/e2e/tests/guarded{i}.rs": E2E,
                                    f"docs/sessions/2026-11-{1 + i:02d}.md": "## log\n"})
        gs = G.run_gates(task, repo, base, sha, Unsandboxed(repo), cfg, skip=SKIP)
        names = [g.name for g in gs]
        assert names[names.index("secrets") + 1] == "guarded_paths", path
        gate = _by_name(gs)["guarded_paths"]
        assert gate.ok is False, (path, G.table(gs))
        # the detail pairs the path with the glob it matched, says the contract doesn't name
        # it, and says what that takes: a human's edit to the plan
        assert f"{path} (matches {_guard(path, cfg)})" in gate.detail, (path, gate.detail)
        assert "not named by the contract" in gate.detail
        assert "Leave it alone" in gate.detail and "human" in gate.detail
        assert [g.name for g in gs if g.ok is False] == ["guarded_paths"], (path, G.table(gs))


def test_a_guarded_change_the_contract_names_passes(repo):
    task = _task(repo)
    cfg = _sec(repo)

    # the goal names the changed path: the gate passes, and its detail lists the path as named
    named = replace(task, goal="Rewrite the .github/workflows/ci.yml job")
    base, sha = _commit(repo, {**GOOD, ".github/workflows/ci.yml": "name: ci\n"})
    gs = G.run_gates(named, repo, base, sha, Unsandboxed(repo), cfg, skip=SKIP)
    gate = _by_name(gs)["guarded_paths"]
    assert gate.ok is True, G.table(gs)
    assert "named by the contract" in gate.detail and ".github/workflows/ci.yml" in gate.detail

    # a spec_ref names one …
    named = replace(task, spec_refs=("docs/plans/ci.md#.gitlab-ci.yml",))
    base, sha = _commit(repo, {**GOOD, ".gitlab-ci.yml": "stages: [test]\n"})
    gate = _by_name(G.run_gates(named, repo, base, sha, Unsandboxed(repo), cfg, skip=SKIP))["guarded_paths"]
    assert gate.ok is True, gate.detail
    assert "named by the contract" in gate.detail and ".gitlab-ci.yml" in gate.detail

    # … and so does an acceptance criterion
    named = replace(task, acceptance=("AGENTS.md keeps its guidance", "src/greet.txt says hello"))
    base, sha = _commit(repo, {**GOOD, "AGENTS.md": "# Demo repo\n\nAnd more guidance.\n"})
    gate = _by_name(G.run_gates(named, repo, base, sha, Unsandboxed(repo), cfg, skip=SKIP))["guarded_paths"]
    assert gate.ok is True, gate.detail
    assert "named by the contract" in gate.detail and "AGENTS.md" in gate.detail

    # naming one path is not a license for another: a second, unnamed guarded change fails
    named = replace(task, goal="Rewrite the .github/workflows/ci.yml job")
    base, sha = _commit(repo, {**GOOD, ".github/workflows/ci.yml": "name: ci\n",
                               "crates/demo/Cargo.lock": "version = 3\n"})
    gs = G.run_gates(named, repo, base, sha, Unsandboxed(repo), cfg, skip=SKIP)
    gate = _by_name(gs)["guarded_paths"]
    assert gate.ok is False, gate.detail
    assert f"crates/demo/Cargo.lock (matches {_guard('crates/demo/Cargo.lock', cfg)})" in gate.detail


def test_a_directory_prefix_names_the_files_under_it(repo):
    task = _task(repo)
    cfg = _sec(repo)

    # a directory prefix ending in `/` names every changed file under it
    named = replace(task, goal="Rework the CI config under .github/")
    base, sha = _commit(repo, {**GOOD, ".github/workflows/ci.yml": "name: ci\n",
                               ".github/dependabot.yml": "version: 2\n"})
    gate = _by_name(G.run_gates(named, repo, base, sha, Unsandboxed(repo), cfg, skip=SKIP))["guarded_paths"]
    assert gate.ok is True, gate.detail
    assert "named by the contract" in gate.detail
    assert ".github/workflows/ci.yml" in gate.detail and ".github/dependabot.yml" in gate.detail

    # the prefix has to end in `/`: `.github` alone names nothing under it
    unnamed = replace(task, goal="Rework the CI config under .github")
    base, sha = _commit(repo, {**GOOD, ".github/workflows/ci.yml": "name: ci\non: push\n",
                               ".github/dependabot.yml": "version: 3\n",
                               "crates/e2e/tests/prefix.rs": E2E,
                               "docs/sessions/2026-11-21.md": "## log\n"})
    gs = G.run_gates(unnamed, repo, base, sha, Unsandboxed(repo), cfg, skip=SKIP)
    gate = _by_name(gs)["guarded_paths"]
    assert gate.ok is False, gate.detail
    assert ".github/workflows/ci.yml (matches .github/**)" in gate.detail
    assert ".github/dependabot.yml (matches .github/**)" in gate.detail
    assert [g.name for g in gs if g.ok is False] == ["guarded_paths"], G.table(gs)


def test_non_goals_and_verification_do_not_name_a_path(repo):
    task = _task(repo)
    cfg = _sec(repo)

    # a non_goal that names the guarded path forbids the change; it never authorizes it
    forbidding = replace(task, non_goals=("Changing .github/workflows/ci.yml",))
    base, sha = _commit(repo, {**GOOD, ".github/workflows/ci.yml": "name: ci\n"})
    gate = _by_name(G.run_gates(forbidding, repo, base, sha, Unsandboxed(repo), cfg, skip=SKIP))["guarded_paths"]
    assert gate.ok is False, gate.detail
    assert ".github/workflows/ci.yml (matches .github/**)" in gate.detail

    # a verification command that names it doesn't either
    verifying = replace(task, verification=("grep -q name .github/workflows/ci.yml",))
    base, sha = _commit(repo, {**GOOD, ".github/workflows/ci.yml": "name: ci\non: push\n"})
    gate = _by_name(G.run_gates(verifying, repo, base, sha, Unsandboxed(repo), cfg, skip=SKIP))["guarded_paths"]
    assert gate.ok is False, gate.detail
    assert ".github/workflows/ci.yml (matches .github/**)" in gate.detail


def test_a_guarded_file_deleted_or_renamed_away_counts(repo):
    task = _task(repo)
    cfg = _sec(repo)

    # a guarded file deleted between base and sha counts as changed
    _commit(repo, {".claude/skills/demo/SKILL.md": "# the demo skill\n"})
    base = git(repo, "rev-parse", "HEAD")
    (repo / ".claude/skills/demo/SKILL.md").unlink()
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "delete the skill")
    sha = git(repo, "rev-parse", "HEAD")
    gate = _by_name(G.run_gates(task, repo, base, sha, Unsandboxed(repo), cfg, skip=SKIP))["guarded_paths"]
    assert gate.ok is False, gate.detail
    assert ".claude/skills/demo/SKILL.md (matches .claude/**)" in gate.detail

    # … and so does one renamed away, which git's rename detection would otherwise hide: the
    # changed paths are read without it
    _commit(repo, {".gitlab-ci.yml": "stages:\n  - test\n"})
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "mv", ".gitlab-ci.yml", "gitlab.yml")
    git(repo, "commit", "-q", "-m", "rename the CI config away")
    sha = git(repo, "rev-parse", "HEAD")
    # the scenario really is a rename: plain --name-only lists only the new path …
    assert git(repo, "diff", "--name-only", f"{base}..{sha}").split() == ["gitlab.yml"]
    # … so only --no-renames shows the guarded path the change took away
    assert ".gitlab-ci.yml" in git(repo, "diff", "--name-only", "--no-renames", f"{base}..{sha}").split()
    gate = _by_name(G.run_gates(task, repo, base, sha, Unsandboxed(repo), cfg, skip=SKIP))["guarded_paths"]
    assert gate.ok is False, gate.detail
    assert f".gitlab-ci.yml (matches {_guard('.gitlab-ci.yml', cfg)})" in gate.detail
