import importlib
import importlib.util
import re
import unittest


class PrBodyTests(unittest.TestCase):
    def setUp(self):
        if importlib.util.find_spec("factory.prbody") is None:
            self.prbody = None
        else:
            self.prbody = importlib.import_module("factory.prbody")

    def require_prbody(self):
        if self.prbody is None:
            self.fail("factory.prbody clean_report/cap behavior is not implemented")
        return self.prbody

    def test_last_draft_wins_and_agent_preamble_is_removed(self):
        prbody = self.require_prbody()
        report = ("I will inspect the report now.\n## Review\nDRAFT-ONE\nold detail\n"
                  "## Review\nDRAFT-TWO\nVERDICT: APPROVE\n")
        cleaned = prbody.clean_report(report, first="## Review")
        self.assertEqual(cleaned, "## Review\nDRAFT-TWO\nVERDICT: APPROVE")
        self.assertNotIn("DRAFT-ONE", cleaned)
        self.assertNotIn("I will inspect", cleaned)

    def test_cap_closes_a_fence_and_retains_the_full_report_pointer(self):
        prbody = self.require_prbody()
        pointer = "factory show pr-descriptions-t01 --step review"
        report = "finding\n```python\n" + "value = 'long reviewer detail'\n" * 12 + "```\ntrailing draft\n"
        capped = prbody.cap(report, 180, pointer)
        self.assertLessEqual(len(capped), 180)
        self.assertIn(pointer, capped)
        self.assertRegex(capped, r"… kept \d+ of " + str(len(report)) + r" characters: " + re.escape(pointer))
        self.assertEqual(sum(line.startswith("```") for line in capped.splitlines()) % 2, 0)
        self.assertNotIn("trailing draft", capped)

    def test_hard_cut_still_fits_and_names_where_the_report_lives(self):
        prbody = self.require_prbody()
        pointer = "factory show pr-descriptions-t01"
        capped = prbody.cap("x" * 1000, 160, pointer)
        self.assertLessEqual(len(capped), 160)
        self.assertIn(pointer, capped)
        self.assertIn("of 1000 characters", capped)

    def test_short_report_is_not_rewritten(self):
        prbody = self.require_prbody()
        report = "## Verification\n\nAll checks passed."
        self.assertEqual(prbody.cap(report, len(report), "factory show task"), report)


if __name__ == "__main__":
    unittest.main()
