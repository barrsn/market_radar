"""Whole-market daily close history tier: parsing, refresh, persistence and RS features.

No network: every test injects a fake spark endpoint and a fixed clock."""
from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend import close_history as ch  # noqa: E402
from backend.feature_snapshot import (  # noqa: E402
    FEATURE_REGISTRY, balanced_rs_ratings, build_snapshot, percentile_ratings_1_99,
)
from backend.hot_lists import HOT_LIST_REGISTRY  # noqa: E402
from backend.market_calendar import is_trading_day  # noqa: E402

# Thursday 2026-12-03 15:00 UTC: the regular session is open, so 12-03 is partial and
# the last COMPLETED session is Wednesday 2026-12-02.
NOW = datetime(2026, 12, 3, 15, 0, tzinfo=timezone.utc)


def trading_days(end: date, count: int) -> list[date]:
    out, day = [], end
    while len(out) < count:
        if is_trading_day(day):
            out.append(day)
        day -= timedelta(days=1)
    return list(reversed(out))


def epoch(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, 14, 30, tzinfo=timezone.utc).timestamp())


def spark_item(symbol: str, days: list[date], closes: list) -> dict:
    return {"symbol": symbol, "response": [{"timestamp": [epoch(d) for d in days],
                                            "indicators": {"quote": [{"close": closes}]}}]}


class FakeSpark:
    """Serves a deterministic close series per symbol; records every request."""

    def __init__(self, series: dict[str, dict[date, float]], fail: bool = False):
        self.series = series
        self.fail = fail
        self.calls: list[tuple[str, list[str]]] = []

    def __call__(self, url: str) -> dict:
        query = parse_qs(urlparse(url).query)
        symbols = query["symbols"][0].split(",")
        range_ = query["range"][0]
        self.calls.append((range_, symbols))
        if self.fail:
            raise RuntimeError("http 503")
        keep = 5 if range_ == "5d" else 10_000
        items = []
        for symbol in symbols:
            data = self.series.get(symbol)
            if not data:
                continue
            days = sorted(data)[-keep:]
            items.append(spark_item(symbol, days, [data[d] for d in days]))
        return {"spark": {"result": items}}


def ramp(days: list[date], start: float, step: float) -> dict[date, float]:
    return {d: start + step * i for i, d in enumerate(days)}


class ParseSparkTests(unittest.TestCase):
    def test_drops_null_nonpositive_and_partial_and_keeps_last_duplicate(self):
        days = trading_days(date(2026, 12, 3), 4)  # ..., 12-02, 12-03 (partial at NOW)
        payload = {"spark": {"result": [spark_item("ABC", [days[0], days[1], days[1], days[2], days[3]],
                                                   [10.0, None, 11.5, -1.0, 99.0])]}}
        out = ch.parse_spark(payload, NOW)
        self.assertEqual(out["ABC"], [(days[0].toordinal(), 10.0), (days[1].toordinal(), 11.5)])

    def test_garbage_payload_is_empty_not_an_error(self):
        self.assertEqual(ch.parse_spark({}, NOW), {})
        self.assertEqual(ch.parse_spark({"spark": {"result": [{"symbol": "X"}]}}, NOW), {})


class CloseHistoryRefreshTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "closes.json.gz"
        self.days = trading_days(date(2026, 12, 2), 300)

    def tearDown(self):
        self.tmp.cleanup()

    def history(self, fake, now=NOW):
        return ch.CloseHistory(self.path, fetch_json=fake, workers=2, per_minute=6000, clock=lambda: now)

    def test_full_refresh_serves_only_series_ending_at_the_completed_session(self):
        fake = FakeSpark({
            "AAA": ramp(self.days, 10.0, 0.1),
            "BRK-B": ramp(self.days, 100.0, 0.5),          # dotted symbol, Yahoo dash form
            "OLD": ramp(self.days[:-3], 5.0, 0.01),         # stopped trading 3 sessions ago
        })
        history = self.history(fake)
        self.assertIsNone(history.closes_if_current(["AAA"]))  # nothing fetched yet
        self.assertTrue(history.refresh(["AAA", "BRK.B", "OLD", "NONE"]))
        self.assertEqual({r for r, _ in fake.calls}, {"2y"})
        closes = history.closes_if_current(["AAA", "BRK.B", "OLD", "NONE"])
        self.assertEqual(set(closes), {"AAA", "BRK.B"})  # stale and missing are absent, not zero
        self.assertEqual(len(closes["AAA"]), min(len(self.days), ch.KEEP_SESSIONS))
        self.assertAlmostEqual(closes["AAA"][-1], 10.0 + 0.1 * 299)
        self.assertEqual(history.status()["state"], "ready")
        self.assertEqual(history.status()["session"], "2026-12-02")

    def test_cache_from_an_older_session_is_not_served_as_current(self):
        fake = FakeSpark({"AAA": ramp(self.days[:-1], 10.0, 0.1)})
        earlier = datetime(2026, 12, 2, 15, 0, tzinfo=timezone.utc)  # last completed: 12-01
        self.history(fake, now=earlier).refresh(["AAA"])
        later = self.history(fake)  # reloads from disk, but the session has moved on
        self.assertIsNone(later.closes_if_current(["AAA"]))
        self.assertEqual(later.status()["state"], "stale")

    def test_incremental_refresh_appends_and_split_triggers_full_refetch(self):
        earlier = datetime(2026, 12, 2, 15, 0, tzinfo=timezone.utc)
        base = {"AAA": ramp(self.days[:-1], 10.0, 0.1), "SPLT": ramp(self.days[:-1], 200.0, 1.0)}
        self.history(FakeSpark(base), now=earlier).refresh(["AAA", "SPLT"])

        # Next day: AAA simply gains a session; SPLT did a 2:1 split, so Yahoo re-adjusted
        # its WHOLE history -- the overlapping closes no longer match the cache.
        after = {"AAA": ramp(self.days, 10.0, 0.1), "SPLT": {d: v / 2.0 for d, v in ramp(self.days, 200.0, 1.0).items()}}
        fake = FakeSpark(after)
        history = self.history(fake)
        self.assertTrue(history.refresh(["AAA", "SPLT"]))
        ranges = [(r, tuple(s)) for r, s in fake.calls]
        self.assertIn(("5d", ("AAA", "SPLT")), ranges)
        self.assertIn(("2y", ("SPLT",)), ranges)
        closes = history.closes_if_current(["AAA", "SPLT"])
        self.assertAlmostEqual(closes["AAA"][-1], 10.0 + 0.1 * 299)
        # Spliced series would show a fake -50% day; the refetched one is smooth.
        self.assertAlmostEqual(closes["SPLT"][-1] / closes["SPLT"][-2], (200.0 + 299) / (200.0 + 298), places=9)
        self.assertEqual(history.status()["split_refetches"], 1)
        self.assertEqual(history.status()["mode"], "incremental")

    def test_circuit_opens_and_keeps_last_good_data(self):
        earlier = datetime(2026, 12, 2, 15, 0, tzinfo=timezone.utc)
        self.history(FakeSpark({"AAA": ramp(self.days[:-1], 10.0, 0.1)}), now=earlier).refresh(["AAA"])
        failing = FakeSpark({}, fail=True)
        history = self.history(failing)
        symbols = [f"S{i}" for i in range(200)]  # 10 batches -> circuit opens after 5 failures
        self.assertFalse(history.refresh(symbols))
        self.assertEqual(history.status()["state"], "failed")
        self.assertLess(len(failing.calls), 10)
        self.assertIsNone(history.closes_if_current(["AAA"]))  # old session is never served as current

    def test_refresh_async_runs_once_and_calls_back(self):
        fake = FakeSpark({"AAA": ramp(self.days, 10.0, 0.1)})
        history = self.history(fake)
        done = []
        self.assertTrue(history.refresh_async(["AAA"], on_ready=lambda: done.append(True)))
        history._thread.join(10)
        self.assertEqual(done, [True])
        self.assertFalse(history.refresh_async(["AAA"]))  # already current: no new network work


