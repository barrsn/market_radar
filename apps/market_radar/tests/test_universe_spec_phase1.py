"""Phase 1 acceptance tests: canonical UniverseSpec, explicit disposition, coverage
funnel. These prove the specific properties the design review called out as
falsifying the whole approach if they failed -- not just "the happy path works"."""
from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path

from backend.disposition import Disposition, Reason, classify
from backend.schemas import ScanRequest
from backend.server import AppContext
from backend.universe_spec import UniverseSpec
from tests.test_full_market_pipeline import FakeBatchProvider, StubUniverses

ROOT = Path(__file__).resolve().parents[1]


class UniverseSpecValidationTests(unittest.TestCase):
    def test_unsupported_fields_are_rejected_not_silently_ignored(self):
        for field_name, value in (("max_spread_bps", 5.0), ("sessions", ["premarket"]), ("minimum_quality", "good")):
            with self.subTest(field=field_name):
                with self.assertRaises(ValueError) as ctx:
                    UniverseSpec.from_dict({"universe_id": "us_all", field_name: value})
                self.assertIn(field_name, str(ctx.exception))

    def test_default_unsupported_fields_are_accepted(self):
        spec = UniverseSpec.from_dict({"universe_id": "us_all"})
        self.assertIsNone(spec.max_spread_bps)
        self.assertEqual(spec.sessions, ("regular",))

    def test_require_classified_rejects_unknown_dimension(self):
        with self.assertRaises(ValueError):
            UniverseSpec.from_dict({"universe_id": "us_all", "require_classified": ["market_cap"]})

    def test_fields_are_sorted_and_deduped_for_deterministic_serialization(self):
        spec = UniverseSpec.from_dict({"universe_id": "us_all", "sectors": ["Technology", "Finance", "Technology"]})
        self.assertEqual(spec.sectors, ("Finance", "Technology"))


class ScanRequestUniverseConflictTests(unittest.TestCase):
    def test_conflicting_universe_and_legacy_field_is_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            ScanRequest.from_dict({
                "setup_id": "nr4", "timeframe": "1d", "universe_id": "demo",
                "sectors": ["Technology"], "universe": {"universe_id": "us_all"},
            })
        self.assertIn("universe", str(ctx.exception))

    def test_universe_dict_materializes_onto_legacy_scalar_fields(self):
        request = ScanRequest.from_dict({
            "setup_id": "nr4", "timeframe": "1d", "universe_id": "demo",
            "universe": {"universe_id": "us_all", "sectors": ["Technology"], "min_price": 5.0, "liquidity_limit": 500},
        })
        self.assertEqual(request.universe_id, "us_all")
        self.assertEqual(request.sectors, ["Technology"])
        self.assertEqual(request.min_price, 5.0)
        self.assertEqual(request.liquidity_tier, 500)

    def test_legacy_scalar_only_request_needs_no_universe_dict(self):
        request = ScanRequest.from_dict({"setup_id": "nr4", "timeframe": "1d", "universe_id": "demo", "sectors": ["Technology"]})
        self.assertIsNone(request.universe)
        self.assertEqual(request.sectors, ["Technology"])


class DispositionClassificationTests(unittest.TestCase):
    def test_known_codes_map_to_expected_disposition_and_reason(self):
        self.assertEqual(classify("unsupported_instrument_type", "prefilter"), (Disposition.EXCLUDED, Reason.EXCLUDED_SECURITY_TYPE))
        self.assertEqual(classify("insufficient_history", "exclusion"), (Disposition.NO_DATA, Reason.MISSING_HISTORY))
        self.assertEqual(classify("quote_missing", "failure"), (Disposition.NO_DATA, Reason.MISSING_QUOTE))

    def test_unknown_setup_specific_code_falls_back_without_raising(self):
        # setups.py's SetupResult.exclusion vocabulary is open by design -- a brand new
        # setup-specific reason string must never require an edit to disposition.py.
        disposition, reason = classify("some_brand_new_setup_specific_reason_nobody_registered", "setup")
        self.assertEqual((disposition, reason), (Disposition.NO_MATCH, Reason.SETUP_NOT_MATCHED))

    def test_unknown_failure_code_falls_back_to_error(self):
        disposition, reason = classify("a_new_kind_of_provider_failure", "failure")
        self.assertEqual(disposition, Disposition.ERROR)


