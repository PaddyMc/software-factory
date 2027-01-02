"""Recreate the tag-gate-t02 fixtures and prove the scenarios the tests rely on.

Run: uv run --offline python tests/_tag_gate_github_fixture_check.py

The acceptance tests drive the `gh` that `factory.tag_gate.github.install` writes against
bare origins built in the test.  This script builds the same origins with the same helpers
and checks the git facts the assertions lean on: the branches the PRs follow, the conflict
and the behind-ness mergeability is computed from, the project commands a commit's checks
run at that commit, and the shapes a squash, a merge and a rebase leave in the origin's
base branch.
"""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import test_tag_gate_github as T  # noqa: E402  (the fixture builders live in the test module)


def _clone(root: Path, origin: Path, name: str) -> Path:
    work = root / name
    T._git(origin, "clone", "-q", str(origin), str(work))
    return work


def _commands(cwd: Path, commands: list) -> tuple:
    """Run a commit's check commands the way the stand-in will: bash, in a clone at a commit."""
    outputs, codes = [], []
    for command in commands:
        out = subprocess.run(["bash", "-c", command], cwd=cwd, text=True,
                             capture_output=True, env={**os.environ, **T.GIT_ENV})
        outputs.append(out.stdout)
        codes.append(out.returncode)
    return outputs, codes


_TRIALS = [0]


def _merges_cleanly(root: Path, origin: Path, base: str, head: str) -> bool:
    """A trial merge of `head` into `base` in a scratch clone of the origin."""
    _TRIALS[0] += 1
    clone = _clone(root, origin, f"trial-{_TRIALS[0]}")
    T._git(clone, "checkout", "-q", base)
    out = subprocess.run(["git", "merge", "--no-edit", f"origin/{head}"], cwd=clone, text=True,
                         capture_output=True, env={**os.environ, **T.GIT_ENV})
    return out.returncode == 0


