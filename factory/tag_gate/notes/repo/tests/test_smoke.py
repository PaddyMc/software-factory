import unittest

import notes


class SmokeTest(unittest.TestCase):
    def test_the_backend_package_is_importable(self):
        self.assertIsNotNone(notes)


if __name__ == "__main__":
    unittest.main()
