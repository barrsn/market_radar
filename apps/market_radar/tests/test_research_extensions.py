from __future__ import annotations

import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from backend.cross_section import breadth_snapshot, rs_ratings
from backend.filters import evaluate, parse_filter
from backend.schemas import Bar, ScanRequest, iso_utc
from backend.server import AppContext
from backend.setups import PACK_MEMBERS, SETUPS

ROOT = Path(__file__).resolve().parents[1]
AS_OF = "2026-07-30T14:00:00Z"


def path_bars(waypoints, volumes=None, start=datetime(2025, 1, 6, 21, tzinfo=timezone.utc)):
    """Daily bars whose closes interpolate linearly between (index, price) waypoints."""
    closes = []
    for (i0, p0), (i1, p1) in zip(waypoints, waypoints[1:]):
        for index in range(i0, i1):
            closes.append(p0 + (p1 - p0) * (index - i0) / (i1 - i0))
    closes.append(waypoints[-1][1])
    bars = []
    for index, close in enumerate(closes):
        volume = volumes(index) if volumes else 1_000_000.0
        previous = closes[index - 1] if index else close
        bars.append(Bar(iso_utc(start + timedelta(days=index)), previous, max(previous, close) + 0.2, min(previous, close) - 0.2, close, volume, False))
    return bars


def rising(count, start_price, step, volume=1_000_000.0):
    return path_bars([(0, start_price), (count - 1, start_price + step * (count - 1))], lambda _: volume)


class FilterExpressionTests(unittest.TestCase):
    def test_parses_clauses_and_evidence_fields(self):
        clauses = parse_filter("rs_rating >= 80 AND evidence.trend_ok == true and relative_volume > 1.5")
        self.assertEqual([c.text() for c in clauses], ["rs_rating >= 80", "evidence.trend_ok == true", "relative_volume > 1.5"])

    def test_rejects_unknown_fields_and_code(self):
        for expression in ("__import__('os') > 1", "price > 1 or price < 2", "secret > 1", "row.price > 1", "price >= abc", "trend_ok > true", "x" * 401):
            with self.subTest(expression=expression[:40]), self.assertRaises(ValueError):
                parse_filter(expression)

    def test_missing_or_null_fields_fail_closed(self):
        clauses = parse_filter("rs_rating >= 10 and evidence.volume_dry_up == true")
        self.assertEqual(len(evaluate(clauses, {"rs_rating": None, "evidence": {}})), 2)
        self.assertEqual(evaluate(clauses, {"rs_rating": 50, "evidence": {"volume_dry_up": True}}), [])
        self.assertEqual(evaluate(parse_filter("rs_rating >= 1"), {"rs_rating": True}), ["rs_rating >= 1"])

    def test_request_validates_filter(self):
        base = {"setup_id": "nr4", "timeframe": "1d", "universe_id": "demo"}
        self.assertEqual(ScanRequest.from_dict({**base, "filter_expression": "  price > 5 "}).filter_expression, "price > 5")
        self.assertIsNone(ScanRequest.from_dict({**base, "filter_expression": "   "}).filter_expression)
        for bad in ("price >> 5", 5):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ScanRequest.from_dict({**base, "filter_expression": bad})


class CrossSectionTests(unittest.TestCase):
    def test_rs_rating_orders_by_weighted_momentum(self):
        bars = {f"S{step}": rising(260, 50.0, step / 100) for step in range(10)}
        ratings, meta = rs_ratings(bars)
        self.assertEqual(meta["status"], "ok")
        self.assertEqual(ratings["S0"]["rs_rating"], 1)
        self.assertEqual(ratings["S9"]["rs_rating"], 99)
        ordered = [ratings[f"S{step}"]["rs_rating"] for step in range(10)]
        self.assertEqual(ordered, sorted(ordered))

    def test_rs_ties_share_a_rating_and_small_samples_are_withheld(self):
        bars = {name: rising(100, 50.0, 0.1) for name in ("A", "B", "C", "D", "E")}
        ratings, _ = rs_ratings(bars)
        self.assertEqual({item["rs_rating"] for item in ratings.values()}, {50})
        ratings, meta = rs_ratings({"A": rising(100, 50.0, 0.1)})
        self.assertEqual((ratings, meta["status"]), ({}, "insufficient_sample"))
        self.assertEqual(rs_ratings({f"S{i}": rising(40, 50.0, 0.1) for i in range(8)})[1]["sample_size"], 0)

    def test_breadth_regime_labels(self):
        up = {f"U{i}": rising(260, 50.0, 0.1) for i in range(20)}
        down = {f"D{i}": rising(260, 80.0, -0.1) for i in range(20)}
        self.assertEqual(breadth_snapshot(up)["regime"], "broad_participation")
        self.assertEqual(breadth_snapshot(up)["new_52w_highs"], 20)
        self.assertEqual(breadth_snapshot(down)["regime"], "weak_participation")
        self.assertEqual(breadth_snapshot({**up, **down})["regime"], "mixed_participation")
        self.assertEqual(breadth_snapshot(dict(list(up.items())[:5]))["regime"], "insufficient_sample")


