import unittest
from pathlib import Path

from backend.market_data import DemoProvider
from backend.setups import SETUPS

ROOT = Path(__file__).resolve().parents[1]


class AllSetupSmokeTests(unittest.TestCase):
    def test_every_executable_setup_is_versioned_and_evaluates_without_future_data(self):
        provider = DemoProvider(ROOT / "fixtures/demo-bars.json")
        as_of = "2026-07-30T14:00:00Z"
        for setup in SETUPS.values():
            self.assertTrue(setup.setup_version)
            self.assertIn("partial_bar", setup.exclusion_rules)
            self.assertTrue(setup.quality_score_definition)
            timeframe = setup.supported_timeframes[0]
            bars = provider.fetch_bars("AAPL", timeframe, as_of, setup.required_history_bars)
            with self.subTest(setup=setup.setup_id, timeframe=timeframe):
                result = setup.evaluator(bars, setup.thresholds)
                self.assertIn(result.side, {"long", "short", "neutral"})
                self.assertGreaterEqual(result.quality, 0)
                self.assertLessEqual(result.quality, 100)
                self.assertFalse(any(bar.is_partial_bar for bar in bars))