class BalancedRsRatingTests(unittest.TestCase):
    def test_rating_formula_bounds_and_ties(self):
        ratings = percentile_ratings_1_99({"a": 1.0, "b": 2.0, "c": 2.0, "d": 3.0, "e": 4.0})
        self.assertEqual(ratings["a"], 1)
        self.assertEqual(ratings["e"], 99)
        self.assertEqual(ratings["b"], ratings["c"])
        self.assertEqual(percentile_ratings_1_99({"a": 1.0, "b": 2.0}), {})  # below MIN_RANK_SAMPLE

    def test_orders_by_trend_and_excludes_short_history(self):
        closes = {f"S{k}": [100.0 * (1.0 + 0.001 * k) ** i for i in range(260)] for k in range(1, 8)}
        closes["YOUNG"] = [100.0 * 1.05 ** i for i in range(100)]  # strongest, but too young
        ratings = balanced_rs_ratings(closes, closes)
        self.assertNotIn("YOUNG", ratings)
        ordered = sorted(ratings, key=ratings.get)
        self.assertEqual(ordered, [f"S{k}" for k in range(1, 8)])
        self.assertEqual(ratings["S7"], 99.0)

    def test_prefix_invariance_no_lookahead(self):
        """A rating computed at session t must not change when later sessions are known
        and the series is cut back to t (only data up to t is ever used)."""
        full = {f"S{k}": [100.0 + k * ((-1) ** i) + i * (k - 4) * 0.05 for i in range(300)] for k in range(1, 9)}
        at_t = balanced_rs_ratings({s: v[:280] for s, v in full.items()}, full)
        with_future_then_cut = {s: (v[:280] + [999.0] * 20)[:280] for s, v in full.items()}
        self.assertEqual(at_t, balanced_rs_ratings(with_future_then_cut, full))


class SnapshotHistoryTierTests(unittest.TestCase):
    def quotes(self, symbols):
        return [{"symbol": s, "price": 10.0, "sector": "Technology" if i % 2 else "Energy",
                 "industry": "Software" if i % 2 else "Oil", "change_percent": 0.01, "volume": 1e6}
                for i, s in enumerate(symbols)]

    def test_history_tier_fills_rs_for_quote_only_rows(self):
        symbols = [f"S{k}" for k in range(10)]
        daily = {s: [100.0 * (1.0 + 0.002 * k) ** i for i in range(260)] for k, s in enumerate(symbols)}
        daily["SPY"] = [100.0 * 1.001 ** i for i in range(260)]
        snap = build_snapshot(self.quotes(symbols + ["NOHIST"]), {}, ("yahoo",), "2026-12-03T15:00:00Z", daily_closes=daily)
        row = snap.row_for("S9")
        expected = (daily["S9"][-1] / daily["S9"][-21] - 1.0) - (daily["SPY"][-1] / daily["SPY"][-21] - 1.0)
        self.assertAlmostEqual(row.get("rs_market"), round(expected, 6), places=6)
        self.assertEqual(row.get("feature_tier"), "history")
        self.assertIsNotNone(row.get("rs_sector"))
        self.assertIsNotNone(row.get("rs_rating_market"))
        self.assertIsNotNone(row.get("rs_percentile"))
        missing = snap.row_for("NOHIST")
        self.assertIsNone(missing.get("rs_market"))           # unknown, never zero
        self.assertIsNone(missing.get("rs_rating_market"))
        self.assertEqual(missing.get("feature_tier"), "quote")
        self.assertEqual(snap.metadata.coverage["close_history"].valid, 10)  # SPY is a benchmark here, not a row

    def test_without_history_the_new_field_stays_unknown(self):
        snap = build_snapshot(self.quotes(["A", "B"]), {}, ("yahoo",), "2026-12-03T15:00:00Z")
        self.assertIsNone(snap.row_for("A").get("rs_rating_market"))
        self.assertEqual(snap.row_for("A").get("feature_tier"), "quote")

    def test_registry_and_hot_list(self):
        self.assertEqual(FEATURE_REGISTRY["rs_rating_market"].source, "history")
        self.assertEqual(HOT_LIST_REGISTRY["rs_rating_leaders"].required_fields, ("rs_rating_market",))


