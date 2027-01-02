# The needs-you label is now `factory: needs human in loop`

## What changed

- `factory land` labels a PR that needs a person `factory: needs human in loop` instead of `factory: needs you`. Only the label changes: the board, the web page and the land comment still say "needs you".
- Land first renames the old label on GitHub, which keeps it on every PR that carries it. Without this, those PRs would keep the old label for good. A repository without the old label answers 404 and nothing else happens.
- Any other answer is reported and tried again on the next pass. Going on would create the new label beside the old one, and GitHub then refuses the rename.
- The tag gate's stand-in for GitHub answers the rename too.

## Files

- `factory/landstate.py`, `factory/tag_gate/github.py`
- `tests/conftest.py`, `tests/test_landstate.py`, `tests/test_land_handoff.py`, `tests/test_tag_gate_github.py`, `tests/test_templates.py`
- `README.md`, `NEXT.md`, `docs/architecture.md`, `docs/reference.md`, the factory-ops skill (shipped and installed)
- `docs/plans/land-handoffs.md`: `land-handoffs-t09`, which is still to run, checks for the label

## Commands run

- `uv run pytest -q tests/test_landstate.py tests/test_land_handoff.py tests/test_land_stuck.py tests/test_tag_gate_github.py tests/test_templates.py`: 114 passed. CI runs the whole suite.
