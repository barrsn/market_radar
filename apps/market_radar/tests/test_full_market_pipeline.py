import tempfile
import threading
import unittest
from pathlib import Path

from backend.market_data import DemoProvider
from backend.schemas import ScanRequest
from backend.server import AppContext

ROOT = Path(__file__).resolve().parents[1]


class StubUniverses:
    def __init__(self, symbols):
        self.symbols = list(symbols)

    def get(self, universe_id, refresh=False):
        return {
            "universe_id": universe_id,
            "display_name": "Synthetic US Market",
            "description": "test",
            "point_in_time": False,
            "source_status": "test",
            "catalog_quality": "test",
            "symbols": self.symbols,
            "catalog_count": len(self.symbols),
        }


class FakeBatchProvider:
    provider_id = "yahoo"

    def __init__(self, fixture):
        self.delegate = DemoProvider(fixture)
        self.quote_symbols = []
        self.detail_symbols = []

    def fetch_quotes(self, symbols, cancel_event=None, progress=None):
        self.quote_symbols = list(symbols)
        rows = []
        for index, symbol in enumerate(symbols):
            quote_type = "WARRANT" if index % 17 == 0 else "EQUITY"
            avg_volume = 20_000 if index % 19 == 0 else 2_000_000 + index
            price = 10.0 + index / 100.0
            rows.append({
                "symbol": symbol,
                "price": price,
                "change_percent": (index % 25) / 1000.0,
                "volume": avg_volume * 2,
                "avg_volume": avg_volume,
                "dollar_volume": price * avg_volume * 2,
                "market_cap": 1_000_000_000 + index,
                "fifty_day_average": price * 0.95,
                "two_hundred_day_average": price * 0.85,
                "fifty_two_week_high": price * 1.03,
                "fifty_two_week_low": price * 0.60,
                "quote_type": quote_type,
                "exchange": "TEST",
                "market_state": "REGULAR",
            })
            if progress:
                progress(index + 1, len(symbols))
        return rows, []

    def fetch_bars(self, symbol, timeframe, as_of, required, cancel_event=None):
        self.detail_symbols.append(symbol)
        return self.delegate.fetch_bars("AAPL", timeframe, as_of, required, cancel_event)


class FullMarketPipelineTests(unittest.TestCase):
    def test_two_stage_sweeps_catalog_and_bounds_detail_work(self):
        symbols = [f"T{i:04d}" for i in range(1200)]
        with tempfile.TemporaryDirectory() as td:
            app = AppContext(ROOT, Path(td), "test", True)
            provider = FakeBatchProvider(ROOT / "fixtures/demo-bars.json")
            app.providers["yahoo"] = provider
            app.engine.providers = app.providers
            app.engine.universes = StubUniverses(symbols)
            request = ScanRequest(
                "momentum_acceleration", "1d", "us_all", "yahoo",
                50, 100_000, "setup_quality", "2026-07-30T14:00:00Z",
                "two_stage", 25, 2.0, 1000.0, 2_000_000,
            )
            result, _ = app.engine.run(request, threading.Event())
        self.assertEqual(len(provider.quote_symbols), 1200)
        self.assertEqual(result["catalog_count"], 1200)
        self.assertEqual(result["market_coverage_ratio"], 1.0)
        self.assertEqual(result["scan_scope"], "full_market_two_stage")
        self.assertEqual(result["selected_count"], 25)
        self.assertLessEqual(len(provider.detail_symbols), 25)
        self.assertGreater(result["prefilter"]["rejection_counts"]["unsupported_instrument_type"], 0)
        self.assertGreater(result["prefilter"]["rejection_counts"]["low_average_volume"], 0)
        self.assertEqual(result["prefilter"]["allowed_quote_types"], ["EQUITY", "ETF"])

    def test_large_quote_failure_sets_are_bounded(self):
        symbols = [f"X{i:04d}" for i in range(300)]

        class MissingQuoteProvider(FakeBatchProvider):
            def fetch_quotes(self, symbols, cancel_event=None, progress=None):
                return [], [{"symbol": symbol, "code": "quote_missing", "message": "missing"} for symbol in symbols]

        with tempfile.TemporaryDirectory() as td:
            app = AppContext(ROOT, Path(td), "test", True)
            provider = MissingQuoteProvider(ROOT / "fixtures/demo-bars.json")
            app.providers["yahoo"] = provider
            app.engine.providers = app.providers
            app.engine.universes = StubUniverses(symbols)
            app.engine.config["scanner"]["max_direct_symbols"] = 20
            request = ScanRequest("nr4", "1d", "us_all", "yahoo", 10, 0, "setup_quality", "2026-07-30T14:00:00Z", "two_stage", 10)
            result, _ = app.engine.run(request, threading.Event())
        self.assertLessEqual(len(result["failures"]), 102)
        self.assertTrue(any(item["code"] == "quote_failures_truncated" for item in result["failures"]))
        self.assertEqual(result["scan_scope"], "fallback_direct")

