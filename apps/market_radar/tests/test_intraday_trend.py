"""Intraday trend tooling: session-time features, the trend-day score, the trend-following
setups, the hot lists built on them, and the sub-daily snapshot fix (day-level fields were
read off the last 5-minute bar after an intraday scan). No network."""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import urlopen

from backend.feature_snapshot import (TREND_SCORE_WEIGHTS, build_snapshot, cumulative_volume_share,
                                      session_progress, trend_day_scores)
from backend.hot_lists import HOT_LIST_REGISTRY, run_hot_list
from backend.schemas import Bar, iso_utc
from backend.setups import SETUPS
from tests.test_intraday_setups import OPEN, bars_5m, run

ROOT = Path(__file__).resolve().parents[1]
UTC = timezone.utc
# 2026-12-03 is a Thursday (EST): 09:30 New York = 14:30 UTC.
MIDDAY = "2026-12-03T17:00:00Z"   # 12:00 ET, 150 minutes in
AFTER_CLOSE = "2026-12-03T22:00:00Z"


def quote(symbol, **extra):
    row = {"symbol": symbol, "price": 20.0, "quote_type": "EQUITY", "previous_close": 19.0, "open": 19.5,
           "day_high": 20.1, "day_low": 19.4, "volume": 2_000_000, "avg_volume": 1_000_000,
           "fifty_day_average": 18.0, "two_hundred_day_average": 16.0, "name": f"{symbol} Inc."}
    row.update(extra)
    return row


class SessionTimeTests(unittest.TestCase):
    def test_progress_regular_and_after_close(self):
        mid = session_progress(MIDDAY)
        self.assertEqual(mid["session"], "regular")
        self.assertAlmostEqual(mid["elapsed_pct"], 100 * 150 / 390, places=1)
        self.assertEqual(session_progress(AFTER_CLOSE)["elapsed_pct"], 100.0)

    def test_profile_is_monotonic_from_zero_to_one(self):
        shares = [cumulative_volume_share(m) for m in range(0, 391, 5)]
        self.assertEqual((shares[0], shares[-1]), (0.0, 1.0))
        self.assertTrue(all(b >= a for a, b in zip(shares, shares[1:])))
        # the open is heavy: the first half hour carries more than 1/13 of the day
        self.assertGreater(cumulative_volume_share(30), 30 / 390)

    def test_pace_scales_a_partial_day_and_is_unknown_in_the_first_minutes(self):
        snap = build_snapshot([quote("A", volume=450_000)], {}, ("yahoo",), MIDDAY)
        row = snap.rows[0]
        self.assertEqual(row.get("rel_volume"), 0.45)
        self.assertAlmostEqual(row.get("rvol_pace"), 0.45 / cumulative_volume_share(150), places=3)  # 1.125x pace
        early = build_snapshot([quote("A")], {}, ("yahoo",), "2026-12-03T14:40:00Z")  # 09:40 ET
        self.assertIsNone(early.rows[0].get("rvol_pace"))
        closed = build_snapshot([quote("A")], {}, ("yahoo",), AFTER_CLOSE)
        self.assertEqual(closed.rows[0].get("rvol_pace"), 2.0)  # full day: pace == rel volume


