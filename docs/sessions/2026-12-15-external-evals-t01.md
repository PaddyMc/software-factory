# 2026-12-15 — external-evals-t01: Docker sandbox

## What changed

- Added `sandbox.image` and `sandbox.mount` configuration, including absolute-mount and image-required validation. Image configs default to an empty command path and environment rather than inheriting bubblewrap's Rust/uv settings; configs without an image keep their existing defaults.
- Added the Docker sandbox: lazy local-image and daemon preflight, one hardened detached container per sandbox, worktree and linked-worktree git mounts, image-PATH-aware exec environments, and in-container coreutils timeouts.
- Added one-shot, offline seeding of the image checkout's ignored files without replacing worktree files or copying `build/` and `__pycache__` directories.
- Added idempotent container cleanup, including an interpreter-exit hook. Docker selection applies even with `--no-sandbox`; image pulls are never attempted.

## Files

- `factory/config.py`
- `factory/sandbox.py`
- `docs/sessions/2026-12-15-external-evals-t01.md`

The locked `tests/fake_docker.py` and `tests/test_sandbox_docker.py` acceptance files were supplied by the test step and left unchanged.

## Commands run

- Required nine-test `tests/test_sandbox_docker.py` acceptance selection — 9 passed.
- `uv run pytest -q tests/test_sandbox.py tests/test_config.py` — 29 passed.
- `uv run pytest -q` — 959 passed.
- `git diff --check` — passed.