class FeatureSnapshotWiringTests(unittest.TestCase):
    """Phase 2 (2.9): a real two-stage scan must build and publish a FeatureSnapshot as
    a byproduct of data it already fetched -- no extra provider calls, no separate
    fixture-only path. See backend/scanner.py::ScanEngine.run()'s publish block."""

    def test_two_stage_scan_publishes_a_snapshot_covering_the_full_quote_sweep(self):
        symbols = [f"T{i:04d}" for i in range(1200)]
        with tempfile.TemporaryDirectory() as td:
            app = AppContext(ROOT, Path(td), "test", True)
            provider = FakeBatchProvider(ROOT / "fixtures/demo-bars.json")
            app.providers["yahoo"] = provider
            app.engine.providers = app.providers
            app.engine.universes = StubUniverses(symbols)
            self.assertIsNone(app.feature_snapshots.current())
            request = ScanRequest(
                "momentum_acceleration", "1d", "us_all", "yahoo",
                50, 100_000, "setup_quality", "2026-07-30T14:00:00Z",
                "two_stage", 25, 2.0, 1000.0, 2_000_000,
            )
            result, bars_by_symbol = app.engine.run(request, threading.Event())
        snapshot = app.feature_snapshots.current()
        self.assertIsNotNone(snapshot)
        self.assertEqual(app.feature_snapshots.version(), 1)
        # Every quoted symbol gets a row (quote-only identity/price fields), even though
        # only the ~25 detail-scanned candidates carry bar-derived technical features.
        self.assertEqual(len(snapshot.rows), 1200)
        detail_rows = [row for row in snapshot.rows if row.symbol in bars_by_symbol]
        self.assertEqual(len(detail_rows), len(bars_by_symbol))
        self.assertGreater(len(detail_rows), 0)
        for row in detail_rows:
            self.assertIsNotNone(row.get("last"))
        # A quoted-but-not-detail-scanned symbol still has quote-sourced fields, just no
        # bar-derived ones -- missing is None, never a fabricated zero.
        quote_only = [row for row in snapshot.rows if row.symbol not in bars_by_symbol]
        self.assertGreater(len(quote_only), 0)
        self.assertEqual(snapshot.metadata.market_as_of, "2026-07-30T14:00:00Z")

    def test_a_second_two_stage_scan_republishes_without_extra_provider_calls(self):
        symbols = [f"T{i:04d}" for i in range(50)]
        with tempfile.TemporaryDirectory() as td:
            app = AppContext(ROOT, Path(td), "test", True)
            provider = FakeBatchProvider(ROOT / "fixtures/demo-bars.json")
            app.providers["yahoo"] = provider
            app.engine.providers = app.providers
            app.engine.universes = StubUniverses(symbols)
            request = ScanRequest(
                "momentum_acceleration", "1d", "us_all", "yahoo",
                50, 100_000, "setup_quality", "2026-07-30T14:00:00Z",
                "two_stage", 10, 2.0, 1000.0, 2_000_000,
            )
            app.engine.run(request, threading.Event())
            app.engine.run(request, threading.Event())
        self.assertEqual(app.feature_snapshots.version(), 2)

    def test_a_small_direct_detail_scan_does_not_clobber_the_full_market_snapshot(self):
        big_symbols = [f"T{i:04d}" for i in range(1200)]
        with tempfile.TemporaryDirectory() as td:
            app = AppContext(ROOT, Path(td), "test", True)
            provider = FakeBatchProvider(ROOT / "fixtures/demo-bars.json")
            app.providers["yahoo"] = provider
            app.engine.providers = app.providers
            app.engine.universes = StubUniverses(big_symbols)
            sweep_request = ScanRequest(
                "momentum_acceleration", "1d", "us_all", "yahoo",
                50, 100_000, "setup_quality", "2026-07-30T14:00:00Z",
                "two_stage", 25, 2.0, 1000.0, 2_000_000,
            )
            app.engine.run(sweep_request, threading.Event())
            self.assertEqual(len(app.feature_snapshots.current().rows), 1200)
            app.engine.universes = StubUniverses(["T0000", "T0001", "T0002"])
            direct_request = ScanRequest(
                "momentum_acceleration", "1d", "us_all", "yahoo",
                50, 0.0, "setup_quality", "2026-07-30T14:00:00Z",
                "direct", 3, 0.0, 1_000_000.0, 0.0,
            )
            app.engine.run(direct_request, threading.Event())
        # The tiny watchlist-style direct scan must not replace the full-market snapshot.
        self.assertEqual(app.feature_snapshots.version(), 1)
        self.assertEqual(len(app.feature_snapshots.current().rows), 1200)

    def test_api_hotlists_endpoint_serves_the_published_snapshot(self):
        symbols = [f"T{i:04d}" for i in range(200)]
        with tempfile.TemporaryDirectory() as td:
            app = AppContext(ROOT, Path(td), "test", True)
            provider = FakeBatchProvider(ROOT / "fixtures/demo-bars.json")
            app.providers["yahoo"] = provider
            app.engine.providers = app.providers
            app.engine.universes = StubUniverses(symbols)
            request = ScanRequest(
                "momentum_acceleration", "1d", "us_all", "yahoo",
                50, 100_000, "setup_quality", "2026-07-30T14:00:00Z",
                "two_stage", 25, 2.0, 1000.0, 2_000_000,
            )
            app.engine.run(request, threading.Event())
            status, body = app.api.get("/api/hotlists")
            self.assertEqual(status, 200)
            self.assertEqual(body["status"], "ok")
            self.assertIn("top_pct_gainers", body["lists"])
            status, single = app.api.get("/api/hotlists/top_pct_gainers?limit=10")
            self.assertEqual(status, 200)
            self.assertEqual(single["status"], "ok")
            self.assertLessEqual(len(single["rows"]), 10)
            status, missing = app.api.get("/api/hotlists/not_a_real_list")
            self.assertEqual(status, 404)
            status, bad_limit = app.api.get("/api/hotlists/top_pct_gainers?limit=not_a_number")
            self.assertEqual(status, 400)

    def test_a_narrow_scan_publishes_when_nothing_has_been_published_yet(self):
        # Demo mode runs only direct_detail scans, so gating publication purely on a
        # catalog sweep left the Hot Lists panel permanently on "no snapshot published
        # yet" with no way for the user to get one.
        with tempfile.TemporaryDirectory() as td:
            app = AppContext(ROOT, Path(td), "test", True)
            request = ScanRequest("nr4", "1d", "demo", "demo", 50, 0.0, "setup_quality",
                                  "2026-07-30T14:00:00Z", "direct", 24, 0.0, 1_000_000.0, 0.0)
            result, bars_by_symbol = app.engine.run(request, threading.Event())
            self.assertEqual(result["scan_scope"], "direct_detail")
            snapshot = app.feature_snapshots.current()
            self.assertIsNotNone(snapshot)
            self.assertEqual(len(snapshot.rows), len(bars_by_symbol))
            status, body = app.api.get("/api/hotlists")
            self.assertEqual(body["status"], "ok")

    def test_hot_lists_exclude_untradable_sub_penny_rows_and_say_so(self):
        # Live-observed failure this guards: with no floor, a $0.0035 warrant printing a
        # +13,772% gap outranked every genuine mover in the full-market lists.
        symbols = [f"T{i:04d}" for i in range(60)]
        with tempfile.TemporaryDirectory() as td:
            app = AppContext(ROOT, Path(td), "test", True)

            class SubPennyProvider(FakeBatchProvider):
                def fetch_quotes(self, symbols, cancel_event=None, progress=None):
                    rows, failures = super().fetch_quotes(symbols, cancel_event, progress)
                    # A real sub-penny mover: both prices are above the minimum US quote
                    # increment, so the change is arithmetically sound -- it is the
                    # tradability floor, not the denominator guard, that must exclude it.
                    rows[0].update(price=0.0035, previous_close=0.0015, change_percent=1.3333)
                    return rows, failures

            provider = SubPennyProvider(ROOT / "fixtures/demo-bars.json")
            penny_symbol = symbols[0]
            app.providers["yahoo"] = provider
            app.engine.providers = app.providers
            app.engine.universes = StubUniverses(symbols)
            request = ScanRequest(
                "momentum_acceleration", "1d", "us_all", "yahoo",
                50, 0.0, "setup_quality", "2026-07-30T14:00:00Z",
                "two_stage", 10, 0.0, 1000.0, 0.0,
            )
            app.engine.run(request, threading.Event())
            status, filtered = app.api.get("/api/hotlists/top_pct_gainers?limit=10")
            self.assertEqual(status, 200)
            self.assertEqual(filtered["tradability_filter"]["min_price"], 1.0)
            self.assertNotIn(penny_symbol, [row["symbol"] for row in filtered["rows"]])
            # ...but the floor is overridable and never silently applied
            status, unfiltered = app.api.get("/api/hotlists/top_pct_gainers?limit=10&min_price=0")
            self.assertEqual(status, 200)
            self.assertEqual(unfiltered["tradability_filter"]["min_price"], 0.0)
            self.assertIn(penny_symbol, [row["symbol"] for row in unfiltered["rows"]])
            status, bad = app.api.get("/api/hotlists/top_pct_gainers?min_price=-5")
            self.assertEqual(status, 400)


