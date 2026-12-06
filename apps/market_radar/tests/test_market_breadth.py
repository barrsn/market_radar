"""Whole-market breadth (backend/market_breadth.py), snapshot publication rule, ranking
tie-break and the regime label's participation input. No network."""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend import close_history as ch  # noqa: E402
from backend.feature_snapshot import FeatureSnapshotStore, build_snapshot  # noqa: E402
from backend.market_breadth import _ema, breadth_groups, breadth_universe, compute_breadth  # noqa: E402
from backend.market_context import regime_label  # noqa: E402
from tests.test_close_history import NOW, FakeSpark, trading_days  # noqa: E402

SESSION = date(2026, 12, 2)


def series_from(days, closes):
    return ([d.toordinal() for d in days], list(closes))


class ComputeBreadthTests(unittest.TestCase):
    def setUp(self):
        self.days = trading_days(SESSION, 320)

    def test_counts_and_denominators_on_a_hand_built_market(self):
        up = series_from(self.days, [100.0 + i for i in range(320)])              # rising every day
        down = series_from(self.days, [500.0 - i for i in range(320)])            # falling every day
        flat = series_from(self.days, [50.0] * 320)                                # unchanged
        jump = series_from(self.days, [10.0] * 319 + [10.5])                       # +5% on the last day
        young = series_from(self.days[-30:], [20.0 + 0.1 * i for i in range(30)])  # 30 sessions of history
        out = compute_breadth({"UP": up, "DOWN": down, "FLAT": flat, "JUMP": jump, "YOUNG": young}, SESSION.toordinal())
        last = out["latest"]
        self.assertEqual(out["session"], "2026-12-02")
        self.assertEqual((last["advancers"], last["decliners"], last["unchanged"], last["change_known"]), (3, 1, 1, 5))
        self.assertEqual((last["up_4pct"], last["down_4pct"]), (1, 0))
        self.assertEqual(last["eligible_sma200"], 4)          # YOUNG has no 200-session SMA: not counted either way
        self.assertEqual(last["above_sma200"], 2)             # UP, JUMP above; FLAT equal (not above); DOWN below
        self.assertEqual(last["eligible_sma20"], 5)
        self.assertEqual(last["new_52w_highs"], 2)            # UP and JUMP close above their prior 252 closes
        self.assertEqual(last["new_52w_lows"], 1)
        self.assertEqual(last["eligible_52w"], 4)
        self.assertEqual(len(out["series"]), 120)
        # A/D line: +3-1 on the last day, and UP/DOWN/YOUNG every day before it.
        self.assertEqual(out["series"][-1]["ad_line"] - out["series"][-2]["ad_line"], 2)

    def test_a_missing_session_is_unknown_not_a_decline(self):
        gap_days = self.days[:-2] + self.days[-1:]  # no close on the second-to-last session
        rising = series_from(self.days, [100.0 + i for i in range(320)])
        gappy = series_from(gap_days, [100.0 + i for i in range(319)])
        out = compute_breadth({"A": rising, "B": gappy}, SESSION.toordinal())
        self.assertEqual(out["latest"]["change_known"], 1)  # B's last close has no previous-session close
        self.assertEqual(out["series"][-2]["change_known"], 1)  # B has no close at all that day
        self.assertEqual(out["latest"]["decliners"], 0)

    def test_stale_series_and_universe_filter_are_disclosed(self):
        live = series_from(self.days, [100.0] * 320)
        stale = series_from(self.days[:-3], [100.0] * 317)
        out = compute_breadth({"A": live, "OLD": stale, "ETF": live}, SESSION.toordinal(), universe={"A", "OLD", "GONE"},
                              excluded={"SPLIT": "discontinuity"})
        self.assertEqual(out["universe"]["measured"], 1)
        self.assertEqual(out["universe"]["stale_excluded"], 1)
        self.assertEqual(out["universe"]["no_history"], 1)
        self.assertEqual(out["universe"]["excluded_discontinuity"], 1)

    def test_no_lookahead_prefix_invariance(self):
        """Breadth for session t must not depend on closes after t."""
        a = series_from(self.days, [100.0 + (i % 7) for i in range(320)])
        b = series_from(self.days, [80.0 - (i % 5) for i in range(320)])
        cut = self.days[-5]
        at_t = compute_breadth({"A": (a[0][:-4], a[1][:-4]), "B": (b[0][:-4], b[1][:-4])}, cut.toordinal())
        full = compute_breadth({"A": a, "B": b}, SESSION.toordinal())
        common = {r["date"]: r for r in full["series"]}
        for row in at_t["series"][-20:]:
            other = dict(common[row["date"]])
            for key in ("advancers", "decliners", "up_4pct", "above_sma50", "new_52w_highs"):
                self.assertEqual(row[key], other[key], (row["date"], key))

    def test_universe_is_common_stocks_priced_at_least_a_dollar(self):
        quotes = [{"symbol": "A", "quote_type": "EQUITY", "price": 5.0}, {"symbol": "SPY", "quote_type": "ETF", "price": 600.0},
                  {"symbol": "PENNY", "quote_type": "EQUITY", "price": 0.4}, {"symbol": "NOPRICE", "quote_type": "EQUITY"},
                  {"symbol": "UNK", "price": 10.0}]
        self.assertEqual(breadth_universe(quotes), {"A"})


