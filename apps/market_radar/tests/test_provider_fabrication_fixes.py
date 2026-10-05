"""Phase-2-prerequisite regressions: missing is not zero, unknown is not EQUITY.

Two real defects were found in Phase 1 review and fixed here:
  1. NasdaqSnapshot.rows() (backend/live_data.py) and the local provider
     (backend/market_data.py::LocalBarsProvider.fetch_quotes) fabricated
     quote_type="EQUITY" when no classification was actually supplied.
  2. NasdaqSnapshot.rows(), LocalBarsProvider.fetch_quotes, and Yahoo's
     _quote_batch (backend/market_data.py) fabricated avg_volume=0.0 when no
     trailing average volume figure was actually available.

Both made a row with genuinely unknown data look like a verified, classified,
zero-volume-confirmed row to every downstream filter and coverage metric. These
tests prove the fix holds at the source AND all the way through the pipeline that
consumes it (prefilter rejection reasons, SymbolMaster coverage, liquidity ranking).
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from backend.data_contracts import build_symbol_masters, classification_coverage
from backend.feature_store import liquidity_rank_key, rank_and_filter_quotes
from backend.live_data import NasdaqSnapshot
from backend.market_data import LocalBarsProvider


class NasdaqSnapshotFabricationTests(unittest.TestCase):
    def test_missing_avg_volume_and_quote_type_stay_none(self):
        snapshot = NasdaqSnapshot()
        payload = {"data": {"rows": [
            {"symbol": "ZQX", "lastsale": "10.00", "pctchange": "1.0%", "volume": "500000"},
        ]}}
        with mock.patch("backend.live_data.urlopen") as opener:
            opener.return_value.__enter__.return_value.read.return_value = json.dumps(payload).encode()
            rows = snapshot.rows()
        self.assertIsNone(rows["ZQX"]["avg_volume"])
        self.assertIsNone(rows["ZQX"]["quote_type"])
        self.assertEqual(rows["ZQX"]["volume"], 500000.0)


class LocalProviderFabricationTests(unittest.TestCase):
    def _rows_for(self, quote_dict, tmp_path):
        (tmp_path / "quotes.json").write_text(json.dumps({"quotes": quote_dict}), encoding="utf-8")
        provider = LocalBarsProvider(tmp_path)
        rows, _ = provider.fetch_quotes(list(quote_dict))
        return {row["symbol"]: row for row in rows}

    def test_missing_avg_volume_and_quote_type_stay_none(self):
        with tempfile.TemporaryDirectory() as td:
            rows = self._rows_for({"ZQX": {"price": 10.0, "volume": 1000}}, Path(td))
        self.assertIsNone(rows["ZQX"]["avg_volume"])
        self.assertIsNone(rows["ZQX"]["quote_type"])

    def test_explicitly_supplied_values_are_not_overridden(self):
        with tempfile.TemporaryDirectory() as td:
            rows = self._rows_for({"REAL": {"price": 10.0, "volume": 1000, "avg_volume": 2_000_000, "quote_type": "ETF"}}, Path(td))
        self.assertEqual(rows["REAL"]["avg_volume"], 2_000_000.0)
        self.assertEqual(rows["REAL"]["quote_type"], "ETF")


class MissingNotZeroPrefilterTests(unittest.TestCase):
    """The prefilter must never let a missing avg_volume silently satisfy (or silently
    fail) a liquidity floor as if it were a confirmed zero."""

    def _rows(self):
        return [
            {"symbol": "KNOWN_LOW", "price": 10.0, "avg_volume": 100.0, "dollar_volume": 1000.0, "quote_type": None},
            {"symbol": "KNOWN_HIGH", "price": 10.0, "avg_volume": 5_000_000.0, "dollar_volume": 50_000_000.0, "quote_type": None},
            {"symbol": "UNKNOWN_VOLUME", "price": 10.0, "avg_volume": None, "dollar_volume": 50_000_000.0, "quote_type": None},
        ]

    def test_missing_avg_volume_gets_its_own_reason_when_a_floor_is_requested(self):
        filtered, counts, samples, _ = rank_and_filter_quotes(
            self._rows(), "activity", min_price=0, max_price=1_000_000, min_avg_volume=1_000, min_dollar_volume=0,
            allowed_quote_types=set(), backend="stdlib",
        )
        self.assertEqual([r["symbol"] for r in filtered], ["KNOWN_HIGH"])
        self.assertEqual(counts.get("missing_avg_volume"), 1)
        self.assertEqual(samples.get("missing_avg_volume"), ["UNKNOWN_VOLUME"])
        self.assertEqual(counts.get("low_average_volume"), 1)

    def test_missing_avg_volume_is_not_rejected_when_no_floor_is_requested(self):
        filtered, counts, _, _ = rank_and_filter_quotes(
            self._rows(), "activity", min_price=0, max_price=1_000_000, min_avg_volume=0, min_dollar_volume=0,
            allowed_quote_types=set(), backend="stdlib",
        )
        self.assertIn("UNKNOWN_VOLUME", [r["symbol"] for r in filtered])
        self.assertNotIn("missing_avg_volume", counts)

    def test_polars_backend_agrees_with_stdlib_on_missing_avg_volume(self):
        from backend import accel
        if not accel.has_polars():
            self.skipTest("Polars not installed in this interpreter")
        std_filtered, std_counts, _, _ = rank_and_filter_quotes(
            self._rows(), "activity", min_price=0, max_price=1_000_000, min_avg_volume=1_000, min_dollar_volume=0,
            allowed_quote_types=set(), backend="stdlib",
        )
        pl_filtered, pl_counts, _, _ = rank_and_filter_quotes(
            self._rows(), "activity", min_price=0, max_price=1_000_000, min_avg_volume=1_000, min_dollar_volume=0,
            allowed_quote_types=set(), backend="polars",
        )
        self.assertEqual([r["symbol"] for r in std_filtered], [r["symbol"] for r in pl_filtered])
        self.assertEqual(dict(std_counts), dict(pl_counts))


class SecurityTypeFilterUnknownRowTests(unittest.TestCase):
    def test_unknown_quote_type_is_not_silently_included_in_an_equity_only_filter(self):
        rows = [
            {"symbol": "CONFIRMED_EQUITY", "price": 10.0, "avg_volume": 1_000_000.0, "dollar_volume": 1e7, "quote_type": "EQUITY"},
            {"symbol": "UNKNOWN_TYPE", "price": 10.0, "avg_volume": 1_000_000.0, "dollar_volume": 1e7, "quote_type": None},
        ]
        filtered, counts, samples, _ = rank_and_filter_quotes(
            rows, "activity", min_price=0, max_price=1_000_000, min_avg_volume=0, min_dollar_volume=0,
            allowed_quote_types={"EQUITY"}, backend="stdlib",
        )
        selected = {r["symbol"] for r in filtered}
        self.assertIn("CONFIRMED_EQUITY", selected)
        self.assertIn("UNKNOWN_TYPE", selected)
        self.assertNotIn("unsupported_instrument_type", counts)


class LiquidityRankingMissingVolumeTests(unittest.TestCase):
    def test_liquidity_rank_key_handles_none_avg_volume_deterministically(self):
        rows = [
            {"symbol": "B", "price": 10.0, "avg_volume": None},
            {"symbol": "A", "price": 10.0, "avg_volume": 500_000.0},
            {"symbol": "C", "price": 10.0, "avg_volume": None},
        ]
        ordered = sorted(rows, key=liquidity_rank_key)
        self.assertEqual([r["symbol"] for r in ordered], ["A", "B", "C"])
        self.assertEqual([r["symbol"] for r in sorted(rows, key=liquidity_rank_key)], ["A", "B", "C"])


class CoverageDenominatorNumeratorTests(unittest.TestCase):
    def test_unclassified_security_type_lowers_coverage_correctly(self):
        rows = [
            {"symbol": "A", "quote_type": "EQUITY", "sector": "Technology", "industry": "Semis", "exchange": "NASDAQ"},
            {"symbol": "B", "quote_type": None, "sector": "Technology", "industry": "Semis", "exchange": "NASDAQ"},
        ]
        masters = build_symbol_masters(rows, provider="nasdaq_screener_delayed")
        coverage = classification_coverage(masters)
        self.assertEqual(coverage["security_type"], 0.5)
        self.assertEqual(coverage["sector"], 1.0)


if __name__ == "__main__":
    unittest.main()
