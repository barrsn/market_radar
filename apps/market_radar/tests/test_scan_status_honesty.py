"""Scan status must say PARTIAL only for real failures (2026-12-03 live findings):
young listings tripped the Yahoo circuit breaker and failed healthy symbols, and warrants /
units / rights that Yahoo never quotes made every full-market scan read PARTIAL. No network."""
from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from backend.market_data import InsufficientHistory, ProviderError, YahooProvider, provider_level_failure
from backend.scanner import is_derivative_listing
from backend.schemas import ScanRequest
from backend.server import AppContext
from tests.test_full_market_pipeline import FakeBatchProvider, StubUniverses

ROOT = Path(__file__).resolve().parents[1]
AS_OF = "2026-07-30T14:00:00Z"


class BreakerTests(unittest.TestCase):
    def test_only_provider_level_failures_count(self):
        self.assertTrue(provider_level_failure("provider_unavailable:HTTPError:HTTP Error 429: Too Many Requests"))
        self.assertTrue(provider_level_failure("provider_unavailable:HTTPError:HTTP Error 503: x"))
        self.assertTrue(provider_level_failure("provider_unavailable:URLError:<urlopen error>"))
        self.assertFalse(provider_level_failure("provider_unavailable:HTTPError:HTTP Error 404: Not Found"))
        self.assertFalse(provider_level_failure("insufficient_history:62/120"))
        self.assertFalse(provider_level_failure("'NoneType' object is not subscriptable"))

    def _provider(self, payload_or_error):
        cache = mock.Mock()
        cache.get.return_value = None
        provider = YahooProvider(cache)
        def fake(*_args, **_kwargs):
            if isinstance(payload_or_error, Exception):
                raise payload_or_error
            return payload_or_error
        provider._request_json = fake
        return provider

    def test_young_listings_do_not_open_the_circuit(self):
        provider = self._provider({"chart": {}})
        provider._parse_chart = lambda *_args: [object()] * 60  # the provider answered with 60 bars
        for _ in range(5):
            with self.assertRaises(InsufficientHistory):
                provider.fetch_bars("NEWIPO", "1d", AS_OF, 120)
        self.assertFalse(provider.status()["circuit_open"])

    def test_throttling_still_opens_the_circuit(self):
        provider = self._provider(ProviderError("provider_unavailable:HTTPError:HTTP Error 429: Too Many Requests"))
        for _ in range(3):
            with self.assertRaises(ProviderError):
                provider.fetch_bars("AAPL", "1d", AS_OF, 120)
        self.assertTrue(provider.status()["circuit_open"])

    def test_unknown_tickers_do_not_open_the_circuit(self):
        provider = self._provider(ProviderError("provider_unavailable:HTTPError:HTTP Error 404: Not Found"))
        for _ in range(5):
            with self.assertRaises(ProviderError):
                provider.fetch_bars("GONE", "1d", AS_OF, 120)
        self.assertFalse(provider.status()["circuit_open"])


class ScanStatusTests(unittest.TestCase):
    def run_scan(self, provider_cls, symbols):
        with tempfile.TemporaryDirectory() as td:
            app = AppContext(ROOT, Path(td), "test", True)
            provider = provider_cls(ROOT / "fixtures/demo-bars.json")
            app.providers["yahoo"] = provider
            app.engine.providers = app.providers
            app.engine.universes = StubUniverses(symbols)
            request = ScanRequest("momentum_acceleration", "1d", "us_all", "yahoo", 50, 100_000, "setup_quality", AS_OF,
                                  "two_stage", 25, 2.0, 1000.0, 2_000_000)
            result, _ = app.engine.run(request, threading.Event())
        return result

    def test_unquoted_derivatives_and_young_listings_are_exclusions_not_failures(self):
        self.assertTrue(is_derivative_listing("AAC.W") and is_derivative_listing("AAC.U") and is_derivative_listing("XYZ.R"))
        self.assertFalse(is_derivative_listing("BRK.B") or is_derivative_listing("PFDM"))
        symbols = [f"T{i:04d}" for i in range(1200)] + [f"S{i:03d}.W" for i in range(40)]

        class Provider(FakeBatchProvider):
            def fetch_quotes(self, symbols, cancel_event=None, progress=None):
                rows, _ = super().fetch_quotes([s for s in symbols if not s.endswith(".W")], cancel_event, progress)
                return rows, [{"symbol": s, "code": "quote_missing", "message": "No quote returned"} for s in symbols if s.endswith(".W")]

            def fetch_bars(self, symbol, timeframe, as_of, required, cancel_event=None):
                if len(self.detail_symbols) % 3 == 0:  # every third detailed symbol is a recent listing
                    self.detail_symbols.append(symbol)
                    raise InsufficientHistory(f"insufficient_history:60/{required}")
                return super().fetch_bars(symbol, timeframe, as_of, required, cancel_event)

        result = self.run_scan(Provider, symbols)
        self.assertEqual([f for f in result["failures"] if f["code"] in ("quote_missing", "insufficient_history")], [])
        self.assertEqual(result["exclusions"]["derivative_not_quoted"], 40)
        self.assertGreater(result["exclusions"]["insufficient_history"], 0)
        self.assertLess(result["market_coverage_ratio"], 1.0)  # the raw ratio stays honest
        self.assertEqual(result["status"], "completed")

    def test_a_missing_common_stock_quote_still_makes_it_partial(self):
        symbols = [f"T{i:04d}" for i in range(1200)]

        class Provider(FakeBatchProvider):
            def fetch_quotes(self, symbols, cancel_event=None, progress=None):
                rows, _ = super().fetch_quotes(symbols[:-5], cancel_event, progress)
                return rows, [{"symbol": s, "code": "quote_missing", "message": "No quote returned"} for s in symbols[-5:]]

        self.assertEqual(self.run_scan(Provider, symbols)["status"], "partial")


if __name__ == "__main__":
    unittest.main()