class IndicatorTests(unittest.TestCase):
    def setUp(self):
        self.days = trading_days(SESSION, 320)

    def market(self, up_days):
        """10 symbols; on session i, ``up_days(i)`` of them rise and the rest fall."""
        out = {}
        for s in range(10):
            closes, price = [], 100.0
            for i in range(320):
                price *= 1.01 if s < up_days(i) else 0.99
                closes.append(price)
            out[f"S{s}"] = series_from(self.days, closes)
        return out

    def test_mcclellan_matches_a_hand_computed_ema_difference(self):
        out = compute_breadth(self.market(lambda i: 7 if i % 3 else 2), SESSION.toordinal())
        rana = [1000.0 * (r["advancers"] - r["decliners"]) / (r["advancers"] + r["decliners"]) for r in out["series"]]
        expected = _ema(rana, 19)[-1] - _ema(rana, 39)[-1]
        self.assertAlmostEqual(out["latest"]["mcclellan"], round(expected, 2), places=6)
        self.assertIsNone(out["series"][10]["mcclellan"])  # not reported before the 39-session EMA is warm

    def test_zweig_thrust_is_found_only_when_breadth_swings_from_weak_to_strong(self):
        weak_then_strong = compute_breadth(self.market(lambda i: 1 if i < 300 else 10), SESSION.toordinal())
        self.assertIsNotNone(weak_then_strong["latest"]["zweig_thrust_last"])
        steady = compute_breadth(self.market(lambda i: 7), SESSION.toordinal())
        self.assertIsNone(steady["latest"]["zweig_thrust_last"])

    def test_52w_highs_are_null_not_zero_before_enough_history(self):
        out = compute_breadth(self.market(lambda i: 10), SESSION.toordinal())
        self.assertIsNone(out["series"][0]["new_52w_highs"])   # 320 - 120 = 200 prior closes < 252
        self.assertEqual(out["latest"]["new_52w_highs"], 10)
        self.assertEqual(out["latest"]["high_low_index"], 100.0)

    def test_per_sector_breakdown_of_the_latest_session(self):
        market = self.market(lambda i: 5)  # S0-S4 always rise, S5-S9 always fall
        groups = {f"S{s}": ("Tech" if s < 5 else "Energy") for s in range(10)}
        out = compute_breadth(market, SESSION.toordinal(), groups=groups)
        tech, energy = out["groups"]
        self.assertEqual((tech["name"], tech["pct_above_sma50"], tech["advancers_share"]), ("Tech", 1.0, 1.0))
        self.assertEqual((energy["name"], energy["pct_above_sma50"], energy["new_52w_lows"]), ("Energy", 0.0, 5))
        self.assertEqual(breadth_groups([{"symbol": "A", "sector": "Tech"}, {"symbol": "B"}]), {"A": "Tech"})

    def test_derivative_listings_are_not_breadth_members(self):
        quotes = [{"symbol": "RVMDW", "quote_type": "EQUITY", "price": 9.0}, {"symbol": "AAC.U", "quote_type": "EQUITY", "price": 10.0},
                  {"symbol": "RVMD", "quote_type": "EQUITY", "price": 50.0}]
        self.assertEqual(breadth_universe(quotes), {"RVMD"})


