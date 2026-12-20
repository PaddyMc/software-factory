from pathlib import Path
import unittest


class ChapterNineTests(unittest.TestCase):
    def setUp(self):
        path = Path("docs/spec/09-spec.txt")
        self.assertTrue(path.is_file(), "docs/spec/09-spec.txt must document the bench protocol")
        chapter = path.read_text(encoding="utf-8").replace("`", "")
        self.chapter = " ".join(chapter.split())

    def test_hidden_score_is_independent_and_runs_only_after_verified(self):
        self.assertIn("A gate failure is not a hidden-test failure", self.chapter)
        self.assertIn("passing the gates is not by itself a solve", self.chapter)
        self.assertIn("Hidden commands run only for a pipeline result of verified, "
                      "on the commit that passed those gates.", self.chapter)

    def test_solved_false_pass_and_failed_are_not_swapped(self):
        self.assertIn("solved The pipeline returned verified and every hidden command passed.", self.chapter)
        self.assertIn("false_pass The pipeline returned verified, but at least one hidden command failed "
                      "or was inconclusive.", self.chapter)
        self.assertIn("failed The pipeline itself returned failed", self.chapter)
        self.assertIn("Hidden scoring is not reached merely because visible gates failed.", self.chapter)

    def test_zero_tests_cannot_be_a_passing_hidden_score(self):
        self.assertIn("successful command whose output establishes that zero tests ran is also inconclusive",
                      self.chapter)
        self.assertIn("A configured command that selects zero tests therefore prevents a solve", self.chapter)

    def test_solved_rate_uses_only_the_three_eligible_outcomes(self):
        self.assertIn("eligible = count(solved) + count(false_pass) + count(failed)", self.chapter)
        self.assertIn("solved rate = count(solved) / eligible", self.chapter)
        self.assertIn("stopped and skipped do not enlarge the denominator", self.chapter)
        self.assertIn("It is not 1/5", self.chapter)

    def test_interruption_reconstruction_is_not_a_recorded_solve(self):
        self.assertIn("not run A report reconstruction for a requested (variant, case, repeat) triple",
                      self.chapter)
        self.assertIn("The single eligible cell, not all three requested cells, is the solved-rate denominator.",
                      self.chapter)


if __name__ == "__main__":
    unittest.main()
