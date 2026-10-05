from __future__ import annotations

import math
import unittest
from datetime import datetime, timedelta, timezone

from backend.schemas import Bar, iso_utc
from backend.setups import SETUPS

START = datetime(2025, 1, 6, 21, tzinfo=timezone.utc)


def build(rows):
    """rows: (open, high, low, close, volume)."""
    return [Bar(iso_utc(START + timedelta(days=i)), o, h, l, c, v, False) for i, (o, h, l, c, v) in enumerate(rows)]


def trend_then_range(trend_from=60.0, trend_to=50.0, trend_bars=30, range_bars=60, volume=1_000_000.0):
    rows = []
    previous = trend_from
    for i in range(trend_bars):
        close = trend_from + (trend_to - trend_from) * (i + 1) / trend_bars
        rows.append((previous, max(previous, close) + 0.3, min(previous, close) - 0.3, close, volume))
        previous = close
    for i in range(range_bars):
        close = 50.0 + 2.0 * math.sin((i + 1) * 2 * math.pi / 10)
        rows.append((previous, max(previous, close) + 0.3, min(previous, close) - 0.3, close, volume))
        previous = close
    return rows


def uptrend(bars=80, start=40.0, step=0.25, volume=1_000_000.0, wiggle=0.6):
    rows = []
    previous = start
    for i in range(bars):
        close = start + step * i + wiggle * math.sin(i)
        rows.append((previous, max(previous, close) + 0.3, min(previous, close) - 0.3, close, volume))
        previous = close
    return rows


def run(setup_id, rows):
    setup = SETUPS[setup_id]
    return setup.evaluator(build(rows), setup.thresholds)


class SpringUpthrustTests(unittest.TestCase):
    def test_low_volume_spring_candidate_matches(self):
        rows = trend_then_range()
        rows.append((48.2, 48.6, 47.2, 48.5, 600_000.0))
        result = run("vsa_spring", rows)
        self.assertTrue(result.matched, {k: v for k, v in result.evidence.items() if v is False})
        self.assertEqual(result.evidence["event_status"], "candidate")
        self.assertEqual(result.evidence["volume_character"], "low_volume")
        self.assertIn("spring_low", result.evidence["levels"])

    def test_spring_confirmed_by_later_bars(self):
        rows = trend_then_range()
        rows.append((48.2, 48.6, 47.2, 48.0, 1_000_000.0))
        rows.append((48.0, 49.0, 47.9, 48.9, 900_000.0))
        rows.append((48.9, 49.6, 48.8, 49.5, 900_000.0))
        result = run("vsa_spring", rows)
        self.assertTrue(result.matched, result.evidence)
        self.assertEqual(result.evidence["event_status"], "confirmed")
        self.assertEqual(result.evidence["bars_since_event"], 2)

    def test_spring_invalidated_by_new_low_or_deep_break(self):
        # A lower low after a spring is itself the newest undercut, so invalidation shows up as depth or a failed reclaim.
        deep = trend_then_range()
        deep.append((48.2, 48.4, 40.0, 48.1, 1_000_000.0))
        result = run("vsa_spring", deep)
        self.assertFalse(result.matched)
        self.assertFalse(result.evidence["shallow_penetration"])
        breakdown = trend_then_range()
        breakdown.append((48.2, 48.4, 47.0, 47.2, 2_000_000.0))
        result = run("vsa_spring", breakdown)
        self.assertFalse(result.matched)
        self.assertFalse(result.evidence["closed_back_above_support"])

    def test_spring_requires_a_range_not_a_trend(self):
        rows = [(r[0] - 30 + i * 0.6, r[1] - 30 + i * 0.6, r[2] - 30 + i * 0.6, r[3] - 30 + i * 0.6, r[4]) for i, r in enumerate(uptrend(70, step=0.0, wiggle=0.0))]
        rows.append((rows[-1][3], rows[-1][3] + 0.5, rows[-1][3] - 40, rows[-1][3] + 0.2, 500_000.0))
        result = run("vsa_spring", rows)
        self.assertFalse(result.matched)

    def test_upthrust_mirrors_spring(self):
        rows = trend_then_range(trend_from=40.0, trend_to=50.0)
        rows.append((51.8, 52.8, 51.3, 51.4, 1_800_000.0))
        result = run("vsa_upthrust", rows)
        self.assertTrue(result.matched, {k: v for k, v in result.evidence.items() if v is False})
        self.assertEqual(result.side, "short")
        self.assertIn("upthrust_high", result.evidence["levels"])


