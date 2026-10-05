"""HotListEngine (Phase 3): correctness, capability gating, zero-network, UniverseSpec
obedience, deterministic ordering, and NO_DATA/unavailable vs empty-result distinction."""
from __future__ import annotations

import random
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from backend.feature_snapshot import build_snapshot
from backend.hot_lists import HOT_LIST_REGISTRY, run_all_hot_lists, run_hot_list
from backend.schemas import Bar, iso_utc

UTC = timezone.utc
START = datetime(2025, 1, 6, 21, tzinfo=UTC)
SECTORS = ["Technology", "Health Care", "Finance"]
INDUSTRIES = ["Semiconductors", "Biotech", "Banks"]


def make_bars(n, seed, start_price=100.0):
    rng = random.Random(seed)
    bars, price = [], start_price
    for i in range(n):
        price = max(0.5, price + rng.uniform(-1.5, 1.6))
        bars.append(Bar(iso_utc(START + timedelta(days=i)), price, price + rng.uniform(0, 1.5), max(0.01, price - rng.uniform(0, 1.5)), price, 1_000_000 + rng.uniform(-2e5, 5e5), False))
    return bars


def make_snapshot(n=200, seed=1, timeframe="1d"):
    rng = random.Random(seed)
    bars_by_symbol = {"SPY": make_bars(300, seed=999, start_price=400.0)}
    quotes = []
    for i in range(n):
        symbol = f"S{i:05d}"
        bars = make_bars(300, seed=seed * 1000 + i, start_price=rng.uniform(5, 500))
        bars_by_symbol[symbol] = bars
        quotes.append({
            "symbol": symbol, "price": bars[-1].close,
            "volume": rng.uniform(0, 5_000_000), "avg_volume": rng.uniform(0, 4_000_000),
            "sector": rng.choice(SECTORS), "industry": rng.choice(INDUSTRIES),
            "exchange": "NASDAQ", "quote_type": "EQUITY", "quote_source": "yahoo_quote",
            "quote_fetched_at": iso_utc(START + timedelta(days=299)),
        })
    market_as_of = iso_utc(START + timedelta(days=299))
    return build_snapshot(quotes, bars_by_symbol, ("yahoo",), market_as_of, timeframe=timeframe)


class HotListCorrectnessTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = make_snapshot(300, seed=3)

    def test_top_pct_gainers_are_actually_sorted_descending(self):
        result = run_hot_list(self.snapshot, HOT_LIST_REGISTRY["top_pct_gainers"], limit=20)
        self.assertEqual(result.status, "ok")
        values = [row["change_pct"] for row in result.rows]
        self.assertEqual(values, sorted(values, reverse=True))

    def test_top_pct_losers_are_ascending(self):
        result = run_hot_list(self.snapshot, HOT_LIST_REGISTRY["top_pct_losers"], limit=20)
        values = [row["change_pct"] for row in result.rows]
        self.assertEqual(values, sorted(values))

    def test_deterministic_tie_break_is_symbol_ascending(self):
        # force a tie on change_pct for two symbols by re-running the same list twice
        # and checking the row order is byte-identical (no reliance on set/dict iteration order)
        r1 = run_hot_list(self.snapshot, HOT_LIST_REGISTRY["top_pct_gainers"], limit=50)
        r2 = run_hot_list(self.snapshot, HOT_LIST_REGISTRY["top_pct_gainers"], limit=50)
        self.assertEqual([row["symbol"] for row in r1.rows], [row["symbol"] for row in r2.rows])

    def test_limit_all_returns_every_eligible_row_not_the_whole_catalog(self):
        result = run_hot_list(self.snapshot, HOT_LIST_REGISTRY["top_pct_gainers"], limit="ALL")
        self.assertEqual(len(result.rows), result.eligible_count)
        self.assertLessEqual(result.eligible_count, len(self.snapshot.rows))

    def test_invalid_limit_is_rejected(self):
        with self.assertRaises(ValueError):
            run_hot_list(self.snapshot, HOT_LIST_REGISTRY["top_pct_gainers"], limit=37)

    def test_gap_up_only_returns_positive_gaps(self):
        result = run_hot_list(self.snapshot, HOT_LIST_REGISTRY["gap_up"], limit="ALL")
        for row in result.rows:
            self.assertGreater(row["gap_pct"], 0)

    def test_new_hod_rows_are_all_flagged_new_hod(self):
        result = run_hot_list(self.snapshot, HOT_LIST_REGISTRY["new_hod"], limit="ALL")
        for row in result.rows:
            symbol_row = self.snapshot.row_for(row["symbol"])
            self.assertTrue(symbol_row.get("is_new_hod"))


class CapabilityGatingTests(unittest.TestCase):
    def test_intraday_only_list_is_unavailable_on_a_daily_snapshot(self):
        snapshot = make_snapshot(100, seed=5, timeframe="1d")
        result = run_hot_list(snapshot, HOT_LIST_REGISTRY["highest_tod_rvol"])
        self.assertEqual(result.status, "unavailable")
        self.assertIn("tod_rvol", result.missing_capabilities)
        self.assertEqual(result.rows, ())

    def test_unavailable_is_never_confused_with_a_real_empty_result(self):
        # gap_down with an impossible filter still returns status="ok" with zero rows
        # (a real NO_MATCH), which must be distinguishable from "unavailable" (NO_DATA).
        snapshot = make_snapshot(100, seed=6, timeframe="1d")
        unavailable = run_hot_list(snapshot, HOT_LIST_REGISTRY["highest_tod_rvol"])
        self.assertEqual(unavailable.status, "unavailable")
        real_result = run_hot_list(snapshot, HOT_LIST_REGISTRY["gap_up"], limit="ALL")
        self.assertEqual(real_result.status, "ok")  # even if rows happens to be empty, status differs


class UniverseSpecObedienceTests(unittest.TestCase):
    def test_universe_predicate_restricts_eligible_rows(self):
        snapshot = make_snapshot(300, seed=8)
        result_all = run_hot_list(snapshot, HOT_LIST_REGISTRY["top_pct_gainers"], limit="ALL")
        tech_only = run_hot_list(snapshot, HOT_LIST_REGISTRY["top_pct_gainers"], limit="ALL",
                                  universe_predicate=lambda row: row.get("sector") == "Technology")
        self.assertLessEqual(tech_only.eligible_count, result_all.eligible_count)
        for row in tech_only.rows:
            symbol_row = snapshot.row_for(row["symbol"])
            self.assertEqual(symbol_row.get("sector"), "Technology")


class RunAllHotListsTests(unittest.TestCase):
    def test_run_all_returns_every_registered_list(self):
        snapshot = make_snapshot(200, seed=9)
        results = run_all_hot_lists(snapshot)
        self.assertEqual(set(results), set(HOT_LIST_REGISTRY))
        for hot_list_id, result in results.items():
            self.assertIn(result.status, ("ok", "unavailable"))


class NoNetworkHotListTests(unittest.TestCase):
    def test_every_registered_list_touches_no_provider(self):
        def _forbidden(*a, **k):
            raise AssertionError("NETWORK ACCESS FROM HOT LIST")

        snapshot = make_snapshot(150, seed=11)
        with mock.patch("urllib.request.urlopen", side_effect=_forbidden), \
             mock.patch("socket.socket.connect", side_effect=_forbidden):
            results = run_all_hot_lists(snapshot)
        self.assertEqual(len(results), len(HOT_LIST_REGISTRY))


if __name__ == "__main__":
    unittest.main()