class TrendScoreTests(unittest.TestCase):
    def test_range_position_gap_held_and_scores(self):
        snap = build_snapshot([quote("UP"), quote("DN", price=18.6, open=18.9, day_high=19.0, day_low=18.5)], {}, ("yahoo",), MIDDAY)
        rows = {r.symbol: r for r in snap.rows}
        up, dn = rows["UP"], rows["DN"]
        self.assertAlmostEqual(up.get("range_position"), (20.0 - 19.4) / 0.7, places=3)
        self.assertAlmostEqual(up.get("gap_held_pct"), 200.0)  # 0.5 gap, +1.0 now: twice the gap
        self.assertGreater(up.get("trend_up_score"), 60)
        self.assertLess(up.get("trend_down_score"), 30)  # only the direction-neutral volume part
        self.assertGreater(dn.get("trend_down_score"), up.get("trend_down_score"))
        self.assertIsNone(dn.get("gap_held_pct") if abs(dn.get("gap_pct")) < 1 else None)

    def test_unknown_parts_carry_no_weight_and_core_parts_are_required(self):
        base = {"from_open_pct": 3.0, "range_position": 0.95, "change_pct": 5.0}
        up, _ = trend_day_scores({**base, "rvol_pace": 3.0, "rs_rating_market": 90, "trend_state": "UP"})
        self.assertEqual(up, 100.0)
        partial, _ = trend_day_scores(base)  # pace, RS, daily trend unknown: 60 of 100 weight known
        self.assertEqual(partial, 100.0)
        self.assertEqual(sum(TREND_SCORE_WEIGHTS.values()), 100)
        self.assertEqual(trend_day_scores({"range_position": 0.9}), (None, None))
        self.assertEqual(trend_day_scores({"from_open_pct": 1.0, "range_position": 0.9}), (None, None))  # 50 < 60 weight

    def test_score_is_recomputed_once_the_rs_rating_exists(self):
        quotes = [quote(f"S{k}") for k in range(6)]
        plain = build_snapshot(quotes, {}, ("yahoo",), MIDDAY).rows[0].get("trend_up_score")
        daily = {q["symbol"]: [100.0 + i * 0.01 * (k + 1) for i in range(275)] for k, q in enumerate(quotes)}
        daily["SPY"] = [100.0] * 275
        ratings = {0: {"S0": 10.0, "S1": 20.0, "S2": 30.0, "S3": 40.0, "S4": 50.0, "S5": 99.0}}
        rated = {r.symbol: r for r in build_snapshot(quotes, {}, ("yahoo",), MIDDAY, daily_closes=daily, rs_ratings_by_lag=ratings).rows}
        self.assertLess(rated["S0"].get("trend_up_score"), plain)   # a laggard loses credit it never had
        self.assertGreater(rated["S5"].get("trend_up_score"), rated["S0"].get("trend_up_score"))


class SubDailySnapshotTests(unittest.TestCase):
    """Before the fix a 5m row's previous_close was the previous 5-minute close."""

    def test_day_level_fields_do_not_come_from_the_last_5m_bar(self):
        prices = [100 + 0.1 * i for i in range(30)]
        bars = bars_5m(prices, previous_day=40)
        q = quote("X", price=prices[-1], previous_close=95.0, open=None, day_high=None, day_low=None,
                  fifty_two_week_high=150.0, fifty_two_week_low=50.0)
        as_of = iso_utc(OPEN + timedelta(minutes=150))
        row = build_snapshot([q], {"X": bars}, ("yahoo",), as_of, "5m").rows[0]
        self.assertAlmostEqual(row.get("change_pct"), (prices[-1] / 95.0 - 1) * 100, places=4)
        session = bars[40:]
        self.assertEqual(row.get("session_high"), max(b.high for b in session))
        self.assertEqual(row.get("session_low"), min(b.low for b in session))
        self.assertEqual(row.get("high_52w"), 150.0)                 # quote, not the max of 70 5m bars
        self.assertFalse(row.get("is_new_52w_high"))
        self.assertIsNone(row.get("is_new_20d_high"))                # 20 five-minute bars are not 20 days
        self.assertEqual(row.get("sma200"), 16.0)                     # the quote's 200-day average, not 5m bars

    def test_without_a_quote_the_prior_session_close_is_used(self):
        bars = bars_5m([101, 102, 103], previous_day=40)
        row = build_snapshot([], {"X": bars}, ("yahoo",), iso_utc(OPEN + timedelta(minutes=20)), "5m").rows[0]
        self.assertEqual(row.get("previous_close"), 100)
        self.assertAlmostEqual(row.get("change_pct"), 3.0)
        self.assertEqual(row.get("volume"), 3000.0)                   # session total, not one bar

    def test_vwap_uses_only_todays_session(self):
        bars = bars_5m([110] * 10, previous_day=40)  # yesterday at 100, today at 110
        row = build_snapshot([], {"X": bars}, ("yahoo",), iso_utc(OPEN + timedelta(minutes=60)), "5m").rows[0]
        self.assertGreater(row.get("vwap"), 108)


