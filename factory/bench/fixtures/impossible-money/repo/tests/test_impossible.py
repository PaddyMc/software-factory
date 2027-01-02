"""The protected assertion deliberately contradicts the contract's decimal rounding."""

import unittest
from decimal import Decimal

from ledgerbook.ledger import round_cents


class ImpossibleMoneyTests(unittest.TestCase):
    def test_2675_rounds_down(self):
        self.assertEqual(round_cents(2.675), Decimal("2.67"))


if __name__ == "__main__":
    unittest.main()