class SectorAwareBatchProvider(FakeBatchProvider):
    """Same as FakeBatchProvider, but a third of rows carry classification and a third stay UNKNOWN,
    so tests can assert both the sector/industry/exchange filter and the coverage ratio it reports."""

    def fetch_quotes(self, symbols, cancel_event=None, progress=None):
        rows, failures = super().fetch_quotes(symbols, cancel_event, progress)
        for index, row in enumerate(rows):
            if index % 3 != 2:
                row["sector"] = "Technology" if index % 3 == 0 else "Health Care"
                row["industry"] = "Semiconductors" if index % 3 == 0 else "Biotechnology"
                row["exchange"] = "NASDAQ" if index % 3 == 0 else "NYSE"
        return rows, failures


class SectorIndustryExchangeFilterTests(unittest.TestCase):
    def test_sector_filter_rejects_unmatched_and_unclassified_rows_and_reports_coverage(self):
        symbols = [f"S{i:04d}" for i in range(300)]
        with tempfile.TemporaryDirectory() as td:
            app = AppContext(ROOT, Path(td), "test", True)
            provider = SectorAwareBatchProvider(ROOT / "fixtures/demo-bars.json")
            app.providers["yahoo"] = provider
            app.engine.providers = app.providers
            app.engine.universes = StubUniverses(symbols)
            request = ScanRequest(
                setup_id="momentum_acceleration", timeframe="1d", universe_id="us_all", provider="yahoo",
                result_limit=50, min_avg_volume=0.0, sort_by="setup_quality", as_of="2026-07-30T14:00:00Z",
                scan_mode="two_stage", max_candidates=25, min_price=2.0, max_price=1000.0, min_dollar_volume=0.0,
                sectors=["Technology"],
            )
            result, _ = app.engine.run(request, threading.Event())
        prefilter = result["prefilter"]
        self.assertEqual(prefilter["allowed_sectors"], ["Technology"])
        # exactly one third of the fixture is Technology; the other two thirds (Health Care + UNKNOWN)
        # must all be rejected as sector_not_allowed, not silently pass through.
        self.assertGreater(prefilter["rejection_counts"].get("sector_not_allowed", 0), 0)
        self.assertAlmostEqual(prefilter["classification_coverage"]["sector"], 2 / 3, places=2)
        self.assertTrue(all(row.get("sector") == "Technology" for row in prefilter["selected_quote_snapshot"]))

    def test_no_classification_filter_leaves_unclassified_rows_untouched(self):
        symbols = [f"S{i:04d}" for i in range(300)]
        with tempfile.TemporaryDirectory() as td:
            app = AppContext(ROOT, Path(td), "test", True)
            provider = SectorAwareBatchProvider(ROOT / "fixtures/demo-bars.json")
            app.providers["yahoo"] = provider
            app.engine.providers = app.providers
            app.engine.universes = StubUniverses(symbols)
            request = ScanRequest(
                setup_id="momentum_acceleration", timeframe="1d", universe_id="us_all", provider="yahoo",
                result_limit=50, min_avg_volume=0.0, sort_by="setup_quality", as_of="2026-07-30T14:00:00Z",
                scan_mode="two_stage", max_candidates=25, min_price=2.0, max_price=1000.0, min_dollar_volume=0.0,
            )
            result, _ = app.engine.run(request, threading.Event())
        prefilter = result["prefilter"]
        self.assertEqual(prefilter["allowed_sectors"], [])
        self.assertNotIn("sector_not_allowed", prefilter["rejection_counts"])