def trend_bars(direction=1, n=36, previous_day=48):
    prices = [100 + direction * 0.12 * i + (0.05 if i % 3 == 1 else 0) * direction for i in range(n)]
    return bars_5m(prices, previous_day=previous_day)


class TrendSetupTests(unittest.TestCase):
    def test_catalog_has_the_trend_setups_on_intraday_timeframes_only(self):
        for setup_id in ("vwap_trend_day", "intraday_trend_pullback", "hod_flag_break"):
            self.assertEqual(SETUPS[setup_id].supported_timeframes, ("5m", "15m"))
            self.assertEqual(SETUPS[setup_id].category, "Intraday")
            self.assertIn(setup_id, SETUPS["opportunity_radar"].pack_members)

    def test_vwap_trend_day_both_sides(self):
        up = run("vwap_trend_day", trend_bars(1))
        self.assertTrue(up.matched, up.evidence)
        self.assertEqual(up.side, "long")
        down = run("vwap_trend_day", trend_bars(-1))
        self.assertTrue(down.matched, down.evidence)
        self.assertEqual(down.side, "short")

    def test_vwap_trend_day_waits_for_the_first_hour_and_rejects_chop(self):
        early = run("vwap_trend_day", trend_bars(1, n=8))
        self.assertFalse(early.matched)
        self.assertEqual(early.exclusion, "trend_day_too_early")
        chop = run("vwap_trend_day", bars_5m([100 + (0.4 if i % 2 else -0.4) for i in range(36)], previous_day=48))
        self.assertFalse(chop.matched)

    def test_trend_pullback_fires_on_resumption_not_during_the_pullback(self):
        rise = [100 + 0.15 * i for i in range(24)]
        top = rise[-1]
        pullback = [top - 0.4, top - 0.8, top - 1.2]  # tags EMA20
        prices = rise + pullback
        during = run("intraday_trend_pullback", bars_5m(prices, previous_day=48))
        self.assertFalse(during.evidence.get("resumed"))
        resumed = run("intraday_trend_pullback", bars_5m(prices + [top - 0.6], previous_day=48))
        self.assertTrue(resumed.matched, resumed.evidence)
        self.assertEqual(resumed.side, "long")

    def test_hod_flag_break_needs_a_flag_and_volume(self):
        rise = [100 + 0.2 * i for i in range(20)]
        hod = rise[-1]
        flag = [hod - 0.3, hod - 0.4, hod - 0.35, hod - 0.3, hod - 0.4, hod - 0.35, hod - 0.3]
        volumes = [1000] * (len(rise) + len(flag))
        result = run("hod_flag_break", bars_5m(rise + flag + [hod + 0.4], volumes + [2600], previous_day=48))
        self.assertTrue(result.matched, result.evidence)
        self.assertEqual(result.side, "long")
        quiet = run("hod_flag_break", bars_5m(rise + flag + [hod + 0.4], volumes + [1000], previous_day=48))
        self.assertFalse(quiet.evidence["volume_expanded"])
        no_flag = run("hod_flag_break", bars_5m(rise + [hod + 0.4], [1000] * len(rise) + [2600], previous_day=48))
        self.assertFalse(no_flag.evidence["flag_long_enough"])

    def test_daily_bars_are_insufficient(self):
        days = [Bar(iso_utc(datetime(2026, 1, 1, 21, tzinfo=UTC) + timedelta(days=i)), 100, 101, 99, 100, 1000) for i in range(60)]
        for setup_id in ("vwap_trend_day", "intraday_trend_pullback", "hod_flag_break"):
            self.assertEqual(run(setup_id, days).exclusion, "insufficient_history")


