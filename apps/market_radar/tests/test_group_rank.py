"""Sector/industry RS ranking (backend/group_rank.py) and its wiring. No network."""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from types import MappingProxyType
from urllib.request import urlopen
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend import close_history as ch  # noqa: E402
from backend.feature_snapshot import FeatureSnapshotStore, build_snapshot  # noqa: E402
from backend.group_rank import MIN_RATED_MEMBERS, group_rankings  # noqa: E402
from tests.test_close_history import NOW, FakeSpark, ramp, trading_days  # noqa: E402


class Row:
    def __init__(self, symbol, **features):
        self.symbol = symbol
        self.features = features

    def get(self, key):
        return self.features.get(key)


def rows_for(groups: dict[str, list[str]], **extra):
    return [Row(s, industry=g, sector="Sector " + g[0], **extra.get(s, {})) for g, members in groups.items() for s in members]


class GroupRankingTests(unittest.TestCase):
    def test_ranks_by_median_and_skips_groups_below_minimum(self):
        liquid = {"last": 20.0, "avg_volume": 1e6}
        rows = rows_for({"Alpha": ["A1", "A2", "A3"], "Beta": ["B1", "B2", "B3", "B4"], "Tiny": ["T1", "T2"]},
                        A1=liquid, A2=liquid, A3=liquid)
        now = {"A1": 90, "A2": 80, "A3": 10, "B1": 70, "B2": 75, "B3": 72, "B4": 1, "T1": 99, "T2": 99}
        out = group_rankings(rows, {0: now}, "industry")
        self.assertEqual([g["name"] for g in out], ["Alpha", "Beta"])  # medians 80 vs 71; Tiny < MIN
        self.assertEqual(MIN_RATED_MEMBERS, 3)
        alpha = out[0]
        self.assertEqual((alpha["rank"], alpha["group_count"], alpha["rated"], alpha["members"]), (1, 2, 3, 3))
        self.assertEqual(alpha["median_rating"], 80.0)
        self.assertAlmostEqual(alpha["strong_share"], 2 / 3, places=4)
        self.assertEqual([l["symbol"] for l in alpha["leaders"]], ["A1", "A2", "A3"])

    def test_illiquid_members_count_in_the_median_but_never_lead(self):
        rows = rows_for({"Alpha": ["PENNY", "THIN", "OK", "UNK"]},
                        PENNY={"last": 0.5, "avg_volume": 1e8}, THIN={"last": 50.0, "avg_volume": 1000.0},
                        OK={"last": 50.0, "avg_volume": 1e6})  # UNK: no avg volume -> unknown, not liquid
        out = group_rankings(rows, {0: {"PENNY": 99, "THIN": 98, "OK": 10, "UNK": 97}}, "industry")[0]
        self.assertEqual(out["median_rating"], 97.5)
        self.assertEqual([l["symbol"] for l in out["leaders"]], ["OK"])

    def test_rank_change_sign_and_unranked_past(self):
        rows = rows_for({"Alpha": ["A1", "A2", "A3"], "Beta": ["B1", "B2", "B3"], "Gamma": ["G1", "G2", "G3"]})
        now = {"A1": 90, "A2": 90, "A3": 90, "B1": 50, "B2": 50, "B3": 50, "G1": 10, "G2": 10, "G3": 10}
        before = {"A1": 10, "A2": 10, "A3": 10, "B1": 50, "B2": 50, "B3": 50}  # Gamma not ranked then
        out = {g["name"]: g for g in group_rankings(rows, {0: now, 5: before}, "industry")}
        self.assertEqual(out["Alpha"]["rank_5_ago"], 2)
        self.assertEqual(out["Alpha"]["rank_change_5"], 1)    # 2 -> 1: moved UP
        self.assertEqual(out["Beta"]["rank_change_5"], -1)    # 1 -> 2: moved down
        self.assertIsNone(out["Gamma"]["rank_change_5"])      # unknown, not "no change"

    def test_unknown_change_is_not_counted_as_down(self):
        rows = rows_for({"Alpha": ["A1", "A2", "A3"]}, A1={"change_pct": 1.0}, A2={"change_pct": -1.0})
        out = group_rankings(rows, {0: {"A1": 50, "A2": 50, "A3": 50}}, "industry")[0]
        self.assertEqual((out["advancers_share"], out["change_known"]), (0.5, 2))
        self.assertIsNone(out["median_rs_20"])

    def test_deterministic_tie_break_and_bad_dimension(self):
        rows = rows_for({"Zeta": ["Z1", "Z2", "Z3"], "Eta": ["E1", "E2", "E3"]})
        ratings = {s: 50 for s in ("Z1", "Z2", "Z3", "E1", "E2", "E3")}
        self.assertEqual([g["name"] for g in group_rankings(rows, {0: ratings}, "industry")], ["Eta", "Zeta"])
        with self.assertRaises(ValueError):
            group_rankings(rows, {0: ratings}, "country")


class MarketRatingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.days = trading_days(date(2026, 12, 2), 320)

    def tearDown(self):
        self.tmp.cleanup()

    def test_lagged_ratings_use_only_the_prefix_and_are_memoized(self):
        series = {f"S{k}": ramp(self.days, 50.0, 0.02 * k) for k in range(1, 8)}
        # LATE rallies only in the last 5 sessions: strong now, not 5 sessions ago.
        late = {d: 50.0 for d in self.days}
        for d in self.days[-5:]:
            late[d] = 200.0 / 2.9 + (self.days.index(d) - 314) * 1.0  # below x3 per session
        series["LATE"] = late
        fake = FakeSpark(series)
        history = ch.CloseHistory(Path(self.tmp.name) / "c.json.gz", fetch_json=fake, workers=1, per_minute=6000, clock=lambda: NOW)
        self.assertIsNone(history.market_ratings())  # nothing current yet
        history.refresh(list(series))
        result = history.market_ratings()
        self.assertEqual(result["session"], "2026-12-02")
        now, before, long_ago = (result["ratings"][lag] for lag in (0, 5, 20))
        self.assertEqual(len(long_ago), 8)  # 275 kept sessions: enough for a 20-session look-back
        self.assertGreater(now["LATE"], before["LATE"])
        self.assertIs(history.market_ratings(), result)  # once per session, not per call

    def test_discontinuous_series_is_not_rated(self):
        series = {f"S{k}": ramp(self.days, 50.0, 0.02 * k) for k in range(1, 8)}
        series["SPLIT"] = {d: (0.2 if i < 300 else 4.0) for i, d in enumerate(self.days)}
        history = ch.CloseHistory(None, fetch_json=FakeSpark(series), workers=1, per_minute=6000, clock=lambda: NOW)
        history.refresh(list(series))
        result = history.market_ratings()
        self.assertNotIn("SPLIT", result["ratings"][0])
        self.assertEqual(result["excluded_discontinuous"], 1)


class SnapshotGroupsTests(unittest.TestCase):
    def test_snapshot_carries_groups_only_with_history(self):
        symbols = [f"S{k}" for k in range(12)]
        quotes = [{"symbol": s, "price": 10.0, "sector": "Technology" if k < 6 else "Energy",
                   "industry": "Software" if k < 6 else "Oil", "change_percent": 0.01} for k, s in enumerate(symbols)]
        daily = {s: [100.0 * (1.0 + 0.001 * k) ** i for i in range(275)] for k, s in enumerate(symbols)}
        daily["SPY"] = [100.0] * 275
        snap = build_snapshot(quotes, {}, ("yahoo",), "2026-12-03T15:00:00Z", daily_closes=daily, history_session="2026-12-02")
        self.assertEqual([g["name"] for g in snap.groups["industry"]], ["Oil", "Software"])  # higher k = stronger
        self.assertEqual(snap.groups["session"], "2026-12-02")
        self.assertEqual(snap.groups["lags"], [5, 20])
        self.assertIsNone(build_snapshot(quotes, {}, ("yahoo",), "2026-12-03T15:00:00Z").groups)


class ScannerMarketRatingTests(unittest.TestCase):
    def test_rows_get_market_rating_for_yahoo_only_and_it_is_filterable_and_sortable(self):
        from backend.filters import ROW_FIELDS
        from backend.schemas import SORT_FIELDS
        self.assertIn("rs_rating_market", ROW_FIELDS)
        self.assertIn("rs_rating_market", SORT_FIELDS)


class GroupsEndpointTests(unittest.TestCase):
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

    def get(self, path):
        with urlopen(self.base + path) as response:
            return json.load(response)

    def test_unavailable_then_ok_and_bad_dimension_rejected(self):
        body = self.get("/api/groups?dimension=sector")
        self.assertEqual((body["status"], body["reason"]), ("unavailable", "no_snapshot_published_yet"))
        from backend import group_rank
        self.addCleanup(setattr, group_rank, "MIN_UNIVERSE_SYMBOLS", group_rank.MIN_UNIVERSE_SYMBOLS)
        group_rank.MIN_UNIVERSE_SYMBOLS = 7  # 6 stocks: below it first, then lowered
        quotes = [{"symbol": f"S{k}", "price": 10.0, "sector": "Energy", "industry": "Oil"} for k in range(6)]
        self.app.feature_snapshots.publish(build_snapshot(quotes, {}, ("yahoo",), "2026-12-03T15:00:00Z"))
        self.assertEqual(self.get("/api/groups")["reason"], "close_history_not_ready")
        daily = {q["symbol"]: [100.0 + i * (k + 1) * 0.01 for i in range(275)] for k, q in enumerate(quotes)}
        self.app.feature_snapshots.publish(build_snapshot(quotes, {}, ("yahoo",), "2026-12-03T15:00:00Z", daily_closes=daily))
        body = self.get("/api/groups?dimension=industry")
        self.assertEqual((body["status"], body["reason"], body["universe_symbols"]), ("unavailable", "universe_too_narrow", 6))
        group_rank.MIN_UNIVERSE_SYMBOLS = 6
        body = self.get("/api/groups?dimension=industry")
        self.assertEqual(body["rated_symbols"], 6)
        self.assertEqual((body["status"], body["count"], body["groups"][0]["name"]), ("ok", 1, "Oil"))
        with self.assertRaises(HTTPError) as caught:
            self.get("/api/groups?dimension=country")
        self.assertEqual(caught.exception.code, 400)


if __name__ == "__main__":
    unittest.main()
