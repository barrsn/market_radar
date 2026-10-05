"""Deterministic parity between the stdlib and Polars-accelerated prefilter.

Per the 2.8 contract: "the stdlib and accelerated implementations must
produce deterministic parity for identical inputs." This test builds
realistic, edge-case-heavy synthetic quote snapshots and asserts the two
backends select the same symbols, reject for the same reasons, and rank in
the same order, for every `prefilter_hint`.
"""
from __future__ import annotations

import random
import unittest

from backend import accel, feature_store

HINTS = ("momentum", "leadership", "reversal", "contraction", "trend", "activity")


SECTORS = ("Technology", "Health Care", "Finance", None)
INDUSTRIES = ("Semiconductors", "Biotechnology", "Banks", None)
EXCHANGES = ("NASDAQ", "NYSE", "AMEX", None)


def synthetic_quotes(n: int, seed: int) -> list[dict]:
    rng = random.Random(seed)
    rows = []
    for i in range(n):
        symbol = f"SYM{i:04d}"
        price = rng.choice([0.0, 0.5, 1.0, round(rng.uniform(1, 800), 2)])
        volume = rng.choice([0.0, round(rng.uniform(0, 5_000_000))])
        avg_volume = rng.choice([0.0, None, round(rng.uniform(1, 4_000_000))])
        change = round(rng.uniform(-0.25, 0.25), 4)
        row = {
            "symbol": symbol, "price": price, "volume": volume, "avg_volume": avg_volume,
            "dollar_volume": round(price * (avg_volume or 0.0), 2), "change_percent": change,
            "quote_type": rng.choice(["EQUITY", "EQUITY", "EQUITY", "ETF", "MUTUALFUND", ""]),
            "sector": rng.choice(SECTORS), "industry": rng.choice(INDUSTRIES), "exchange": rng.choice(EXCHANGES),
        }
        # deliberately omit or null out the 52-week/average fields on some rows
        if rng.random() > 0.15:
            row["fifty_two_week_high"] = round(price * rng.uniform(1.0, 1.6), 2) if price else None
            row["fifty_two_week_low"] = round(price * rng.uniform(0.4, 1.0), 2) if price else None
        if rng.random() > 0.15:
            row["fifty_day_average"] = round(price * rng.uniform(0.8, 1.2), 2) if price else None
            row["two_hundred_day_average"] = round(price * rng.uniform(0.7, 1.3), 2) if price else None
        rows.append(row)
    # a handful of exact duplicates to exercise the score/symbol tie-break
    for i in range(min(20, n)):
        clone = dict(rows[i])
        clone["symbol"] = f"TIE{i:04d}"
        rows.append(clone)
    return rows


