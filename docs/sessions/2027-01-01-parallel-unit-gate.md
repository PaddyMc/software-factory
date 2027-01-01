# The unit test gate runs six tests at a time

## What changed

- The `unit_tests` gate uses `pytest-xdist`, a new development dependency. Gates had grown from a median of 1.4 minutes in November to about 11, mostly this suite run one test at a time.
- A PR built before this change has no `pytest-xdist`, and land can still gate it, so the command looks in the tree's `uv.lock` and runs one at a time without it.
- The command sets `COLUMNS=200`. A parallel worker has a narrow terminal, and two tests look for text that `factory top` then cuts off.
- Gates run offline, so the package must be in `$FACTORY_HOME/cache/uv` before this merges, or every `uv run` in the sandbox fails. On each machine, from a clone of this commit with no `.venv`: `UV_CACHE_DIR=$FACTORY_HOME/cache/uv uv sync --locked`. With a `.venv` that already has the package, uv downloads nothing.

## Files

- `.factory/config.yaml`, `pyproject.toml`, `uv.lock`
- `docs/sessions/2027-01-01-parallel-unit-gate.md`

## Commands run

All offline, in the gate's own sandbox:

- The whole suite with `COLUMNS=200`, `-n 6 --dist worksteal`: 1581 passed in 6m52s, on a machine that was also building another project. Without `COLUMNS`, 2 failed.
- The configured command on `tests/test_flows.py`: passes in a tree with `pytest-xdist` and in one without it. A selection with no tests is still inconclusive, which fails the gate.
