from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from backend.intraday import session_bars, session_vwap
from backend.schemas import Bar, iso_utc
from backend.setups import SETUPS

UTC = timezone.utc
# 2026-09-15 is a Tuesday in EDT: 09:30 New York = 13:30 UTC.
OPEN = datetime(2026, 9, 15, 13, 30, tzinfo=UTC)


def bars_5m(prices, volumes=None, start=OPEN, previous_day=24):
    rows = []
    # a short tail of the previous session so the scanner has history
    for i in range(previous_day):
        ts = start - timedelta(days=1) + timedelta(minutes=5 * (78 - previous_day + i))
        rows.append(Bar(iso_utc(ts), 100, 100.3, 99.7, 100, 1000, False))
    for i, price in enumerate(prices):
        previous = prices[i - 1] if i else price
        volume = volumes[i] if volumes else 1000
        rows.append(Bar(iso_utc(start + timedelta(minutes=5 * i)), previous, max(previous, price) + 0.1, min(previous, price) - 0.1, price, volume, False))
    return rows


def run(setup_id, bars):
    setup = SETUPS[setup_id]
    return setup.evaluator(bars, setup.thresholds)


class OpeningRangeTests(unittest.TestCase):
    def test_session_filter_uses_new_york_date(self):
        bars = bars_5m([100] * 10)
        self.assertEqual(len(session_bars(bars)), 10)

    def test_first_close_above_range_matches(self):
        prices = [100, 100.5, 99.8, 100.2, 100.4, 99.9] + [100.1] * 14 + [101.2]
        volumes = [1000] * 20 + [3000]
        result = run("opening_range_breakout", bars_5m(prices, volumes))
        self.assertTrue(result.matched, {k: v for k, v in result.evidence.items() if v is False})
        self.assertEqual(result.side, "long")
        self.assertIn("OR high", result.evidence["levels"])

    def test_second_break_is_not_a_first_break(self):
        prices = [100, 100.5, 99.8, 100.2, 100.4, 99.9] + [101.0, 100.1] + [100.1] * 12 + [101.2]
        result = run("opening_range_breakout", bars_5m(prices, [1000] * 20 + [3000]))
        self.assertFalse(result.matched)
        self.assertFalse(result.evidence["first_break"])

    def test_no_signal_inside_the_opening_range_window(self):
        result = run("opening_range_breakout", bars_5m([100, 100.5, 101, 102], previous_day=30))
        self.assertFalse(result.matched)
        self.assertEqual(result.exclusion, "opening_range_not_ready")

    def test_daily_bars_are_rejected(self):
        daily = [Bar(iso_utc(OPEN + timedelta(days=i)), 1, 2, 0.5, 1.5, 10, False) for i in range(40)]
        self.assertEqual(run("opening_range_breakout", daily).exclusion, "insufficient_history")
        self.assertNotIn("1d", SETUPS["opening_range_breakout"].supported_timeframes)


class VwapTests(unittest.TestCase):
    def test_vwap_is_cumulative_typical_price(self):
        session = [Bar("2026-09-15T13:30:00Z", 10, 12, 8, 10, 100, False), Bar("2026-09-15T13:35:00Z", 10, 14, 10, 12, 300, False)]
        self.assertAlmostEqual(session_vwap(session)[-1], (10 * 100 + 12 * 300) / 400)

    def test_reclaim_after_bars_below(self):
        prices = [100, 99.5, 99, 98.8, 98.7, 98.9, 99.0, 100.6]
        result = run("vwap_reclaim", bars_5m(prices, [1000] * 7 + [2500]))
        self.assertTrue(result.matched, {k: v for k, v in result.evidence.items() if v is False})
        self.assertEqual(result.side, "long")

    def test_rejection_is_short(self):
        prices = [100, 100.5, 101, 101.2, 101.3, 101.1, 101.0, 99.4]
        result = run("vwap_reclaim", bars_5m(prices, [1000] * 7 + [2500]))
        self.assertTrue(result.matched, {k: v for k, v in result.evidence.items() if v is False})
        self.assertEqual(result.side, "short")


if __name__ == "__main__":
    unittest.main()
