"""Deterministic liquidity-tier universe presets (Top 500/1,000/3,000/5,000/Custom N).

Ranking formula (documented in backend/feature_store.py::liquidity_rank_key): average
dollar volume (price x avg_volume) descending, average share volume descending as a
tie-break, symbol ascending as the final deterministic tie-break. Never a provider- or
catalog-order truncation.
"""
from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path

from backend.feature_store import apply_liquidity_tier, liquidity_rank_key
from backend.schemas import ScanRequest
from backend.server import AppContext
from tests.test_full_market_pipeline import FakeBatchProvider, StubUniverses

ROOT = Path(__file__).resolve().parents[1]


def quote(symbol, price, avg_volume):
    return {"symbol": symbol, "price": price, "avg_volume": avg_volume, "quote_type": "EQUITY"}


class LiquidityRankKeyTests(unittest.TestCase):
    def test_ranks_by_average_dollar_volume_descending(self):
        rows = [quote("LOW", 10.0, 1_000), quote("HIGH", 10.0, 1_000_000), quote("MID", 10.0, 100_000)]
        ordered = sorted(rows, key=liquidity_rank_key)
        self.assertEqual([r["symbol"] for r in ordered], ["HIGH", "MID", "LOW"])

    def test_ties_broken_by_average_share_volume_then_symbol(self):
        # Same average dollar volume (price * avg_volume identical) via different price/volume pairs.
        rows = [quote("B", 100.0, 100), quote("A", 100.0, 100), quote("C", 50.0, 200)]
        ordered = sorted(rows, key=liquidity_rank_key)
        # C has higher avg_volume (200) despite identical $-volume to A/B (10,000) -> tie-break wins
        self.assertEqual(ordered[0]["symbol"], "C")
        # A and B are fully tied on both dollar volume and avg_volume -> symbol breaks the tie
        self.assertEqual([r["symbol"] for r in ordered[1:]], ["A", "B"])

    def test_missing_price_or_volume_ranks_last_not_erroring(self):
        rows = [quote("REAL", 10.0, 1000), {"symbol": "GHOST"}]
        ordered = sorted(rows, key=liquidity_rank_key)
        self.assertEqual([r["symbol"] for r in ordered], ["REAL", "GHOST"])


class ApplyLiquidityTierTests(unittest.TestCase):
    def test_keeps_only_the_top_n_by_liquidity(self):
        rows = [quote(f"S{i}", 10.0, (100 - i) * 1000) for i in range(50)]
        top5 = apply_liquidity_tier(rows, 5)
        self.assertEqual(len(top5), 5)
        self.assertEqual([r["symbol"] for r in top5], ["S0", "S1", "S2", "S3", "S4"])

    def test_limit_larger_than_universe_returns_everything(self):
        rows = [quote("A", 1.0, 1), quote("B", 2.0, 2)]
        self.assertEqual(len(apply_liquidity_tier(rows, 500)), 2)

    def test_zero_or_negative_limit_returns_empty(self):
        rows = [quote("A", 1.0, 1)]
        self.assertEqual(apply_liquidity_tier(rows, 0), [])
        self.assertEqual(apply_liquidity_tier(rows, -5), [])


class LiquidityTierScanIntegrationTests(unittest.TestCase):
    def test_tier_narrows_the_scored_universe_but_not_the_coverage_denominator(self):
        """NO_DATA (a symbol the provider never quoted) and EXCLUDED (a symbol the liquidity
        tier cut) must stay distinguishable: market_coverage/classification_coverage are
        computed over the full sweep, not the tier-narrowed subset."""
        symbols = [f"T{i:04d}" for i in range(300)]
        with tempfile.TemporaryDirectory() as td:
            app = AppContext(ROOT, Path(td), "test", True)
            provider = FakeBatchProvider(ROOT / "fixtures/demo-bars.json")
            app.providers["yahoo"] = provider
            app.engine.providers = app.providers
            app.engine.universes = StubUniverses(symbols)
            request = ScanRequest(
                setup_id="momentum_acceleration", timeframe="1d", universe_id="us_all", provider="yahoo",
                result_limit=50, min_avg_volume=0.0, sort_by="setup_quality", as_of="2026-07-30T14:00:00Z",
                scan_mode="two_stage", max_candidates=25, min_price=2.0, max_price=1000.0, min_dollar_volume=0.0,
                liquidity_tier=50,
            )
            result, _ = app.engine.run(request, threading.Event())
        prefilter = result["prefilter"]
        self.assertEqual(prefilter["liquidity_tier"]["requested"], 50)
        self.assertEqual(prefilter["liquidity_tier"]["universe_before_tier"], 300)
        self.assertEqual(prefilter["liquidity_tier"]["universe_after_tier"], 50)
        # market_coverage reflects that the provider quoted all 300, not just the 50 kept by the tier.
        self.assertEqual(result["market_coverage_ratio"], 1.0)
        self.assertLessEqual(prefilter["eligible_after_liquidity"], 50)

    def test_no_tier_requested_reports_null_and_uses_the_full_sweep(self):
        symbols = [f"T{i:04d}" for i in range(300)]
        with tempfile.TemporaryDirectory() as td:
            app = AppContext(ROOT, Path(td), "test", True)
            provider = FakeBatchProvider(ROOT / "fixtures/demo-bars.json")
            app.providers["yahoo"] = provider
            app.engine.providers = app.providers
            app.engine.universes = StubUniverses(symbols)
            request = ScanRequest(
                setup_id="momentum_acceleration", timeframe="1d", universe_id="us_all", provider="yahoo",
                result_limit=50, min_avg_volume=0.0, sort_by="setup_quality", as_of="2026-07-30T14:00:00Z",
                scan_mode="two_stage", max_candidates=25, min_price=2.0, max_price=1000.0, min_dollar_volume=0.0,
            )
            result, _ = app.engine.run(request, threading.Event())
        self.assertIsNone(result["prefilter"]["liquidity_tier"])


if __name__ == "__main__":
    unittest.main()
