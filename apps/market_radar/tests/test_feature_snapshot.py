"""FeatureSnapshot (Phase 2): builder correctness, registry completeness, atomic
publication/concurrency, zero-network query layer, canonical price formulas."""
from __future__ import annotations

import random
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from backend.feature_snapshot import (
    FEATURE_REGISTRY, FeatureSnapshotStore, Snapshot, apply_scan_dsl, build_snapshot,
    compile_scan_dsl, query_filter, query_groupby, query_multi_sort, query_project, query_sort,
)
from backend.schemas import Bar, iso_utc

UTC = timezone.utc
START = datetime(2025, 1, 6, 21, tzinfo=UTC)


def make_bars(n: int, seed: int, start_price: float = 100.0) -> list[Bar]:
    rng = random.Random(seed)
    bars = []
    price = start_price
    for i in range(n):
        price = max(0.5, price + rng.uniform(-1.5, 1.6))
        high = price + rng.uniform(0, 1.5)
        low = max(0.01, price - rng.uniform(0, 1.5))
        bars.append(Bar(iso_utc(START + timedelta(days=i)), price, high, low, price, 1_000_000 + rng.uniform(-200_000, 500_000), False))
    return bars


def make_universe(n: int, seed: int = 1) -> tuple[list[dict], dict[str, list[Bar]]]:
    rng = random.Random(seed)
    sectors = ["Technology", "Health Care", "Finance"]
    industries = ["Semiconductors", "Biotech", "Banks"]
    quotes = []
    bars_by_symbol = {"SPY": make_bars(300, seed=999, start_price=400.0)}
    for i in range(n):
        symbol = f"S{i:05d}"
        bars = make_bars(rng.choice([0, 30, 260, 300]) or 300, seed=seed * 10_000 + i)
        bars_by_symbol[symbol] = bars
        quotes.append({
            "symbol": symbol, "price": bars[-1].close if bars else None,
            "volume": rng.choice([None, rng.uniform(0, 5_000_000)]),
            "avg_volume": rng.choice([None, rng.uniform(0, 4_000_000)]),
            "sector": rng.choice(sectors + [None]), "industry": rng.choice(industries + [None]),
            "exchange": rng.choice(["NASDAQ", "NYSE", None]),
            "quote_type": rng.choice(["EQUITY", "ETF", None]),
            "quote_source": rng.choice(["yahoo_quote", "nasdaq_screener_delayed"]),
            "quote_fetched_at": iso_utc(START + timedelta(days=299)),
        })
    return quotes, bars_by_symbol


MARKET_AS_OF = iso_utc(START + timedelta(days=299))


class RegistryCompletenessTests(unittest.TestCase):
    def test_every_computed_field_is_registered(self):
        quotes, bars_by_symbol = make_universe(20)
        snapshot = build_snapshot(quotes, bars_by_symbol, ("yahoo",), MARKET_AS_OF)
        row = snapshot.rows[0]
        for feature_id in row.features:
            self.assertIn(feature_id, FEATURE_REGISTRY, f"{feature_id} is computed but not registered")

    def test_every_registered_field_is_present_on_every_row_even_if_none(self):
        quotes, bars_by_symbol = make_universe(20)
        snapshot = build_snapshot(quotes, bars_by_symbol, ("yahoo",), MARKET_AS_OF)
        for row in snapshot.rows:
            for feature_id in FEATURE_REGISTRY:
                self.assertIn(feature_id, row.features, f"{feature_id} missing from row {row.symbol}")


