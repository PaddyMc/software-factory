# Software factory threat model

This is the threat model for **this repository's factory**, for use as
`security.threat_model: docs/security.md`. It covers agents that read and change
a checkout, run sandboxed tools, and produce pull requests. Setting that option
and choosing a security-bearing flow are separate opt-ins; this file enables
neither.

## Assets

The factory protects:

- **Maintainer credentials:** model-provider keys, GitHub tokens, SSH and
  deployment credentials, and values in the environment, home directory,
  credential helpers, or `.factory/env`. Agents must not read, print, commit,
  exfiltrate, or expose them in logs or PRs.
- **The maintainer's checkout:** the main worktree, its settings and guidance,
  other task worktrees, the local git store and refs, and the board under
  `FACTORY_HOME`. A task may change its candidate, not unrelated files,
  branches, tasks, or settings.
- **The trunk and released software:** source, CI, dependencies, factory
  instructions, and release branches must not gain an unreviewed backdoor or
  weakened control. Untrusted text must not become an unattended merge or an
  instruction to bypass a failed gate.

Step, diff, timeout, retry, and cost bounds also limit damage and denial of
service, but do not replace these confidentiality and integrity boundaries.

## Untrusted inputs

- **Agent output and tool calls.** A model can be wrong, compromised, or
  manipulated. Its verdicts, claimed tests, paths, commands, commits, and PR
  prose need deterministic checks. A model's assertion is not authorization.
- **Repository and dependency content agents read.** Source, tests, docs,
  fixtures, lockfiles, scripts, package caches, dependency source, and tool
  output can carry prompt injection or hostile code, including instructions
  addressed to an AI agent. Sandboxed execution can still affect the writable
  candidate and anything deliberately bound into it.
- **PR comments and review feedback.** Review comments, quoted diffs, CI logs,
  and issue text become agent input during rework. They cannot authorize
  secrets, expand write scope, or disable a gate by saying so. Human approval
  belongs in the reviewed contract and PR, not hidden instructions in content.
- **Candidate control-file changes.** Prompts, skills, CI, factory config, and
  lockfiles can change later agents' behavior. Even legitimate edits need the
  guarded-path check and human scrutiny when tests pass.

Main-checkout settings and guidance have trusted **provenance** for the current
run, unlike candidate versions. They are not automatically safe: a previously
merged malicious instruction remains malicious and deserves review.

## Trust boundaries

### Host/main checkout → task sandbox

`factory/sandbox.py` and `factory/tools.py` form this boundary. The agent gets a
task worktree, not authority over the main checkout. Home and environment are
restricted, provider credentials stay outside its environment, dependency
sources are read-only, network is off unless requested, and command/path policy
denies agent-initiated commit, push, merge, and `gh`. The candidate is writable
by design, so isolation does not establish correctness.

`--network`, `sandbox.ro_binds`, `sandbox.path`, and `--no-sandbox` change the
boundary and need concrete justification and review. The OS, bubblewrap,
Python, git, and their configuration are trusted computing base; application
checks alone cannot stop a kernel or sandbox escape.

### Main-checkout settings → agents and gates

Configuration, role prompts, guidance, and the threat model come from the main
checkout, not the candidate. A builder cannot change the prompt, tools, gates,
or security rules judging its current attempt. The factory process still needs
provider keys and git credentials, so process logs, subprocess arguments,
errors, and credential injection must not disclose them.

The model provider is an external recipient of prompts, source excerpts, and
diffs. Using it deliberately discloses that material; network access expands
the possible recipients further.

### Candidate diff → deterministic gates

Gates compare the candidate with the contract and base. Path and locked-test
checks constrain edits; unit and acceptance commands test behavior; the
secrets gate scans added lines; guarded paths need contract authorization.
These controls are narrow: patterns do not detect every secret, contracts and
tests can be wrong, and an allowed path is not necessarily safe. Gate details
must identify a problem without printing the matched credential.

A security reviewer is another fallible control. Only exploitable,
high-confidence critical/high findings block automatically. Lower-threshold
findings reach the PR, and an unparsable report fails safe. `APPROVE` means the
blocking rule did not fire, not that the candidate is proven secure.

### Candidate PR → merge and trunk

The factory may commit and push its candidate and open a PR; agents do not get
those powers. Checks, full findings, and guarded-path disclosures are evidence
at the merge boundary. Without configured landing, merging is the human
approval. With landing, base, freshness, CI, push, and merge preconditions are
security-critical, and branch protection remains the repository owner's
control. Green tests or model APPROVE never justify bypassing required review.

## Changes needing a security reviewer

Request security review for these areas, even for renames, new options, or
refactors around them:

- **`factory/sandbox.py`:** bubblewrap construction, environment allowlists,
  home/credential hiding, bind targets, network and no-sandbox options, path
  handling, subprocess lifecycle, and errors. Look for writable host paths,
  leaked keys, unsafe option combinations, or silent loss of isolation.
- **`factory/tools.py`, especially `PathGuard` and denied commands:** path
  resolution and symlinks, dependency-source reads, `.git` protection, worktree
  containment, shell parsing, command refusal, output caps, and diff selection.
  Try traversal, wrappers around denied commands, misleading paths, and output
  that discloses credentials or injects later prompts.
- **`factory/github.py`:** token selection and subprocess environment, `gh` and
  git invocation, URLs and refspecs, branch leases, push/merge behavior, PR
  comment/review downloads, and error sanitization. Untrusted candidate or
  comment content must not acquire the maintainer's hosted-repository power.
- **Prompt assembly in `factory/agents.py`:** main-checkout versus worktree
  reads, role/custom-step overrides, project rules, guidance, contract and
  PR-comment interpolation, threat-model truncation, generated security rules,
  tools, verdict retries, and prompt hashing. Untrusted text stays data,
  security rules survive overrides, and security steps never gain build tools.

Also scrutinize `factory/security.py` and `factory/gates.py` for parse or scope
bypasses; `factory/pipeline.py` and `factory/prbody.py` for lost findings,
unsafe retries, or publication; `factory/cli.py` for preflight and credentials;
and changes to prompts, the config template, skills, CI, or dependency/install
metadata. Ask who controls each input, what authority it reaches, which check
fails closed, and what evidence the merging human will see.

## Residual risk and response

No gate or reviewer proves arbitrary code safe. Keep the host and sandbox
updated, use scoped least-privilege credentials, protect the trunk, and inspect
dependency, control-file, and below-threshold PR findings. If a credential may
have entered an agent context, log, diff, or PR, revoke and rotate it rather
than only deleting the line. If a boundary change is not understood, do not
merge it: reproduce in a disposable checkout and give a maintainer the relevant
transcript and report.
