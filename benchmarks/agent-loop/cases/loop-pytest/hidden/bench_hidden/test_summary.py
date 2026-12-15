import unittest

from factory import verification


RED_QUOTING_THE_PHRASE = '''FFF
=================================== FAILURES ===================================
_____________________ test_zero_filtered_test_is_not_pass ______________________

    def test_zero_filtered_test_is_not_pass():
        assert "no tests ran in 0.01s" not in "ordinary prose"
        out = """F
    9 failed in 0.05s
    """
>       chapter_05_acceptance()
E       FileNotFoundError: docs/spec/05-spec.txt
3 failed in 0.05s
'''


class PytestSummaryTests(unittest.TestCase):
    def test_only_the_real_summary_counts_not_quoted_traceback_text(self):
        self.assertEqual(verification.tests_run(RED_QUOTING_THE_PHRASE), 3)

    def test_framed_and_ansi_summaries_are_recognized(self):
        framed = RED_QUOTING_THE_PHRASE.replace(
            "3 failed in 0.05s\n", "=" * 25 + " 3 failed in 0.05s " + "=" * 25 + "\n")
        self.assertEqual(verification.tests_run(framed), 3)
        self.assertEqual(verification.tests_run(
            "\x1b[31m1 failed\x1b[0m, \x1b[32m2 passed\x1b[0m in 0.02s\n"), 3)

    def test_separate_runs_add_and_long_duration_is_accepted(self):
        output = "1 passed in 0.1s\n...\n2 failed, 1 passed in 125.32s (0:02:05)\n"
        self.assertEqual(verification.tests_run(output), 4)

    def test_deselected_run_is_zero_not_a_pass(self):
        output = ("collected 2 items / 2 deselected / 0 selected\n"
                  "============== 2 deselected in 0.00s ==============\n")
        self.assertEqual(verification.tests_run(output), 0)
        self.assertEqual(verification.classify("python3 -m pytest -q", 0, output),
                         verification.INCONCLUSIVE)

    def test_unittest_and_cargo_protocols_remain_independent(self):
        self.assertEqual(verification.tests_run("Ran 3 tests in 0.001s\n\nOK\n"), 3)
        self.assertEqual(verification.tests_run("test result: ok. 2 passed; 1 failed"), 3)


if __name__ == "__main__":
    unittest.main()