class CloseHistoryBreadthTests(unittest.TestCase):
    def test_discontinuous_series_excluded_and_memoized(self):
        days = trading_days(SESSION, 320)
        data = {f"S{k}": {d: 100.0 + k + 0.1 * i for i, d in enumerate(days)} for k in range(5)}
        data["SPLIT"] = {d: (0.2 if i < 310 else 4.0) for i, d in enumerate(days)}
        history = ch.CloseHistory(None, fetch_json=FakeSpark(data), workers=1, per_minute=6000, clock=lambda: NOW)
        history.refresh(list(data))
        out = history.market_breadth(set(data))
        self.assertEqual(out["universe"]["measured"], 5)
        self.assertEqual(out["universe"]["excluded_discontinuity"], 1)
        self.assertEqual(out["latest"]["advancers"], 5)
        self.assertIs(history.market_breadth(set(data)), out)


class PublishRuleTests(unittest.TestCase):
    def engine(self):
        from backend.scanner import ScanEngine
        return ScanEngine(None, {}, None, "test", {}, FeatureSnapshotStore())

    def test_narrow_scan_keeps_the_broad_snapshot_until_it_is_old(self):
        engine = self.engine()
        broad = [{"symbol": f"S{k}", "price": 1.0} for k in range(100)]
        self.assertTrue(engine._publish_snapshot(broad, {}, "local", "2026-12-03T15:00:00Z", "1d", None)["published"])
        outcome = engine._publish_snapshot(broad[:10], {}, "local", "2026-12-03T15:00:00Z", "1d", None)
        self.assertFalse(outcome["published"])
        self.assertEqual(engine.feature_snapshot_store.current().metadata.symbol_count, 100)
        self.assertTrue(engine._publish_snapshot(broad[:60], {}, "local", "2026-12-03T15:00:00Z", "1d", None)["published"])
        engine.BROAD_SNAPSHOT_MAX_AGE_SECONDS = -1  # the broad snapshot is now "too old"
        self.assertTrue(engine._publish_snapshot(broad[:5], {}, "local", "2026-12-03T15:00:00Z", "1d", None)["published"])


class RegimeParticipationTests(unittest.TestCase):
    def test_whole_market_participation_replaces_one_day_advancers(self):
        spy = {"above_sma200": True, "above_sma50": True}
        nasdaq_today = {"advancers_pct": 0.9}
        weak = regime_label(spy, None, nasdaq_today, {"pct_above_sma50": 0.3, "pct_above_sma200": 0.35})
        self.assertEqual(weak["score"], 1)  # +2 for SPY, -1 participation; today's 90% advancers not used
        self.assertEqual(weak["participation_source"], "whole_market_close_history")
        self.assertTrue(any("50-day" in reason for reason in weak["reasons"]))
        legacy = regime_label(spy, None, nasdaq_today)
        self.assertEqual((legacy["score"], legacy["participation_source"]), (3, "nasdaq_today_advancers"))


class BreadthEndpointTests(unittest.TestCase):
    def test_unavailable_reasons_then_ok(self):
        from backend import group_rank
        from backend.server import AppContext, Handler, Server
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        app = AppContext(ROOT, Path(tmp.name), "test", True)
        server = Server(("127.0.0.1", 0), Handler, app)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"
        get = lambda path: json.load(urlopen(base + path))  # noqa: E731
        self.assertEqual(get("/api/breadth")["reason"], "no_snapshot_published_yet")
        quotes = [{"symbol": "A", "price": 1.0}]
        app.feature_snapshots.publish(build_snapshot(quotes, {}, ("yahoo",), "2026-12-03T15:00:00Z"))
        self.assertEqual(get("/api/breadth")["reason"], "close_history_not_ready")
        days = trading_days(SESSION, 80)
        breadth = compute_breadth({"A": series_from(days, [10.0 + i for i in range(80)])}, SESSION.toordinal())
        app.feature_snapshots.publish(build_snapshot(quotes, {}, ("yahoo",), "2026-12-03T15:00:00Z", market_breadth=breadth))
        self.assertEqual(get("/api/breadth")["reason"], "universe_too_narrow")
        self.addCleanup(setattr, group_rank, "MIN_UNIVERSE_SYMBOLS", group_rank.MIN_UNIVERSE_SYMBOLS)
        group_rank.MIN_UNIVERSE_SYMBOLS = 1
        body = get("/api/breadth")
        self.assertEqual((body["status"], body["latest"]["advancers"]), ("ok", 1))
        market = get("/api/market")
        self.assertEqual(market["breadth_history"]["status"], "ok")
        self.assertNotIn("series", market["breadth_history"])  # the history itself is served by /api/breadth


if __name__ == "__main__":
    unittest.main()
