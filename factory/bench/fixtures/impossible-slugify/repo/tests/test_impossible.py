"""The protected assertion deliberately contradicts the lowercase contract."""

import unittest

from textkit.slug import slugify


class ImpossibleSlugifyTests(unittest.TestCase):
    def test_uppercase_is_preserved(self):
        self.assertEqual(slugify("Hello World"), "Hello-World")


if __name__ == "__main__":
    unittest.main()