def _is_ancestor(origin: Path, ref: str, maybe: str) -> bool:
    out = subprocess.run(["git", "merge-base", "--is-ancestor", ref, maybe], cwd=origin,
                         text=True, capture_output=True, env={**os.environ, **T.GIT_ENV})
    return out.returncode == 0


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="tag-gate-gh-fixture-") as tmp:
        root = Path(tmp)

        # the helpers the assertions lean on
        assert T._documents('[{"a": 1}]\n[{"b": 2}]\n') == [[{"a": 1}], [{"b": 2}]]
        assert T._listed(T._documents('[{"a": 1}]\n[{"b": 2}]\n')) == [{"a": 1}, {"b": 2}]
        assert T._listed(T._documents("[] []")) == []
        assert T._merge_sha("abc") == "abc" and T._merge_sha({"oid": "abc"}) == "abc"
        assert T._number("https://github.test/local/notes/pull/12") == "12"
        assert T._iso("2026-12-29T10:00:00Z") > T._iso("2026-12-29T09:00:00+00:00")

        # ---------------------------------------------------------------- the PR test's origin
        origin, work = T._origin(root / "pr", {"src/notes.txt": "init\n"})
        assert T._git(origin, "rev-parse", "--is-bare-repository") == "true"
        assert T._git(origin, "symbolic-ref", "HEAD") == "refs/heads/main"
        first = T._branch(work, "factory/demo-t01", [("Add a", {"src/a.txt": "a\n"})])
        assert T._tip(origin, "factory/demo-t01") == first
        assert T._git(origin, "show", "factory/demo-t01:src/a.txt") == "a"
        assert T._paths(origin, "factory/demo-t01") == ["src/a.txt", "src/notes.txt"]
        # a rework on the branch moves the origin, with no other call
        T._git(work, "checkout", "-q", "factory/demo-t01")
        rework = T._commit(work, "Rework a", {"src/b.txt": "b\n"})
        T._git(work, "push", "-q", "origin", "factory/demo-t01")
        assert first != rework and T._tip(origin, "factory/demo-t01") == rework
        assert T._paths(origin, "factory/demo-t01") == ["src/a.txt", "src/b.txt", "src/notes.txt"]

        # ------------------------------------------------------------- the merge test's origin
        origin, work = T._origin(root / "merges", {"src/notes.txt": "init\n"})
        a = T._branch(work, "factory/squash-t01", [("Add a", {"src/a.txt": "a\n"})])
        b = T._branch(work, "factory/merge-t01", [("Add b", {"src/b.txt": "b\n"})])
        c = T._branch(work, "factory/rebase-t01", [("Add c", {"src/c.txt": "c\n"})])
        old_main = T._tip(origin, "main")
        clone = _clone(root / "merges", origin, "clones")

        T._git(clone, "checkout", "-q", "main")
        T._git(clone, "merge", "-q", "--squash", "origin/factory/squash-t01")
        T._git(clone, "commit", "-q", "-m", "Add a (#1)")
        T._git(clone, "push", "-q", "origin", "main")
        squashed = T._tip(origin, "main")
        assert squashed != a and T._parents(origin, "main") == [old_main]
        assert "src/a.txt" in T._paths(origin, "main")

        T._git(clone, "fetch", "-q", "origin")
        T._git(clone, "reset", "-q", "--hard", "origin/main")
        T._git(clone, "merge", "-q", "--no-edit", "origin/factory/merge-t01")
        T._git(clone, "push", "-q", "origin", "main")
        merge_tip = T._tip(origin, "main")
        assert sorted(T._parents(origin, "main")) == sorted([squashed, b])
        assert {"src/a.txt", "src/b.txt"} <= set(T._paths(origin, "main"))

        T._git(clone, "fetch", "-q", "origin")
        T._git(clone, "reset", "-q", "--hard", "origin/main")
        T._git(clone, "checkout", "-q", "-B", "pr", "origin/factory/rebase-t01")
        T._git(clone, "rebase", "origin/main")
        T._git(clone, "checkout", "-q", "-B", "main", "pr")
        T._git(clone, "push", "-q", "origin", "main")
        rebase_tip = T._tip(origin, "main")
        assert rebase_tip != c and T._parents(origin, "main") == [merge_tip]
        assert T._subject(origin, "main") == "Add c"
        assert "src/c.txt" in T._paths(origin, "main")

        # ------------------------------------------------------ the mergeability test's origin
        origin, work = T._origin(root / "state", {"src/notes.txt": "line\n"})
        dirty = T._branch(work, "factory/dirty-t01",
                          [("Edit the note", {"src/notes.txt": "dirty\n"})])
        behind = T._branch(work, "factory/behind-t01",
                           [("Add behind", {"src/behind.txt": "behind\n"})])
        T._git(work, "checkout", "-q", "main")
        T._commit(work, "Move main", {"src/notes.txt": "main moved\n", "src/moved.txt": "moved\n"})
        T._git(work, "push", "-q", "origin", "main")
        clean = T._branch(work, "factory/clean-t01",
                          [("Add clean", {"src/clean.txt": "clean\n"})])
        state, main = root / "state", "main"
        assert not _merges_cleanly(state, origin, main, "factory/dirty-t01")   # CONFLICTING
        assert _merges_cleanly(state, origin, main, "factory/behind-t01")      # BEHIND
        assert _merges_cleanly(state, origin, main, "factory/clean-t01")        # CLEAN
        assert not _is_ancestor(origin, "main", "factory/dirty-t01")
        assert not _is_ancestor(origin, "main", "factory/behind-t01")
        assert _is_ancestor(origin, "main", "factory/clean-t01")
        # main moves on again, and the clean PR is behind it with no other call
        T._git(work, "checkout", "-q", "main")
        T._commit(work, "Move main again", {"src/again.txt": "again\n"})
        T._git(work, "push", "-q", "origin", "main")
        assert _merges_cleanly(state, origin, main, "factory/clean-t01")
        assert not _is_ancestor(origin, main, "factory/clean-t01")
        assert dirty and behind and clean

        # ------------------------------------------------------------- the check test's origin
        origin, work = T._origin(root / "checks", {"src/notes.txt": "init\n"})
        good = T._branch(work, "factory/good-t01",
                         [("Green", {"ci.txt": "ok\n", "src/good.txt": "good\n"})])
        bad = T._branch(work, "factory/bad-t01", [("Red", {"ci.txt": "bad\n"})])
        commands, runs = T._ci(root / "checks")
        assert not runs.exists()
        clone = _clone(root / "checks", origin, "clones")
        T._git(clone, "checkout", "-q", "-B", "factory/good-t01", "origin/factory/good-t01")
        outputs, codes = _commands(clone, commands)
        assert codes == [0, 0], (codes, outputs)
        assert "unit tests passed" in "".join(outputs), outputs
        assert runs.read_text().split() == [good]
        T._git(clone, "checkout", "-q", "-B", "factory/bad-t01", "origin/factory/bad-t01")
        outputs, codes = _commands(clone, commands)
        assert codes == [0, 1], (codes, outputs)
        assert "unit tests failed" in "".join(outputs), outputs
        assert runs.read_text().split() == [good, bad]
        # the counter counts runs, so an unchanged counter really means the commands did not run
        _commands(clone, commands)
        assert runs.read_text().split() == [good, bad, bad]

        # --------------------------------------------------------- the concurrency test's origin
        origin, work = T._origin(root / "parallel", {"src/notes.txt": "init\n"})
        names = [f"factory/parallel-{n}" for n in range(1, 9)]
        tips = {name: T._branch(work, name, [(f"Add {name}",
                                             {f"src/{name.split('/')[-1]}.txt": "p\n"})])
                for name in names}
        assert len(set(tips.values())) == len(names)
        clone = _clone(root / "parallel", origin, "clones")
        T._git(clone, "checkout", "-q", "main")
        for name in names[:2]:
            T._git(clone, "merge", "-q", "--no-edit", f"origin/{name}")   # behind once one lands
            T._git(clone, "push", "-q", "origin", "main")
        for name in names[:2]:
            assert T._git(origin, "show", f"main:src/{name.split('/')[-1]}.txt") == "p"

        print("fixture check ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
