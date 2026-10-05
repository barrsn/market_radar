from __future__ import annotations

import math
import unittest
from datetime import datetime, timedelta, timezone

from backend.patterns import weinstein_stage
from backend.schemas import Bar, iso_utc
from backend.setups import PACK_MEMBERS, SETUPS

START = datetime(2024, 1, 2, 21, tzinfo=timezone.utc)


def path(waypoints, volume=lambda i: 1_000_000.0, wiggle=0.0):
    closes = []
    for (i0, p0), (i1, p1) in zip(waypoints, waypoints[1:]):
        for i in range(i0, i1):
            closes.append(p0 + (p1 - p0) * (i - i0) / (i1 - i0))
    closes.append(waypoints[-1][1])
    bars = []
    for i, c in enumerate(closes):
        c = c + wiggle * math.sin(i / 2)
        prev = bars[-1].close if bars else c
        bars.append(Bar(iso_utc(START + timedelta(days=i)), prev, max(prev, c) * 1.002, min(prev, c) * 0.998, c, volume(i), False))
    return bars


def run(setup_id, bars):
    setup = SETUPS[setup_id]
    return setup.evaluator(bars, setup.thresholds)


def failed(result):
    return {k: v for k, v in result.evidence.items() if v is False}


class StageTests(unittest.TestCase):
    def test_stage_classification(self):
        up = [50 + i * 0.2 for i in range(300)]
        down = [110 - i * 0.2 for i in range(300)]
        self.assertEqual(weinstein_stage(up)[0], 2)
        self.assertEqual(weinstein_stage(down)[0], 4)
        self.assertEqual(weinstein_stage([50.0] * 100)[0], 0)

    def test_stage_two_breakout(self):
        downtrend = path([(0, 80), (299, 50), (300, 51)], volume=lambda i: 3_000_000.0 if i == 300 else 1_000_000.0)
        self.assertFalse(run("stage_two_breakout", downtrend).evidence["above_non_falling_ma150"])
        # long decline, then a base, then a breakout that turns the 150-day average up
        bars = path([(0, 80), (100, 50), (280, 51), (299, 51), (300, 55)], volume=lambda i: 3_000_000.0 if i == 300 else 1_000_000.0)
        result = run("stage_two_breakout", bars)
        self.assertTrue(result.matched, failed(result))
        self.assertIn(result.evidence["stage"], (1, 2))
        self.assertEqual(result.evidence["prior_stage"], 1)
        quiet = bars[:-1] + [Bar(bars[-1].timestamp, bars[-1].open, bars[-1].high, bars[-1].low, bars[-1].close, 900_000.0, False)]
        self.assertFalse(run("stage_two_breakout", quiet).evidence["volume_expansion"])


class BasePatternTests(unittest.TestCase):
    def test_cup_with_handle(self):
        waypoints = [(0, 60), (80, 100), (110, 72), (140, 72), (170, 99), (180, 94), (188, 97)]
        bars = path(waypoints, volume=lambda i: 700_000.0 if i > 170 else 1_000_000.0)
        bars = path([(0, 40), (60, 60)]) [:-1] + bars  # prior advance into the left rim
        bars = [Bar(iso_utc(START + timedelta(days=i)), b.open, b.high, b.low, b.close, b.volume, False) for i, b in enumerate(bars)]
        result = run("cup_with_handle", bars)
        self.assertTrue(result.matched, failed(result))
        self.assertAlmostEqual(result.evidence["cup_depth"], 0.28, delta=0.02)
        self.assertIn("pivot", result.evidence["levels"])

    def test_v_shaped_or_deep_cup_rejected(self):
        deep = path([(0, 40), (60, 60), (140, 100), (170, 25), (200, 99), (215, 95)])
        result = run("cup_with_handle", deep)
        self.assertFalse(result.matched)
        self.assertFalse(result.evidence["cup_depth_ok"])

    def test_double_bottom(self):
        bars = path([(0, 70), (30, 60), (50, 50), (65, 58), (80, 50.5), (95, 58.5)])
        result = run("double_bottom", bars)
        self.assertTrue(result.matched, failed(result))
        uneven = path([(0, 70), (30, 60), (50, 50), (65, 58), (80, 44), (95, 58.5)])
        self.assertFalse(run("double_bottom", uneven).matched)


class TrendSignalTests(unittest.TestCase):
    def test_psar_flip_detects_reversal_side(self):
        bars = path([(0, 100), (40, 80), (41, 86)])
        result = run("psar_flip", bars)
        self.assertTrue(result.matched, failed(result))
        self.assertEqual(result.side, "long")
        self.assertFalse(run("psar_flip", path([(0, 100), (60, 80)])).matched)

    def test_aroon_cross(self):
        bars = path([(0, 100), (30, 80), (40, 81), (41, 90)])
        result = run("aroon_cross", bars)
        self.assertTrue(result.matched, failed(result))
        self.assertEqual(result.evidence["aroon_up"], 100.0)

    def test_ichimoku_cloud_break(self):
        bars = path([(0, 100), (60, 80), (90, 82), (91, 95)])
        result = run("ichimoku_bull", bars)
        self.assertTrue(result.evidence["tenkan_above_kijun"] or result.evidence["above_cloud"])
        uptrend = path([(0, 50), (120, 110)])
        self.assertFalse(run("ichimoku_bull", uptrend).evidence["fresh_cross_or_break"])

    def test_volume_dry_up(self):
        bars = path([(0, 50), (80, 70), (100, 70.5)], volume=lambda i: 300_000.0 if i == 100 else 1_000_000.0 + (i % 7) * 10_000)
        result = run("volume_dry_up", bars)
        self.assertTrue(result.matched, failed(result))

    def test_catalog_membership(self):
        for setup_id in ("stage_two_breakout", "cup_with_handle", "double_bottom", "ichimoku_bull", "aroon_cross", "psar_flip", "volume_dry_up"):
            self.assertIn(setup_id, PACK_MEMBERS)
            self.assertIn("partial_bar", SETUPS[setup_id].exclusion_rules)


if __name__ == "__main__":
    unittest.main()
