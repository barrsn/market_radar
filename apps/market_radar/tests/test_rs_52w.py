"""12-month relative strength for the whole market, from the quote sweep.

The existing RS fields (rs_market / rs_percentile) are a 20-bar excess return that only
the ~25 detail-scanned symbols can have. The quote sweep carries Yahoo's 52-week change
for ~96% of the market, so a 12-month leadership rank can cover every quoted symbol --
as separate fields, because two horizons must never share one field.
"""
import random
import time
import unittest
from datetime import datetime, timezone

from backend import indicators as ind
from backend.feature_snapshot import MIN_RANK_SAMPLE, build_snapshot, mid_rank_percentiles
from backend.hot_lists import HOT_LIST_REGISTRY, run_hot_list
from backend.schemas import iso_utc

AS_OF = iso_utc(datetime(2026, 9, 17, 20, 0, tzinfo=timezone.utc))


def quote(symbol, return_52w, sector=None, industry=None, price=50.0):
    return {"symbol": symbol, "price": price, "fifty_two_week_change_pct": return_52w,
            "sector": sector, "industry": industry, "quote_source": "yahoo_quote"}


class MidRankPercentileTests(unittest.TestCase):
    def test_matches_the_reference_percentile_rank_exactly_including_ties(self):
        rng = random.Random(7)
        values = {f"S{i}": float(rng.choice(range(-40, 60))) for i in range(400)}  # heavy ties
        fast = mid_rank_percentiles(values)
        sample = list(values.values())
        for symbol, value in values.items():
            self.assertEqual(fast[symbol], round(ind.percentile_rank(sample, value) * 100.0, 2), symbol)

    def test_ties_share_a_rank_and_the_extremes_are_bounded(self):
        ranks = mid_rank_percentiles({"A": 1.0, "B": 1.0, "C": 5.0, "D": -3.0})
        self.assertEqual(ranks["A"], ranks["B"])
        self.assertTrue(all(0.0 < value < 100.0 for value in ranks.values()))
        self.assertGreater(ranks["C"], ranks["A"])
        self.assertLess(ranks["D"], ranks["A"])

    def test_empty_input(self):
        self.assertEqual(mid_rank_percentiles({}), {})

    def test_scales_to_a_full_market_snapshot(self):
        rng = random.Random(1)
        values = {f"S{i}": rng.uniform(-90, 400) for i in range(13_000)}
        started = time.perf_counter()
        mid_rank_percentiles(values)
        # The per-row percentile_rank approach it replaces is O(n^2): ~170M comparisons here.
        self.assertLess(time.perf_counter() - started, 1.0)


class SnapshotRs52wTests(unittest.TestCase):
    def test_quote_only_rows_get_a_market_wide_12_month_rank(self):
        quotes = [quote(f"S{i}", float(i)) for i in range(10)]
        snapshot = build_snapshot(quotes, {}, ("yahoo",), AS_OF)
        self.assertEqual(snapshot.row_for("S9").get("return_52w_pct"), 9.0)
        self.assertGreater(snapshot.row_for("S9").get("rs_52w_rank"), snapshot.row_for("S0").get("rs_52w_rank"))
        # quote-sourced, so it works with no bars at all
        self.assertEqual(snapshot.row_for("S9").get("feature_tier"), "quote")

    def test_units_are_kept_in_percent_points_as_yahoo_reports_them(self):
        # Verified live: SPY fiftyTwoWeekChangePercent = 16.63 means +16.63%.
        snapshot = build_snapshot([quote("SPY", 16.63)] + [quote(f"S{i}", 1.0) for i in range(5)], {}, ("yahoo",), AS_OF)
        self.assertEqual(snapshot.row_for("SPY").get("return_52w_pct"), 16.63)

    def test_a_missing_52_week_change_is_unknown_not_ranked_as_zero(self):
        quotes = [quote(f"S{i}", float(i)) for i in range(6)] + [quote("NONE", None)]
        snapshot = build_snapshot(quotes, {}, ("yahoo",), AS_OF)
        self.assertIsNone(snapshot.row_for("NONE").get("return_52w_pct"))
        self.assertIsNone(snapshot.row_for("NONE").get("rs_52w_rank"))

    def test_too_few_values_yield_no_rank_rather_than_a_noisy_one(self):
        quotes = [quote(f"S{i}", float(i)) for i in range(MIN_RANK_SAMPLE - 1)]
        snapshot = build_snapshot(quotes, {}, ("yahoo",), AS_OF)
        self.assertTrue(all(row.get("rs_52w_rank") is None for row in snapshot.rows))

    def test_sector_rank_is_within_the_sector_and_needs_enough_members(self):
        quotes = ([quote(f"T{i}", float(i), sector="Technology") for i in range(6)]
                  + [quote(f"E{i}", float(100 + i), sector="Energy") for i in range(6)]
                  + [quote("LONE", 50.0, sector="Utilities")])
        snapshot = build_snapshot(quotes, {}, ("yahoo",), AS_OF)
        # T5 is the best in Technology even though every Energy name beat it market-wide.
        self.assertGreater(snapshot.row_for("T5").get("rs_52w_sector_rank"), 80.0)
        self.assertLess(snapshot.row_for("T5").get("rs_52w_rank"), 50.0)
        # A one-member sector has no meaningful within-sector rank.
        self.assertIsNone(snapshot.row_for("LONE").get("rs_52w_sector_rank"))

    def test_the_20_bar_rs_fields_are_not_touched(self):
        # Two horizons, two sets of fields: quote-only rows keep the 20-bar RS unknown.
        snapshot = build_snapshot([quote(f"S{i}", float(i)) for i in range(8)], {}, ("yahoo",), AS_OF)
        for row in snapshot.rows:
            self.assertIsNone(row.get("rs_market"))
            self.assertIsNone(row.get("rs_percentile"))


class Rs52wHotListTests(unittest.TestCase):
    def test_the_market_list_ranks_every_quoted_symbol(self):
        quotes = [quote(f"S{i:02d}", float(i)) for i in range(30)]
        snapshot = build_snapshot(quotes, {}, ("yahoo",), AS_OF)
        result = run_hot_list(snapshot, HOT_LIST_REGISTRY["rs_52w_leaders"], limit=10)
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.eligible_count, 30)
        self.assertEqual([row["symbol"] for row in result.rows][:3], ["S29", "S28", "S27"])

    def test_sector_list_is_unavailable_without_classification_not_empty(self):
        snapshot = build_snapshot([quote(f"S{i}", float(i)) for i in range(10)], {}, ("yahoo",), AS_OF)
        result = run_hot_list(snapshot, HOT_LIST_REGISTRY["sector_rs_52w_leaders"])
        self.assertEqual(result.status, "unavailable")
        self.assertIn("rs_52w_sector_rank", result.missing_capabilities)


if __name__ == "__main__":
    unittest.main()