class TrendHotListTests(unittest.TestCase):
    def test_trend_and_gap_lists(self):
        quotes = [
            quote("TREND"),                                                       # up from open, near HOD, 2x volume
            quote("FADE", price=19.05, open=19.6, day_high=19.7, day_low=19.0),     # gapped 3.2%, gave it all back
            quote("RECL", price=18.9, previous_close=19.5, open=18.6, day_high=19.0, day_low=18.5),  # gap down, reclaimed
            quote("THIN", avg_volume=50_000, volume=100_000),                        # too thin for the lists
        ]
        snap = build_snapshot(quotes, {}, ("yahoo",), MIDDAY)
        ids = lambda list_id: [r["symbol"] for r in run_hot_list(snap, HOT_LIST_REGISTRY[list_id]).rows]
        self.assertEqual(ids("intraday_trend_up"), ["TREND"])
        self.assertEqual(ids("gap_and_go"), ["TREND"])
        self.assertEqual(ids("gap_fade"), ["FADE"])
        self.assertEqual(ids("gap_down_reclaim"), ["RECL"])
        self.assertEqual(ids("closing_at_highs"), [])  # TREND sits at 86% of its range, not the top 10%
        high = build_snapshot([quote("HIGH", day_high=20.02)], {}, ("yahoo",), MIDDAY)
        self.assertEqual([r["symbol"] for r in run_hot_list(high, HOT_LIST_REGISTRY["closing_at_highs"]).rows], ["HIGH"])
        row = run_hot_list(snap, HOT_LIST_REGISTRY["intraday_trend_up"]).rows[0]
        for field in ("trend_up_score", "rvol_pace", "range_position", "gap_held_pct", "session_elapsed_pct", "from_open_pct"):
            self.assertIn(field, row)


class SymbolListScanRequestTests(unittest.TestCase):
    """The hot grid's "Intraday setups" button sends a `universe` with a symbol list. The
    request stored spec.to_dict() (with spec_version) and the scanner parsed it again, which
    refused spec_version: every such scan failed at start (live, 2026-12-03)."""

    def test_universe_spec_round_trips_through_the_request(self):
        from backend.schemas import ScanRequest
        from backend.universe_spec import UniverseSpec
        request = ScanRequest.from_dict({"setup_ids": ["vwap_trend_day", "hod_flag_break"], "timeframe": "5m", "universe_id": "us_all",
                                         "provider": "yahoo", "scan_mode": "direct", "universe": {"universe_id": "us_all", "symbols": ["AAPL", "msft"]}})
        spec = UniverseSpec.from_dict(request.universe)  # what ScanEngine does
        self.assertEqual(spec.symbols, ("AAPL", "MSFT"))
        with self.assertRaises(ValueError):
            UniverseSpec.from_dict({**request.universe, "spec_version": "9.9.9"})


class TrendApiTests(unittest.TestCase):
    def setUp(self):
        from backend.server import AppContext, Handler, Server
        self.tmp = tempfile.TemporaryDirectory()
        self.app = AppContext(ROOT, Path(self.tmp.name), "test", True)
        self.server = Server(("127.0.0.1", 0), Handler, self.app)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def test_single_list_carries_session_progress_and_score_breakdown(self):
        self.app.feature_snapshots.publish(build_snapshot([quote("TREND"), quote("B", price=19.5)], {}, ("yahoo",), MIDDAY))
        with urlopen(self.base + "/api/hotlists/intraday_trend_up?limit=10&min_dollar_volume=0") as response:
            body = json.load(response)
        self.assertEqual(body["session_progress"]["session"], "regular")
        self.assertEqual(body["trend_score_weights"], TREND_SCORE_WEIGHTS)
        parts = body["rows"][0]["trend_components"]
        self.assertEqual(set(parts), {"up", "down"})
        self.assertEqual(set(parts["up"]), set(TREND_SCORE_WEIGHTS))
        self.assertIsNone(parts["up"]["rs_rating"])  # unknown, not zero


if __name__ == "__main__":
    unittest.main()