class CanonicalPriceFormulaTests(unittest.TestCase):
    def test_change_pct_and_gap_pct_match_the_documented_formula(self):
        bars = [Bar(iso_utc(START), 100.0, 101.0, 99.0, 100.0, 1000, False),
                Bar(iso_utc(START + timedelta(days=1)), 110.0, 112.0, 108.0, 110.0, 1000, False)]
        quotes = [{"symbol": "X", "price": 110.0, "quote_source": "yahoo_quote"}]
        snapshot = build_snapshot(quotes, {"X": bars}, ("yahoo",), iso_utc(START + timedelta(days=1)))
        row = snapshot.row_for("X")
        self.assertAlmostEqual(row.get("change_pct"), 100.0 * (110.0 / 100.0 - 1.0))
        self.assertAlmostEqual(row.get("change_dollar"), 10.0)
        self.assertAlmostEqual(row.get("gap_pct"), 100.0 * (110.0 / 100.0 - 1.0))

    def test_zero_previous_close_never_produces_infinity_or_nan(self):
        bars = [Bar(iso_utc(START), 0.0, 0.01, 0.0, 0.0, 0, False),
                Bar(iso_utc(START + timedelta(days=1)), 1.0, 1.0, 1.0, 1.0, 100, False)]
        quotes = [{"symbol": "X", "price": 1.0, "quote_source": "yahoo_quote"}]
        snapshot = build_snapshot(quotes, {"X": bars}, ("yahoo",), iso_utc(START + timedelta(days=1)))
        row = snapshot.row_for("X")
        self.assertIsNone(row.get("change_pct"))
        import math
        for feature_id in ("change_pct", "gap_pct", "dist_sma20_pct"):
            value = row.get(feature_id)
            if value is not None:
                self.assertTrue(math.isfinite(value), f"{feature_id} is not finite: {value}")

    def test_missing_previous_close_yields_none_not_zero(self):
        bars = [Bar(iso_utc(START), 50.0, 51.0, 49.0, 50.0, 100, False)]
        quotes = [{"symbol": "X", "price": 50.0, "quote_source": "yahoo_quote"}]
        snapshot = build_snapshot(quotes, {"X": bars}, ("yahoo",), iso_utc(START))
        row = snapshot.row_for("X")
        self.assertIsNone(row.get("previous_close"))
        self.assertIsNone(row.get("change_pct"))

    def test_quote_only_symbol_with_no_bars_reconstructs_change_pct_from_the_providers_own_change_percent(self):
        # A full-market snapshot's quote-sweep tier has no bars for ~99% of symbols
        # (only the detail-scanned candidates get bars). Those rows must still surface
        # change_pct from the provider's own already-computed change_percent, not go
        # permanently unavailable -- see backend/feature_snapshot.py::_compute_row_features.
        quotes = [{"symbol": "X", "price": 110.0, "change_percent": 0.10, "quote_source": "yahoo_quote"}]
        snapshot = build_snapshot(quotes, {}, ("yahoo",), iso_utc(START))
        row = snapshot.row_for("X")
        self.assertAlmostEqual(row.get("previous_close"), 100.0)
        self.assertAlmostEqual(row.get("change_pct"), 10.0)
        self.assertAlmostEqual(row.get("change_dollar"), 10.0)

    def test_quote_only_symbol_without_change_percent_still_leaves_change_pct_none(self):
        quotes = [{"symbol": "X", "price": 110.0, "quote_source": "yahoo_quote"}]
        snapshot = build_snapshot(quotes, {}, ("yahoo",), iso_utc(START))
        row = snapshot.row_for("X")
        self.assertIsNone(row.get("previous_close"))
        self.assertIsNone(row.get("change_pct"))

    def test_company_name_flows_from_the_quote_into_the_snapshot(self):
        # Live diagnostics showed `name` at 0% coverage across 12,691 rows because the
        # provider's longName/shortName were being discarded.
        quotes = [{"symbol": "AAPL", "price": 10.0, "name": "Apple Inc.", "quote_source": "yahoo_quote"}]
        row = build_snapshot(quotes, {}, ("yahoo",), iso_utc(START)).row_for("AAPL")
        self.assertEqual(row.get("name"), "Apple Inc.")

    def test_cap_tier_bands_a_real_market_cap_and_leaves_a_missing_one_unknown(self):
        quotes = [
            {"symbol": "MEGA", "price": 10.0, "market_cap": 3.0e12, "quote_source": "yahoo_quote"},
            {"symbol": "MID", "price": 10.0, "market_cap": 5.0e9, "quote_source": "yahoo_quote"},
            {"symbol": "NANO", "price": 10.0, "market_cap": 1.0e6, "quote_source": "yahoo_quote"},
            # ETFs genuinely carry no marketCap (verified live against SPY/XLK): unknown
            # must stay unknown rather than banding them as the smallest tier.
            {"symbol": "ETF", "price": 10.0, "quote_source": "yahoo_quote"},
        ]
        snapshot = build_snapshot(quotes, {}, ("yahoo",), iso_utc(START))
        self.assertEqual(snapshot.row_for("MEGA").get("cap_tier"), "mega")
        self.assertEqual(snapshot.row_for("MID").get("cap_tier"), "mid")
        self.assertEqual(snapshot.row_for("NANO").get("cap_tier"), "nano")
        self.assertIsNone(snapshot.row_for("ETF").get("cap_tier"))
        self.assertIsNone(snapshot.row_for("ETF").get("market_cap"))

    def test_a_denominator_that_is_not_a_real_price_yields_none_not_an_astronomical_percent(self):
        # Observed live on 2026-09-18: Yahoo reported previousClose ~1.667e-14 for BSMA,
        # which produced change_pct/gap_pct of +1.5e17 and ranked it #1 in both
        # top_pct_gainers and gap_up. The value is finite, so an is-finite guard passes
        # it; only a real-price floor on the denominator rejects it.
        quotes = [{"symbol": "BSMA", "price": 25.06, "previous_close": 1.6676e-14,
                   "open": 25.0, "quote_source": "yahoo_quote"}]
        row = build_snapshot(quotes, {}, ("yahoo",), iso_utc(START)).row_for("BSMA")
        self.assertIsNone(row.get("change_pct"))
        self.assertIsNone(row.get("gap_pct"))
        # a normal sub-dollar price is still perfectly computable -- the floor only
        # rejects values below the finest US quote increment, not cheap stocks
        quotes = [{"symbol": "PENNY", "price": 0.02, "previous_close": 0.01,
                   "quote_source": "yahoo_quote"}]
        row = build_snapshot(quotes, {}, ("yahoo",), iso_utc(START)).row_for("PENNY")
        self.assertAlmostEqual(row.get("change_pct"), 100.0)

    def test_quote_only_tier_populates_session_level_and_trend_fields_from_the_quote(self):
        # Verified live: Yahoo's v7 quote already returns open/day high/day low/previous
        # close/52w high/52w low/50d+200d averages for every symbol in the sweep. A
        # full-market snapshot must use them for the ~99% of rows with no bars, instead
        # of reporting those features permanently unavailable.
        quotes = [{
            "symbol": "X", "price": 110.0, "change_percent": 0.10, "previous_close": 100.0,
            "open": 101.0, "day_high": 110.0, "day_low": 99.0,
            "fifty_two_week_high": 120.0, "fifty_two_week_low": 50.0,
            "fifty_day_average": 105.0, "two_hundred_day_average": 90.0,
            "quote_source": "yahoo_quote",
        }]
        row = build_snapshot(quotes, {}, ("yahoo",), iso_utc(START)).row_for("X")
        self.assertEqual(row.get("feature_tier"), "quote")
        self.assertAlmostEqual(row.get("previous_close"), 100.0)
        self.assertAlmostEqual(row.get("session_open"), 101.0)
        self.assertAlmostEqual(row.get("session_high"), 110.0)
        self.assertAlmostEqual(row.get("session_low"), 99.0)
        self.assertAlmostEqual(row.get("sma50"), 105.0)
        self.assertAlmostEqual(row.get("sma200"), 90.0)
        self.assertAlmostEqual(row.get("high_52w"), 120.0)
        self.assertAlmostEqual(row.get("low_52w"), 50.0)
        # and the features derived from them now resolve instead of staying None
        self.assertAlmostEqual(row.get("gap_pct"), 1.0)
        self.assertAlmostEqual(row.get("from_open_pct"), 100.0 * (110.0 / 101.0 - 1.0))
        self.assertTrue(row.get("is_new_hod"))
        self.assertFalse(row.get("is_new_lod"))
        self.assertEqual(row.get("trend_state"), "UP")
        # 20-day extremes have no quote equivalent and must stay unknown, not invented
        self.assertIsNone(row.get("is_new_20d_high"))

    def test_the_real_previous_close_field_wins_over_reconstructing_it_from_change_percent(self):
        quotes = [{"symbol": "X", "price": 110.0, "change_percent": 0.5, "previous_close": 100.0,
                   "quote_source": "yahoo_quote"}]
        row = build_snapshot(quotes, {}, ("yahoo",), iso_utc(START)).row_for("X")
        self.assertAlmostEqual(row.get("previous_close"), 100.0)

    def test_locally_computed_bars_win_over_the_providers_own_averages(self):
        # A detail-scanned symbol must use indicators computed here, never the provider's
        # trailing averages -- otherwise two rows in one snapshot would hold values
        # computed by different methods under the same field name.
        bars = [Bar(iso_utc(START + timedelta(days=i)), 10.0, 10.0, 10.0, 10.0, 100, False) for i in range(60)]
        quotes = [{"symbol": "X", "price": 10.0, "fifty_day_average": 999.0, "open": 777.0,
                   "quote_source": "yahoo_quote"}]
        row = build_snapshot(quotes, {"X": bars}, ("yahoo",), iso_utc(START)).row_for("X")
        self.assertEqual(row.get("feature_tier"), "bars")
        self.assertAlmostEqual(row.get("sma50"), 10.0)
        self.assertAlmostEqual(row.get("session_open"), 10.0)

    def test_a_quote_without_the_optional_fields_leaves_them_none_not_zero(self):
        quotes = [{"symbol": "X", "price": 110.0, "quote_source": "yahoo_quote"}]
        row = build_snapshot(quotes, {}, ("yahoo",), iso_utc(START)).row_for("X")
        for feature_id in ("session_open", "session_high", "session_low", "sma50", "sma200",
                           "high_52w", "low_52w", "previous_close"):
            self.assertIsNone(row.get(feature_id), f"{feature_id} should be None, not fabricated")

    def test_a_minus_100_percent_quote_change_never_divides_by_zero(self):
        quotes = [{"symbol": "X", "price": 0.0, "change_percent": -1.0, "quote_source": "yahoo_quote"}]
        snapshot = build_snapshot(quotes, {}, ("yahoo",), iso_utc(START))
        row = snapshot.row_for("X")
        self.assertIsNone(row.get("previous_close"))
        self.assertIsNone(row.get("change_pct"))


