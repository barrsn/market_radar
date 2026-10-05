"""SymbolMaster is the canonical classification type (Phase 1). These tests prove the
conversion from a raw quote row is honest -- never inferring a sector, industry,
exchange or security type that wasn't actually supplied -- and that coverage ratios
are computed consistently for partial classification coverage."""
from __future__ import annotations

import unittest

from backend.data_contracts import QualityFlag, SymbolMaster, build_symbol_masters, classification_coverage


def row(symbol: str, **overrides) -> dict:
    base = {
        "symbol": symbol, "sector": "Technology", "industry": "Semiconductors",
        "exchange": "NASDAQ", "quote_type": "EQUITY", "quote_source": "yahoo_quote",
    }
    base.update(overrides)
    return base


class SymbolMasterConversionTests(unittest.TestCase):
    def test_fully_classified_row_has_no_quality_flags(self):
        master = SymbolMaster.from_quote_row(row("AAPL"), provider="yahoo")
        self.assertEqual(master.symbol, "AAPL")
        self.assertEqual(master.asset_id, "AAPL")
        self.assertEqual(master.sector_name, "Technology")
        self.assertEqual(master.industry_name, "Semiconductors")
        self.assertEqual(master.exchange, "NASDAQ")
        self.assertEqual(master.security_type, "EQUITY")
        self.assertEqual(master.classification_provider, "yahoo")
        self.assertEqual(master.quality_flags, ())
        self.assertEqual(master.coverage_flags(), {"sector": True, "industry": True, "exchange": True, "security_type": True})

    def test_missing_sector_never_inferred_and_is_flagged(self):
        master = SymbolMaster.from_quote_row(row("XYZ", sector=None, industry=None), provider="yahoo")
        self.assertIsNone(master.sector_name)
        self.assertIsNone(master.industry_name)
        self.assertIsNone(master.classification_provider)  # no provider credit for classifying nothing
        self.assertIn("sector_" + QualityFlag.MISSING, master.quality_flags)
        self.assertIn("industry_" + QualityFlag.MISSING, master.quality_flags)
        self.assertEqual(master.coverage_flags()["sector"], False)
        self.assertEqual(master.coverage_flags()["industry"], False)

    def test_missing_exchange_and_security_type_are_flagged_separately(self):
        master = SymbolMaster.from_quote_row(row("PNK", exchange=None, quote_type=None), provider="nasdaq_screener_delayed")
        self.assertIsNone(master.exchange)
        self.assertEqual(master.security_type, "")
        self.assertIn("exchange_" + QualityFlag.MISSING, master.quality_flags)
        self.assertIn("security_type_" + QualityFlag.MISSING, master.quality_flags)
        # sector/industry were still supplied on this row -- flags are per-dimension, not all-or-nothing
        self.assertNotIn("sector_" + QualityFlag.MISSING, master.quality_flags)

    def test_partial_classification_gets_provider_credit(self):
        # sector known, industry not -- still attributable to a real classification provider
        master = SymbolMaster.from_quote_row(row("PART", industry=None), provider="yahoo")
        self.assertEqual(master.classification_provider, "yahoo")
        self.assertTrue(master.coverage_flags()["sector"])
        self.assertFalse(master.coverage_flags()["industry"])


class ClassificationCoverageTests(unittest.TestCase):
    def test_full_coverage_is_one(self):
        masters = build_symbol_masters([row("A"), row("B"), row("C")], provider="yahoo")
        self.assertEqual(classification_coverage(masters), {"sector": 1.0, "industry": 1.0, "exchange": 1.0, "security_type": 1.0})

    def test_partial_coverage_is_the_exact_fraction(self):
        rows = [row("A"), row("B", sector=None, industry=None), row("C", sector=None, industry=None), row("D")]
        masters = build_symbol_masters(rows, provider="yahoo")
        coverage = classification_coverage(masters)
        self.assertEqual(coverage["sector"], 0.5)
        self.assertEqual(coverage["industry"], 0.5)
        self.assertEqual(coverage["exchange"], 1.0)  # exchange was untouched by these overrides

    def test_empty_snapshot_reports_none_not_zero(self):
        # An empty scan must not render as "0% classified" -- there is nothing to report.
        self.assertEqual(classification_coverage([]), {"sector": None, "industry": None, "exchange": None, "security_type": None})

    def test_mixed_dimensions_are_independent(self):
        rows = [row("A", exchange=None), row("B", quote_type=None), row("C")]
        coverage = classification_coverage(build_symbol_masters(rows, provider="yahoo"))
        self.assertAlmostEqual(coverage["exchange"], 2 / 3, places=4)
        self.assertAlmostEqual(coverage["security_type"], 2 / 3, places=4)
        self.assertEqual(coverage["sector"], 1.0)


if __name__ == "__main__":
    unittest.main()
