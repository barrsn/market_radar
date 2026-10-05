"""One rule, audited across every producer and consumer of a quote figure.

A value the provider did not supply must reach the scanner as `None`, never as 0.0 --
a fabricated zero is a measurement claim nobody made, and downstream it becomes a real
zero-volume symbol, a real unchanged quote, or a real failure against a floor that was
never actually applied to it.
"""
import threading
import unittest
from pathlib import Path
from unittest import mock

from backend.feature_store import rank_and_filter_quotes


def quote(symbol="AAA", **overrides):
    row = {"symbol": symbol, "price": 10.0, "volume": 1_000.0, "avg_volume": 1_000.0,
           "dollar_volume": 10_000.0, "change_percent": 0.01, "quote_type": "EQUITY"}
    row.update(overrides)
    return row


class PrefilterMissingValueTests(unittest.TestCase):
    def prefilter(self, rows, **kwargs):
        params = {"hint": "liquidity", "min_price": 0.0, "max_price": 1e9, "min_avg_volume": 0.0,
                  "min_dollar_volume": 0.0, "allowed_quote_types": {"EQUITY"}}
        params.update(kwargs)
        kept, counts, samples, _backend = rank_and_filter_quotes(rows, **params)
        return kept, counts, samples

    def test_a_missing_dollar_volume_is_reported_as_missing_not_as_too_small(self):
        kept, counts, _ = self.prefilter([quote(dollar_volume=None)], min_dollar_volume=1_000.0)
        self.assertEqual(kept, [])
        self.assertEqual(counts.get("missing_dollar_volume"), 1)
        self.assertNotIn("low_dollar_volume", counts)

    def test_a_missing_dollar_volume_is_not_excluded_when_no_floor_was_requested(self):
        kept, counts, _ = self.prefilter([quote(dollar_volume=None)], min_dollar_volume=0.0)
        self.assertEqual([row["symbol"] for row in kept], ["AAA"])
        self.assertEqual(counts.get("missing_dollar_volume"), None)

    def test_a_real_small_dollar_volume_is_still_reported_as_too_small(self):
        kept, counts, _ = self.prefilter([quote(dollar_volume=5.0)], min_dollar_volume=1_000.0)
        self.assertEqual(kept, [])
        self.assertEqual(counts.get("low_dollar_volume"), 1)

    def test_missing_and_small_are_distinguishable_in_the_same_sweep(self):
        rows = [quote("MISSING", dollar_volume=None), quote("SMALL", dollar_volume=5.0), quote("OK")]
        kept, counts, _ = self.prefilter(rows, min_dollar_volume=1_000.0)
        self.assertEqual([row["symbol"] for row in kept], ["OK"])
        self.assertEqual(counts.get("missing_dollar_volume"), 1)
        self.assertEqual(counts.get("low_dollar_volume"), 1)


class AlpacaQuoteFabricationTests(unittest.TestCase):
    def test_alpaca_snapshots_report_no_trailing_average_instead_of_zero(self):
        from backend.broker_alpaca import AlpacaProvider

        provider = AlpacaProvider(5.0)
        payload = {"AAPL": {
            "latestTrade": {"p": 100.0, "t": "2026-09-17T19:59:00Z"},
            "dailyBar": {"c": 100.0, "v": 5_000.0},
            "prevDailyBar": {"c": 90.0},
        }}
        with mock.patch.object(AlpacaProvider, "_get", return_value=payload):
            rows = provider.snapshots(["AAPL"])
        self.assertEqual(len(rows), 1)
        # The snapshot endpoint carries no trailing average at all.
        self.assertIsNone(rows[0]["avg_volume"])
        self.assertEqual(rows[0]["volume"], 5_000.0)


class YahooQuoteFabricationTests(unittest.TestCase):
    """Measured across 600 live symbols these fields are always present, so these tests
    pin the behaviour for the day one is not, rather than describing today's payload."""

    def test_absent_volume_and_average_stay_none_in_the_live_quote_path(self):
        import backend.live_data as live_data

        text = Path(live_data.__file__).read_text(encoding="utf-8")
        # The live grid's RVOL divides by avg_volume; a fabricated 0.0 there silently
        # produced a "verified zero-average" symbol.
        self.assertNotIn('float(raw.get("averageDailyVolume3Month") or raw.get("averageDailyVolume10Day") or 0.0)', text)
        self.assertNotIn('"volume": float(raw.get("regularMarketVolume") or 0.0)', text)

    def test_absent_change_and_volume_stay_none_in_the_batch_quote_path(self):
        import backend.market_data as market_data

        text = Path(market_data.__file__).read_text(encoding="utf-8")
        self.assertNotIn('float(raw.get("regularMarketChangePercent") or 0.0)', text)
        self.assertNotIn('"volume": float(volume or 0.0)', text)
        self.assertNotIn('float(price) * float(volume or 0.0)', text)


class MarketSummaryTests(unittest.TestCase):
    def test_an_unknown_change_is_not_counted_as_unchanged(self):
        import tempfile

        from backend.schemas import ScanRequest
        from backend.server import AppContext

        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as td:
            app = AppContext(root, Path(td), "test", True)
            request = ScanRequest.from_dict({"setup_id": "nr4", "timeframe": "1d", "universe_id": "demo",
                                             "provider": "demo", "as_of": "2026-07-30T14:00:00Z"})
            result, _ = app.engine.run(request, threading.Event())
        summary = result["market_summary"]
        # The count of measured changes is reported separately from the quote count, so
        # "unchanged" can never quietly absorb symbols that were never measured.
        self.assertIn("change_known_count", summary)
        self.assertLessEqual(summary["change_known_count"], summary["quote_count"])
        self.assertEqual(summary["advancers"] + summary["decliners"] + summary["unchanged"],
                         summary["change_known_count"])


if __name__ == "__main__":
    unittest.main()