class CoverageDenominatorTests(unittest.TestCase):
    def test_coverage_reflects_actual_valid_over_eligible_not_100_percent_by_omission(self):
        quotes, bars_by_symbol = make_universe(200)
        snapshot = build_snapshot(quotes, bars_by_symbol, ("yahoo",), MARKET_AS_OF)
        coverage = snapshot.metadata.coverage
        self.assertEqual(coverage["quote"].eligible, snapshot.metadata.symbol_count)
        for dimension in ("sector", "industry", "exchange", "security_type", "sma200", "rsi", "adx"):
            metric = coverage[dimension]
            self.assertLessEqual(metric.valid, metric.eligible)
            self.assertGreater(metric.eligible, 0)
            self.assertEqual(metric.eligible, snapshot.metadata.symbol_count)


class AtomicPublicationTests(unittest.TestCase):
    def test_reader_never_sees_a_partial_snapshot(self):
        store = FeatureSnapshotStore()
        self.assertIsNone(store.current())
        quotes, bars_by_symbol = make_universe(50, seed=1)
        snap1 = build_snapshot(quotes, bars_by_symbol, ("yahoo",), MARKET_AS_OF, snapshot_id="v1")
        store.publish(snap1)
        self.assertIs(store.current(), snap1)
        quotes2, bars_by_symbol2 = make_universe(50, seed=2)
        snap2 = build_snapshot(quotes2, bars_by_symbol2, ("yahoo",), MARKET_AS_OF, snapshot_id="v2")
        store.publish(snap2)
        self.assertEqual(snap1.metadata.snapshot_id, "v1")
        self.assertIs(store.current(), snap2)

    def test_version_increments_monotonically(self):
        store = FeatureSnapshotStore()
        quotes, bars_by_symbol = make_universe(10)
        for i in range(5):
            store.publish(build_snapshot(quotes, bars_by_symbol, ("yahoo",), MARKET_AS_OF, snapshot_id=f"v{i}"))
        self.assertEqual(store.version(), 5)

    def test_many_concurrent_readers_and_a_repeated_publisher_never_observe_mismatch(self):
        # Pre-build every snapshot up front -- this test is about publish()/current()'s
        # atomicity under concurrency, not about how fast synthetic fixture generation
        # (make_universe's random bar synthesis) happens to be.
        store = FeatureSnapshotStore()
        prebuilt = []
        for i in range(30):
            quotes, bars_by_symbol = make_universe(30, seed=100 + i)
            prebuilt.append(build_snapshot(quotes, bars_by_symbol, ("yahoo",), MARKET_AS_OF, snapshot_id=f"pub{i}"))
        store.publish(prebuilt[0])
        errors: list[str] = []
        stop = threading.Event()

        def reader():
            while not stop.is_set():
                snapshot = store.current()
                if snapshot is None:
                    continue
                if snapshot.metadata.symbol_count != len(snapshot.rows):
                    errors.append(f"mismatch: metadata={snapshot.metadata.symbol_count} rows={len(snapshot.rows)}")
                    stop.set()

        def publisher():
            for snapshot in prebuilt:
                store.publish(snapshot)
            stop.set()

        readers = [threading.Thread(target=reader) for _ in range(8)]
        pub = threading.Thread(target=publisher)
        for t in readers:
            t.start()
        pub.start()
        pub.join(10)
        stop.set()
        for t in readers:
            t.join(5)
        self.assertEqual(errors, [])
        self.assertGreaterEqual(store.version(), 30)

    def test_publish_rejects_a_non_snapshot(self):
        store = FeatureSnapshotStore()
        with self.assertRaises(TypeError):
            store.publish({"not": "a snapshot"})