class PatternSetupTests(unittest.TestCase):
    def evaluate(self, setup_id, bars):
        setup = SETUPS[setup_id]
        return setup.evaluator(bars, setup.thresholds)

    def test_vcp_matches_contracting_base(self):
        waypoints = [(0, 50), (140, 100), (160, 80), (180, 99), (195, 90), (210, 98.5), (222, 95), (234, 97.5), (251, 96.8)]
        bars = path_bars(waypoints, lambda i: 500_000.0 if i >= 242 else 1_000_000.0)
        result = self.evaluate("vcp", bars)
        self.assertTrue(result.matched, result.evidence)
        self.assertEqual(len(result.evidence["contraction_depths"]), 3)
        flat = path_bars([(0, 50), (140, 100), (251, 60)])
        failed = self.evaluate("vcp", flat)
        self.assertFalse(failed.matched)
        self.assertFalse(failed.evidence["trend_ok"])

    def test_weeks_tight_matches_flat_weekly_closes(self):
        rise = [(0, 40.0), (100, 80.0)]
        bars = path_bars(rise + [(139, 80.0)])
        bars[-1] = Bar(bars[-1].timestamp, 80.0, 80.5, 79.9, 80.3, bars[-1].volume, False)
        result = self.evaluate("three_weeks_tight", bars)
        self.assertTrue(result.matched, result.evidence)
        self.assertGreaterEqual(result.evidence["weeks_tight"], 3)

    def test_high_tight_flag_matches_pole_and_quiet_flag(self):
        bars = path_bars([(0, 20.0), (30, 20.0), (70, 42.0), (80, 38.0)], lambda i: 800_000.0 if i > 70 else 2_000_000.0)
        result = self.evaluate("high_tight_flag", bars)
        self.assertTrue(result.matched, result.evidence)
        self.assertTrue(3 <= result.evidence["flag_bars"] <= 25)

    def test_composite_rating_is_excluded_from_pack(self):
        self.assertNotIn("technical_rating", PACK_MEMBERS)
        self.assertIn("vcp", PACK_MEMBERS)


class ScanIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = AppContext(ROOT, Path(self.tmp.name), "test", True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_scan_reports_rs_breadth_and_near_misses(self):
        request = ScanRequest("vcp", "1d", "demo", "demo", 100, 0, "rs_rating", AS_OF)
        result, _ = self.app.engine.run(request, threading.Event())
        self.assertEqual(result["schema_version"], "1.3.0")
        self.assertEqual(result["relative_strength"]["status"], "ok")
        self.assertIn(result["breadth"]["regime"], {"broad_participation", "mixed_participation", "weak_participation"})
        self.assertTrue(result["near_misses"])
        qualities = [item["setup_quality"] for item in result["near_misses"]]
        self.assertEqual(qualities, sorted(qualities, reverse=True))
        self.assertTrue(all(item["failed_rules"] for item in result["near_misses"]))

    def test_filter_removes_rows_and_is_disclosed(self):
        base = ScanRequest("opportunity_radar", "1d", "demo", "demo", 100, 0, "setup_quality", AS_OF)
        unfiltered, _ = self.app.engine.run(base, threading.Event())
        self.assertTrue(all(1 <= row["rs_rating"] <= 99 for row in unfiltered["rows"]))
        filtered_request = ScanRequest("opportunity_radar", "1d", "demo", "demo", 100, 0, "rs_rating", AS_OF, filter_expression="rs_rating >= 50")
        filtered, _ = self.app.engine.run(filtered_request, threading.Event())
        self.assertTrue(all(row["rs_rating"] >= 50 for row in filtered["rows"]))
        self.assertEqual(filtered["filter"]["excluded_count"], unfiltered["matched_count"] - filtered["matched_count"])
        self.assertEqual(filtered["exclusions"].get("filter_not_met", 0), filtered["filter"]["excluded_count"])
        for row in unfiltered["rows"]:
            self.assertIn("DEMO", row["dq_flags"])
            self.assertIn("rs_change_5", row)
            self.assertIn("sector", row)
        self.assertIn("pct_above_sma20", unfiltered["breadth"])
        ratings = [row["rs_rating"] for row in filtered["rows"]]
        self.assertEqual(ratings, sorted(ratings, reverse=True))


if __name__ == "__main__":
    unittest.main()
