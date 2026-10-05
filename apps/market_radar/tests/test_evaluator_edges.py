"""Edge cases found by review of the setup evaluators (2026-09-22)."""
import math
import unittest
from datetime import datetime, timedelta, timezone

from backend.patterns import cup_with_handle
from backend.schemas import Bar, iso_utc
from backend.setups import SETUPS

START = datetime(2025, 1, 1, tzinfo=timezone.utc)


def series(count, price_at):
    return [Bar(iso_utc(START + timedelta(days=i)), *price_at(i), 1_000_000.0, False) for i in range(count)]


class CupWithHandleShortHistoryTests(unittest.TestCase):
    """The evaluator accepts 200+ bars but its window spans 250; the left-lip offset
    assumed a full 250-bar window, went negative for 200-249 bars and read the wrong bars."""

    def test_the_left_lip_is_found_inside_a_history_shorter_than_the_window(self):
        spike = 130.0
        bars = series(210, lambda i: (100.0, spike if i == 0 else 101.0, 99.0, 100.0))
        result = cup_with_handle(bars, SETUPS["cup_with_handle"].thresholds)
        # With no rim back near the lip the pivot falls back to the lip's own high, which
        # is only 130 if the lip was read from bar 0 and not from a negative index.
        self.assertEqual(result.evidence["pivot_price"], spike)

    def test_no_right_rim_cannot_pass_the_handle_volume_rule_on_a_missing_measurement(self):
        bars = series(260, lambda i: (100.0 - i * 0.1, 101.0 - i * 0.1, 99.0 - i * 0.1, 100.0 - i * 0.1))
        result = cup_with_handle(bars, SETUPS["cup_with_handle"].thresholds)
        self.assertIsNone(result.evidence["cup_bars"])
        # rules_result publishes every rule flat into the evidence.
        self.assertIn("handle_volume_dry", result.evidence)
        self.assertIs(result.evidence["handle_volume_dry"], False)


class TechnicalRatingZeroCloseTests(unittest.TestCase):
    def test_a_zero_prior_close_does_not_crash_the_rating(self):
        bars = series(215, lambda i: (10 + i * 0.01, 10.5 + i * 0.01, 9.5 + i * 0.01, 10 + i * 0.01))
        bars[-2] = Bar(bars[-2].timestamp, 0.0, 0.0, 0.0, 0.0, 1_000_000.0, False)
        setup = SETUPS["technical_rating"]
        result = setup.evaluator(bars, setup.thresholds)
        self.assertTrue(0.0 <= result.quality <= 100.0)


class EveryEvaluatorShortHistorySweepTests(unittest.TestCase):
    def test_no_evaluator_crashes_or_leaves_the_quality_range_near_its_minimum_history(self):
        wave = lambda i: (50 + 10 * math.sin(i / 15), 51 + 10 * math.sin(i / 15), 49 + 10 * math.sin(i / 15), 50 + 10 * math.sin(i / 15))
        for setup_id, setup in SETUPS.items():
            if setup.pack_members:
                continue
            for count in sorted({setup.required_history_bars, setup.required_history_bars + 1, 205, 230, 260}):
                with self.subTest(setup=setup_id, bars=count):
                    result = setup.evaluator(series(count, wave), setup.thresholds)
                    self.assertTrue(0.0 <= result.quality <= 100.0 and not math.isnan(result.quality), result.quality)


if __name__ == "__main__":
    unittest.main()