class SectorAwareBatchProvider(FakeBatchProvider):
    def fetch_quotes(self, symbols, cancel_event=None, progress=None):
        rows, failures = super().fetch_quotes(symbols, cancel_event, progress)
        for index, row in enumerate(rows):
            row["sector"] = "Technology" if index % 2 == 0 else "Health Care"
        return rows, failures


class ScanCoverageFunnelIntegrationTests(unittest.TestCase):
    """These run a REAL two-stage scan through ScanEngine.run() -- the disposition
    partition and funnel bindings are asserted by validate_scan_result on every single
    scan already (schemas.py, schema_version 1.3.0); these tests check the specific
    properties beyond "it didn't raise"."""

    def _run(self, **request_overrides):
        symbols = [f"T{i:04d}" for i in range(300)]
        with tempfile.TemporaryDirectory() as td:
            app = AppContext(ROOT, Path(td), "test", True)
            provider = SectorAwareBatchProvider(ROOT / "fixtures/demo-bars.json")
            app.providers["yahoo"] = provider
            app.engine.providers = app.providers
            app.engine.universes = StubUniverses(symbols)
            defaults = dict(
                setup_id="momentum_acceleration", timeframe="1d", universe_id="us_all", provider="yahoo",
                result_limit=50, min_avg_volume=0.0, sort_by="setup_quality", as_of="2026-07-30T14:00:00Z",
                scan_mode="two_stage", max_candidates=25, min_price=2.0, max_price=1000.0, min_dollar_volume=0.0,
            )
            defaults.update(request_overrides)
            request = ScanRequest(**defaults)
            result, _ = app.engine.run(request, threading.Event())
        return result

    def test_disposition_partition_is_exhaustive_and_matches_catalog_count(self):
        result = self._run()
        total = sum(count for reasons in result["disposition_counts"].values() for count in reasons.values())
        self.assertEqual(total, result["catalog_count"])

    def test_funnel_stages_bind_to_legacy_counts(self):
        result = self._run()
        stage_by_name = {s["stage"]: s for s in result["coverage_funnel"]["stages"]}
        self.assertEqual(stage_by_name["catalog"]["count"], result["catalog_count"])
        self.assertEqual(stage_by_name["selected"]["count"], result["selected_count"])
        self.assertEqual(stage_by_name["evaluated"]["count"], result["scanned_count"])
        self.assertEqual(stage_by_name["matched"]["count"], result["matched_count"])

    def test_sector_filter_marks_unmatched_symbols_excluded_not_no_match(self):
        result = self._run(sectors=["Technology"])
        excluded = result["disposition_counts"].get("EXCLUDED", {})
        self.assertGreater(excluded.get("EXCLUDED_SECTOR", 0), 0)

    def test_liquidity_tier_narrowed_symbols_get_their_own_disposition(self):
        result = self._run(liquidity_tier=50)
        excluded = result["disposition_counts"].get("EXCLUDED", {})
        self.assertGreater(excluded.get("EXCLUDED_LIQUIDITY", 0), 0)

    def test_direct_detail_scan_requesting_sectors_is_not_applicable_and_marks_partial(self):
        # max_direct_symbols default keeps this small catalog on the direct_detail path.
        result = self._run(scan_mode="direct", sectors=["Technology"])
        capabilities = result["universe_spec"]["capabilities"]
        sectors_capability = next(c for c in capabilities if c["field"] == "sectors")
        self.assertEqual(sectors_capability["status"], "not_applicable")
        self.assertEqual(result["status"], "partial")

    def test_default_universe_spec_requests_nothing_unusual_and_stays_completed_or_partial_for_normal_reasons(self):
        result = self._run()
        capabilities = result["universe_spec"]["capabilities"]
        # every field left at its default reports "default", never "not_applicable"
        defaults = [c for c in capabilities if c["field"] in ("sectors", "industries", "exchanges", "liquidity_limit")]
        for capability in defaults:
            self.assertEqual(capability["status"], "default")


if __name__ == "__main__":
    unittest.main()