class DiscontinuityGuardTests(unittest.TestCase):
    """Yahoo serves unadjusted reverse splits (measured: MKDW 1:20, TOPS 1:10, COSM 1:20)."""

    def test_unadjusted_reverse_split_is_excluded_from_rs_not_ranked_first(self):
        symbols = [f"S{k}" for k in range(8)]
        daily = {s: [100.0 * (1.0 + 0.001 * k) ** i for i in range(260)] for k, s in enumerate(symbols)}
        daily["SPY"] = [100.0] * 260
        daily["RSPLIT"] = [0.15] * 250 + [3.0] * 10       # 1:20 reverse split, unadjusted
        quotes = [{"symbol": s, "price": 1.0} for s in symbols + ["RSPLIT"]]
        snap = build_snapshot(quotes, {}, ("yahoo",), "2026-12-03T15:00:00Z", daily_closes=daily)
        row = snap.row_for("RSPLIT")
        self.assertIsNone(row.get("rs_market"))
        self.assertIsNone(row.get("rs_rating_market"))
        self.assertEqual(snap.metadata.coverage["close_history_discontinuity"].valid, 1)
        self.assertIsNotNone(snap.row_for("S7").get("rs_rating_market"))

    def test_threshold_boundaries(self):
        self.assertFalse(ch.has_price_discontinuity([10.0, 29.9, 10.0]))   # < x3 both ways
        self.assertTrue(ch.has_price_discontinuity([10.0, 30.1]))
        self.assertTrue(ch.has_price_discontinuity([30.1, 10.0]))
        self.assertFalse(ch.has_price_discontinuity([1.0, 10.0] + [10.0] * 300))  # outside window

    def test_bar_tier_flags_it_visibly(self):
        from backend.data_quality import bar_quality_flags
        from backend.schemas import Bar
        days = trading_days(date(2026, 12, 2), 30)
        closes = [0.15] * 20 + [3.0] * 10
        bars = [Bar(f"{d.isoformat()}T14:30:00Z", c, c, c, c, 1000.0, False) for d, c in zip(days, closes)]
        self.assertIn("PRICE_DISCONTINUITY", bar_quality_flags(bars, "1d"))
        smooth = [Bar(f"{d.isoformat()}T14:30:00Z", 10.0, 10.0, 10.0, 10.0, 1000.0, False) for d in days]
        self.assertNotIn("PRICE_DISCONTINUITY", bar_quality_flags(smooth, "1d"))


class ScannerGatingTests(unittest.TestCase):
    def test_only_yahoo_scans_touch_the_close_history(self):
        from backend.feature_snapshot import FeatureSnapshotStore
        from backend.scanner import ScanEngine

        class Recorder:
            def __init__(self):
                self.calls = []

            def closes_if_current(self, symbols):
                self.calls.append("closes")
                return None

            def refresh_async(self, symbols, on_ready=None):
                self.calls.append("refresh")
                return True

        recorder = Recorder()
        engine = ScanEngine(None, {}, None, "test", {}, FeatureSnapshotStore(), close_history=recorder)
        quotes = [{"symbol": "A", "price": 1.0}]
        for provider in ("local", "demo", "mixed", "tvremix"):
            engine._publish_snapshot(quotes, {}, provider, "2026-12-03T15:00:00Z", "1d", None)
        self.assertEqual(recorder.calls, [])
        engine._publish_snapshot(quotes, {}, "yahoo", "2026-12-03T15:00:00Z", "1d", None)
        self.assertEqual(recorder.calls, ["closes", "refresh"])


if __name__ == "__main__":
    unittest.main()