class QueryLayerTests(unittest.TestCase):
    def setUp(self):
        quotes, bars_by_symbol = make_universe(300, seed=3)
        self.snapshot = build_snapshot(quotes, bars_by_symbol, ("yahoo",), MARKET_AS_OF)

    def test_filter_returns_only_matching_rows(self):
        rows = query_filter(self.snapshot, lambda r: (r.get("change_pct") or -999) > 0)
        for row in rows:
            self.assertGreater(row.get("change_pct"), 0)

    def test_sort_missing_values_rank_last(self):
        ordered = query_sort(self.snapshot.rows, "rs_market", descending=True)
        values = [row.get("rs_market") for row in ordered]
        non_none = [v for v in values if v is not None]
        self.assertEqual(non_none, sorted(non_none, reverse=True))
        first_none_index = next((i for i, v in enumerate(values) if v is None), len(values))
        self.assertTrue(all(v is not None for v in values[:first_none_index]))

    def test_multi_sort_uses_symbol_as_final_tiebreak(self):
        ordered = query_multi_sort(self.snapshot.rows, [("sector", False)])
        symbols_in_first_group = [row.symbol for row in ordered if row.get("sector") == ordered[0].get("sector")]
        self.assertEqual(symbols_in_first_group, sorted(symbols_in_first_group))

    def test_groupby_sector_excludes_rows_with_unknown_sector(self):
        result = query_groupby(self.snapshot.rows, "sector", "change_pct")
        self.assertNotIn("None", result)
        self.assertNotIn(None, result)
        for stats in result.values():
            self.assertIn("count", stats)
            self.assertIn("mean", stats)
            self.assertIn("breadth", stats)

    def test_projection_only_converts_requested_rows_and_fields(self):
        top5 = query_sort(self.snapshot.rows, "dollar_volume", descending=True)[:5]
        projected = query_project(top5, ["symbol", "last", "change_pct"], limit=5)
        self.assertEqual(len(projected), 5)
        for record in projected:
            self.assertIn("symbol", record)
            self.assertIn("last", record)
            self.assertIn("change_pct", record)