class OtherWyckoffEventTests(unittest.TestCase):
    def test_quiet_test_after_spring(self):
        rows = trend_then_range()
        rows.append((48.2, 48.6, 47.2, 48.5, 1_500_000.0))
        rows.append((48.5, 49.5, 48.4, 49.4, 1_000_000.0))
        rows.append((49.4, 49.8, 48.9, 49.0, 900_000.0))
        rows.append((49.0, 49.1, 47.9, 48.4, 500_000.0))
        result = run("vsa_test", rows)
        self.assertTrue(result.matched, {k: v for k, v in result.evidence.items() if v is False})
        self.assertEqual(result.evidence["bars_since_spring"], 3)
        loud = rows[:-1] + [(49.0, 49.1, 47.9, 48.4, 2_500_000.0)]
        self.assertFalse(run("vsa_test", loud).evidence["low_volume"])

    def test_shakeout_in_uptrend(self):
        rows = uptrend(80)
        last = rows[-1][3]
        rows.append((last, last + 0.3, last - 4.0, last - 0.5, 2_500_000.0))
        result = run("vsa_shakeout", rows)
        self.assertTrue(result.matched, {k: v for k, v in result.evidence.items() if v is False})

    def test_selling_climax_after_decline(self):
        rows = [(r[0], r[1], r[2], r[3], r[4]) for r in uptrend(60, start=80.0, step=-0.1, wiggle=0.2)]
        previous = rows[-1][3]
        for i in range(20):
            close = previous * 0.99
            rows.append((previous, previous + 0.2, close - 0.2, close, 1_000_000.0))
            previous = close
        rows.append((previous, previous + 0.3, previous - 4.0, previous - 1.5, 4_000_000.0))
        result = run("vsa_climax", rows)
        self.assertTrue(result.matched, {k: v for k, v in result.evidence.items() if v is False})
        self.assertEqual(result.evidence["climax_type"], "selling_climax")
        self.assertEqual(result.side, "long")

    def test_effort_vs_result_absorption(self):
        rows = [(r[0], r[1], r[2], r[3], r[4]) for r in uptrend(50, start=70.0, step=-0.4, wiggle=0.1)]
        last = rows[-1][3]
        rows.append((last, last + 0.2, last - 0.2, last - 0.05, 3_000_000.0))
        result = run("vsa_effort_vs_result", rows)
        self.assertTrue(result.matched, {k: v for k, v in result.evidence.items() if v is False})
        self.assertEqual(result.evidence["absorption_type"], "demand_absorbing_supply")

    def test_no_supply_needs_uptrend_context(self):
        rows = uptrend(80, wiggle=0.0)
        rows += [(rows[-1][3], rows[-1][3] + 0.3, rows[-1][3] - 1.2, rows[-1][3] - 1.0, 1_200_000.0)]
        rows += [(rows[-1][3], rows[-1][3] + 0.3, rows[-1][3] - 1.2, rows[-1][3] - 1.0, 1_100_000.0)]
        last = rows[-1][3]
        rows.append((last, last + 0.1, last - 0.2, last - 0.15, 400_000.0))
        result = run("vsa_no_supply", rows)
        self.assertTrue(result.matched, {k: v for k, v in result.evidence.items() if v is False})
        down = [(140 - r[0], 140 - r[2], 140 - r[1], 140 - r[3], r[4]) for r in uptrend(80, wiggle=0.0)]
        last = down[-1][3]
        down.append((last, last + 0.1, last - 0.2, last - 0.15, 400_000.0))
        self.assertFalse(run("vsa_no_supply", down).evidence["uptrend_context"])

    def test_stopping_volume_after_decline(self):
        rows = uptrend(40, start=60.0, step=-0.3, wiggle=0.1)
        last = rows[-1][3]
        rows.append((last, last + 0.5, last - 2.5, last - 0.8, 2_500_000.0))
        result = run("vsa_stopping_volume", rows)
        self.assertTrue(result.matched, {k: v for k, v in result.evidence.items() if v is False})

    def test_levels_never_use_the_event_bar_or_later(self):
        rows = trend_then_range()
        rows.append((48.2, 48.6, 47.2, 48.5, 600_000.0))
        base = run("vsa_spring", rows).evidence["range_support"]
        self.assertGreater(base, 47.2)
        self.assertAlmostEqual(base, min(r[2] for r in rows[-31:-1]), places=4)


if __name__ == "__main__":
    unittest.main()
