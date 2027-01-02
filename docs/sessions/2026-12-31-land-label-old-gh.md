# Land labels PRs with an older gh

## What changed

- `factory land` reported `can't create the 'factory: needs you' label: unknown command "label" for "gh"`. `gh label` came in gh 2.7, and Ubuntu 22.04 ships 2.4. The next call, `gh pr edit --add-label`, fails in 2.4 as well, since GitHub retired classic projects. Creating, adding and removing the label now go through `gh api`, like land's comment. The JSON goes on stdin: gh 2.4 sends `-f labels[]=NAME` as a field called `labels[]`.
- A comment or label that failed was never tried again, because land updated them only when the PR's record changed. A failed update now stays due until a pass succeeds, and the first pass of a land process updates every PR that already needs you.
- Land edits its comment only when the text a reader sees changes. The hidden record's check time moves on every pass, so starting land would otherwise edit every such comment.
- The tests' fake `gh` refuses `gh label` and `gh pr edit --add-label`, as 2.4 does. It also numbers a comment when it is created, as GitHub does, instead of when it is first read. The tag gate's stand-in reads `--input -`.

## Files

- `factory/landstate.py`, `factory/cli.py`, `factory/tag_gate/github.py`
- `tests/conftest.py`, `tests/test_landstate.py`, `tests/test_land_handoff.py`, `tests/test_tag_gate_github.py`
- `docs/architecture.md`
- `docs/sessions/2026-12-31-land-label-old-gh.md`

## Commands run

- `tests/test_landstate.py`, `tests/test_land_handoff.py` and `tests/test_land_stuck.py` with the changed fake and the old code: 6 failed, with the reported error. After the fix: all passed.
- `test_a_label_that_failed_is_tried_again` with the old `factory/cli.py`: failed. With the new one: passed.
- `pytest -n 16 tests`: 1458 passed, 1 skipped.
- `test_dev_lifecycle.py` caught the comment edits: it failed with the first version of this change and passes now.
- `landstate._sync_label` through the real gh 2.4.0 against a local server: the three requests carried the documented paths and JSON.