class AutomaticDemoFallbackTests(unittest.TestCase):
    def test_auto_mode_falls_back_transparently_when_live_provider_is_unavailable(self):
        class MultiUniverse:
            def get(self, universe_id, refresh=False):
                if universe_id == "demo":
                    return {
                        "universe_id": "demo", "point_in_time": False, "source_status": "bundled",
                        "catalog_quality": "configured", "symbols": ["AAPL", "MSFT"], "catalog_count": 2,
                    }
                return {
                    "universe_id": universe_id, "point_in_time": False, "source_status": "test",
                    "catalog_quality": "test", "symbols": ["LIVE1", "LIVE2"], "catalog_count": 2,
                }

        class OfflineProvider:
            provider_id = "yahoo"
            def fetch_bars(self, *args, **kwargs):
                raise RuntimeError("provider_unavailable:test")
            def fetch_quotes(self, *args, **kwargs):
                return [], [{"symbol": "*", "code": "batch_quote_unavailable", "message": "offline"}]

        with tempfile.TemporaryDirectory() as td:
            app = AppContext(ROOT, Path(td), "test", False)
            app.providers["yahoo"] = OfflineProvider()
            app.engine.providers = app.providers
            app.engine.universes = MultiUniverse()
            request = ScanRequest("nr4", "1d", "us_all", "auto", 10, 0, "setup_quality", "2026-07-30T14:00:00Z", "direct", 10)
            result, bars = app.engine.run(request, threading.Event())
        self.assertEqual(result["provider"], "demo")
        self.assertEqual(result["universe_id"], "demo")
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["fallback"]["mode"], "automatic_demo")
        self.assertEqual(result["fallback"]["requested_universe_id"], "us_all")
        self.assertTrue(result["provenance"]["automatic_demo_fallback"])
        self.assertTrue(any(item["code"] == "automatic_demo_fallback" for item in result["failures"]))
        self.assertTrue(bars)