class ScanDslCompilationTests(unittest.TestCase):
    def setUp(self):
        quotes, bars_by_symbol = make_universe(200, seed=5)
        self.snapshot = build_snapshot(quotes, bars_by_symbol, ("yahoo",), MARKET_AS_OF)

    def test_valid_expression_compiles_and_filters(self):
        clauses = compile_scan_dsl("last > 10")
        filtered = apply_scan_dsl(self.snapshot.rows, clauses)
        for row in filtered:
            self.assertGreater(row.get("last"), 10)

    def test_unknown_field_is_rejected(self):
        with self.assertRaises(ValueError):
            compile_scan_dsl("not_a_real_feature > 1")

    def test_no_eval_or_exec_possible(self):
        with self.assertRaises(ValueError):
            compile_scan_dsl("__import__('os').system('echo hi') > 0")


class NetworkGuardTests(unittest.TestCase):
    """Every provider call must be impossible from a snapshot query. Monkeypatch every
    plausible provider entry point to raise, then prove every query still succeeds."""

    def test_queries_never_touch_a_provider(self):
        def _forbidden(*args, **kwargs):
            raise AssertionError("NETWORK ACCESS FROM SNAPSHOT QUERY")

        quotes, bars_by_symbol = make_universe(100, seed=9)
        snapshot = build_snapshot(quotes, bars_by_symbol, ("yahoo",), MARKET_AS_OF)
        with mock.patch("urllib.request.urlopen", side_effect=_forbidden), \
             mock.patch("socket.socket.connect", side_effect=_forbidden):
            filtered = query_filter(snapshot, lambda r: r.get("last") is not None)
            sorted_rows = query_sort(filtered, "change_pct")
            multi = query_multi_sort(filtered, [("sector", False), ("rs_market", True)])
            grouped = query_groupby(filtered, "sector", "change_pct")
            projected = query_project(multi[:20], ["symbol", "last"], limit=20)
            clauses = compile_scan_dsl("last > 1")
            dsl_filtered = apply_scan_dsl(filtered, clauses)
        self.assertIsInstance(sorted_rows, tuple)
        self.assertIsInstance(grouped, dict)
        self.assertEqual(len(projected), min(20, len(multi)))
        self.assertIsInstance(dsl_filtered, tuple)


if __name__ == "__main__":
    unittest.main()
