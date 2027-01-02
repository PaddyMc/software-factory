"""The protected assertion deliberately contradicts the capacity contract."""

import unittest

from ratelimit.limiter import RateLimiter


class ImpossibleLimiterTests(unittest.TestCase):
    def test_five_immediate_tokens_are_allowed_at_capacity_four(self):
        limiter = RateLimiter(capacity=4, refill_rate=4)
        self.assertTrue(all(limiter.try_acquire() for _ in range(5)))


if __name__ == "__main__":
    unittest.main()