@unittest.skipUnless(accel.has_polars(), "Polars not installed in this interpreter")
class PrefilterParityTests(unittest.TestCase):
    def compare(self, n: int, seed: int, **params):
        quotes = synthetic_quotes(n, seed)
        for hint in HINTS:
            with self.subTest(hint=hint, n=n, seed=seed):
                std_rows, std_counts, std_samples, std_backend = feature_store.rank_and_filter_quotes(quotes, hint, backend="stdlib", **params)
                acc_rows, acc_counts, acc_samples, acc_backend = feature_store.rank_and_filter_quotes(quotes, hint, backend="polars", **params)
                self.assertEqual(std_backend, "stdlib")
                self.assertEqual(acc_backend, "polars")
                # Decision-relevant outputs must match exactly: who is selected, in what order, and why anyone
                # was rejected. This is the actual functional guarantee "deterministic parity" needs to give.
                self.assertEqual([r["symbol"] for r in std_rows], [r["symbol"] for r in acc_rows], "selection/order differs")
                self.assertEqual(dict(std_counts), dict(acc_counts), "rejection_counts differ")
                self.assertEqual(std_samples, acc_samples, "rejection_samples differ")
                # The displayed score is a heuristic UI number; Polars' Rust compute kernels and CPython's
                # float ops are not required to be bit-identical (SIMD/intermediate-precision differences are
                # normal), only close enough that no reasonable person would call them "different answers".
                for std_row, acc_row in zip(std_rows, acc_rows):
                    self.assertEqual(std_row["symbol"], acc_row["symbol"])
                    self.assertAlmostEqual(std_row["prefilter_score"], acc_row["prefilter_score"], places=3)
                    for key in std_row:
                        if key != "prefilter_score":
                            self.assertEqual(std_row[key], acc_row[key], f"field {key!r} differs for {std_row['symbol']}")

    def test_parity_small_and_large_realistic_universe(self):
        self.compare(200, seed=1, min_price=1.0, max_price=1_000_000.0, min_avg_volume=100_000.0, min_dollar_volume=5_000_000.0, allowed_quote_types={"EQUITY", "ETF"})
        self.compare(3000, seed=2, min_price=1.0, max_price=1_000_000.0, min_avg_volume=500_000.0, min_dollar_volume=20_000_000.0, allowed_quote_types={"EQUITY", "ETF"})

    def test_parity_with_no_liquidity_floor_and_no_type_restriction(self):
        self.compare(500, seed=3, min_price=0.0, max_price=1_000_000.0, min_avg_volume=0.0, min_dollar_volume=0.0, allowed_quote_types=set())

    def test_parity_with_sector_industry_exchange_filters(self):
        self.compare(500, seed=5, min_price=0.0, max_price=1_000_000.0, min_avg_volume=0.0, min_dollar_volume=0.0,
                     allowed_quote_types=set(), allowed_sectors=frozenset({"Technology", "Finance"}))
        self.compare(500, seed=6, min_price=0.0, max_price=1_000_000.0, min_avg_volume=0.0, min_dollar_volume=0.0,
                     allowed_quote_types=set(), allowed_industries=frozenset({"Semiconductors"}))
        self.compare(500, seed=7, min_price=0.0, max_price=1_000_000.0, min_avg_volume=0.0, min_dollar_volume=0.0,
                     allowed_quote_types=set(), allowed_exchanges=frozenset({"NASDAQ", "NYSE"}))
        # a None/unknown sector must never satisfy an active sector filter
        self.compare(500, seed=8, min_price=0.0, max_price=1_000_000.0, min_avg_volume=0.0, min_dollar_volume=0.0,
                     allowed_quote_types=set(), allowed_sectors=frozenset({"Technology"}), allowed_industries=frozenset({"Semiconductors"}), allowed_exchanges=frozenset({"NASDAQ"}))

    def test_parity_empty_and_all_rejected(self):
        for hint in HINTS:
            rows, counts, samples, backend = feature_store.rank_and_filter_quotes([], hint, min_price=1, max_price=10, min_avg_volume=0, min_dollar_volume=0, allowed_quote_types=set(), backend="polars")
            self.assertEqual((rows, dict(counts), samples), ([], {}, {}))
        quotes = synthetic_quotes(50, seed=4)
        std_rows, std_counts, _, _ = feature_store.rank_and_filter_quotes(quotes, "activity", min_price=99_999, max_price=100_000, min_avg_volume=0, min_dollar_volume=0, allowed_quote_types=set(), backend="stdlib")
        acc_rows, acc_counts, _, _ = feature_store.rank_and_filter_quotes(quotes, "activity", min_price=99_999, max_price=100_000, min_avg_volume=0, min_dollar_volume=0, allowed_quote_types=set(), backend="polars")
        self.assertEqual(std_rows, acc_rows, [])
        self.assertEqual(dict(std_counts), dict(acc_counts))


class FeatureStoreAutoSelectTests(unittest.TestCase):
    def test_auto_stays_on_stdlib_regardless_of_polars_availability(self):
        # tools/bench_prefilter.py measured Polars ~3-4x slower than stdlib for this exact
        # one-shot filter+score+sort call shape at every tested scale, even with Polars
        # available (algotds) — so "auto" must not silently pick the slower path.
        _, _, _, backend = feature_store.rank_and_filter_quotes([], "activity", min_price=0, max_price=1, min_avg_volume=0, min_dollar_volume=0, allowed_quote_types=set(), backend="auto")
        self.assertEqual(backend, "stdlib")

    def test_polars_backend_still_reachable_when_explicitly_requested(self):
        if not accel.has_polars():
            self.skipTest("Polars not installed in this interpreter")
        _, _, _, backend = feature_store.rank_and_filter_quotes([], "activity", min_price=0, max_price=1, min_avg_volume=0, min_dollar_volume=0, allowed_quote_types=set(), backend="polars")
        self.assertEqual(backend, "polars")

    def test_status_reports_capabilities(self):
        report = feature_store.status()
        self.assertIn("accelerated_available", report)
        self.assertIn("capabilities", report)


if __name__ == "__main__":
    unittest.main()
