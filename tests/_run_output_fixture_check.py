"""Recreate the run-output-t01 test fixtures and prove they are what the tests assume.

Run: uv run --offline python tests/_run_output_fixture_check.py

Builds the fixtures the new tests/test_tools.py tests build inside pytest -- the throwaway
git repository test_a_cut_git_diff_says_so_and_saves_the_whole_diff diffs (a base commit, a
commit whose patch is shorter than the contract's 60,000-character git_diff cut, and one whose
patch is longer), and the 300 lines of 999 characters test_run_output_is_capped_in_characters
cats back whole -- and checks each is the shape the tests assume. No factory code is exercised:
the limits, the marker line and the saved output are the implementation's, so the checks pass
before the change lands as well as after it.
"""

import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_tools as T      # noqa: E402  (the fixture builders live in the test module)


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="run-output-fixture-") as tmp:
        root = Path(tmp)

        # The throwaway repository, and the patches git_diff reads from it.
        repo, base = T._diff_repo(root)
        (repo / "small.txt").write_text("hello\n")
        T.git(repo, "add", "-A")
        T.git(repo, "commit", "-q", "-m", "small")
        small = T._diff_output(repo, base)
        assert 0 < len(small) < 60000, len(small)          # tools.DIFF_CHARS: under the cut
        assert small.startswith("diff --git a/small.txt b/small.txt")

        (repo / "big.txt").write_text("x" * 70000 + "\n")
        T.git(repo, "add", "-A")
        T.git(repo, "commit", "-q", "-m", "big")
        whole = T._diff_output(repo, base)
        assert len(whole) > 60000, len(whole)              # over the cut, so the diff result is cut
        assert whole.startswith("diff --git a/big.txt b/big.txt")   # git orders big.txt first
        assert "+" + "x" * 70000 in whole                  # the added line is the x's

        # The character-cap fixture: 300 lines of 999 characters, both cuts landing between lines.
        lines, full = T._capped_lines()
        assert len(lines) == 300 and all(len(line) == 999 for line in lines)
        assert len(full) == 300000 and full.endswith("\n")
        for cut in (20000 // 4, 20000 - 20000 // 4):       # tools.RUN_CHARS' quarter and rest
            assert cut % 1000 == 0, cut                    # each cut lands exactly between lines
        (root / "cap.txt").write_text(full)
        cat = subprocess.run(["cat", "cap.txt"], cwd=root, capture_output=True, text=True)
        assert (cat.returncode, cat.stdout) == (0, full)

        # The outputs the cut runs save whole, and the tests expect.
        for count in (5, 300, 1000):
            seq = subprocess.run(["seq", "1", str(count)], capture_output=True, text=True)
            assert seq.returncode == 0 and seq.stderr == ""
            assert seq.stdout == "".join(f"{i}\n" for i in range(1, count + 1)), count
            assert len(seq.stdout.splitlines()) == count

        print("fixture check ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())