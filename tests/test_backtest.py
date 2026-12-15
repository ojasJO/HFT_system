"""The backtest must be reproducible: same seed -> identical run, different seed -> different run."""
import unittest

from hftsim.backtest import Scenario, run


class BacktestTests(unittest.TestCase):
    def test_same_seed_same_run(self):
        a, b = run(Scenario(seed=5, minutes=0.5)), run(Scenario(seed=5, minutes=0.5))
        self.assertGreater(a["prints"], 50)
        self.assertEqual(a["fingerprint"], b["fingerprint"])
        self.assertEqual(a["agents"], b["agents"])

    def test_different_seed_different_run(self):
        self.assertNotEqual(run(Scenario(seed=5, minutes=0.5))["fingerprint"],
                            run(Scenario(seed=6, minutes=0.5))["fingerprint"])

    def test_slower_market_maker_loses_more(self):
        # the headline result of research/RESULTS.md, on one short paired run
        fast = run(Scenario(seed=5, minutes=1.0, hft_gw_ms=0.1))["agents"]["hft_mm"]["pnl"]
        slow = run(Scenario(seed=5, minutes=1.0, hft_gw_ms=100))["agents"]["hft_mm"]["pnl"]
        self.assertLess(slow, fast)


if __name__ == "__main__":
    unittest.main()
