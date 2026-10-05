import tempfile
import threading
import unittest
from pathlib import Path

from backend.schemas import ScanRequest, validate_scan_result
from backend.server import AppContext
from backend.setups import CUSTOM_PACK_ID, SETUPS, build_custom_pack

ROOT = Path(__file__).resolve().parents[1]
BASE = {"universe_id": "demo", "provider": "demo", "as_of": "2026-07-30T14:00:00Z"}


class CustomPackTests(unittest.TestCase):
    def test_a_pack_is_built_from_any_subset_of_the_catalog(self):
        pack = build_custom_pack(["nr4", "vcp", "inside_bar"])
        self.assertEqual(pack.setup_id, CUSTOM_PACK_ID)
        self.assertEqual(pack.pack_members, ("nr4", "vcp", "inside_bar"))
        self.assertEqual(pack.required_history_bars, max(SETUPS[s].required_history_bars for s in pack.pack_members))
        self.assertEqual(pack.decision_window_bars, max(SETUPS[s].decision_window_bars for s in pack.pack_members))

    def test_supported_timeframes_are_the_union_of_the_members(self):
        members = ["nr4", "inside_bar"]
        expected = {tf for member in members for tf in SETUPS[member].supported_timeframes}
        self.assertEqual(set(build_custom_pack(members).supported_timeframes), expected)

    def test_membership_is_deduplicated_but_order_is_kept(self):
        self.assertEqual(build_custom_pack(["vcp", "nr4", "vcp"]).pack_members, ("vcp", "nr4"))

    def test_the_version_fingerprints_membership_and_ignores_order(self):
        a = build_custom_pack(["nr4", "vcp"]).setup_version
        b = build_custom_pack(["vcp", "nr4"]).setup_version
        c = build_custom_pack(["nr4", "inside_bar"]).setup_version
        self.assertEqual(a, b, "same members in a different order must fingerprint the same")
        self.assertNotEqual(a, c, "different members must be distinguishable in provenance")

    def test_invalid_selections_are_rejected(self):
        for bad, needle in (
            ([], "at least one"),
            (["not_a_setup"], "unknown setup_id"),
            (["opportunity_radar"], "itself a pack"),
            ("nr4", "must be a list"),
            (["nr4", ""], "non-empty string"),
        ):
            with self.subTest(selection=bad):
                with self.assertRaises(ValueError) as caught:
                    build_custom_pack(bad)
                self.assertIn(needle, str(caught.exception))


class ScanRequestMultiSelectionTests(unittest.TestCase):
    def test_setup_ids_resolve_to_the_custom_pack_without_a_setup_id(self):
        request = ScanRequest.from_dict({**BASE, "setup_ids": ["nr4", "vcp"], "timeframe": "1d"})
        self.assertEqual(request.setup_id, CUSTOM_PACK_ID)
        self.assertEqual(request.setup_ids, ["nr4", "vcp"])

    def test_a_conflicting_setup_id_is_a_hard_error_not_a_silent_precedence(self):
        with self.assertRaises(ValueError) as caught:
            ScanRequest.from_dict({**BASE, "setup_ids": ["nr4"], "setup_id": "vcp", "timeframe": "1d"})
        self.assertIn("conflicting setup selection", str(caught.exception))

    def test_a_bad_setup_selection_fails_at_request_time(self):
        with self.assertRaises(ValueError):
            ScanRequest.from_dict({**BASE, "setup_ids": ["not_a_setup"], "timeframe": "1d"})

    def test_timeframes_default_the_single_timeframe_to_the_first_leg(self):
        request = ScanRequest.from_dict({**BASE, "setup_id": "nr4", "timeframes": ["1h", "1d"]})
        self.assertEqual(request.timeframe, "1h")
        self.assertEqual(request.timeframes, ["1h", "1d"])

    def test_timeframes_are_deduplicated_and_validated(self):
        request = ScanRequest.from_dict({**BASE, "setup_id": "nr4", "timeframes": ["1d", "1d", "1h"]})
        self.assertEqual(request.timeframes, ["1d", "1h"])
        with self.assertRaises(ValueError):
            ScanRequest.from_dict({**BASE, "setup_id": "nr4", "timeframes": ["1d", "7m"]})
        with self.assertRaises(ValueError):
            ScanRequest.from_dict({**BASE, "setup_id": "nr4", "timeframes": []})

    def test_an_explicit_timeframe_must_be_one_of_the_legs(self):
        with self.assertRaises(ValueError) as caught:
            ScanRequest.from_dict({**BASE, "setup_id": "nr4", "timeframe": "5m", "timeframes": ["1d", "1h"]})
        self.assertIn("must be one of timeframes", str(caught.exception))


class MultiSetupScanTests(unittest.TestCase):
    def test_a_scan_over_several_setups_reports_which_one_matched_each_symbol(self):
        with tempfile.TemporaryDirectory() as td:
            app = AppContext(ROOT, Path(td), "test", True)
            request = ScanRequest.from_dict({**BASE, "setup_ids": ["nr4", "inside_bar", "volume_spike"],
                                             "timeframe": "1d", "result_limit": 50})
            result, _ = app.engine.run(request, threading.Event())
        validate_scan_result(result)
        self.assertEqual(result["setup_id"], CUSTOM_PACK_ID)
        self.assertEqual([m["setup_id"] for m in result["provenance"]["eligible_pack_members"]],
                         ["nr4", "inside_bar", "volume_spike"])
        matched = {row["matched_setup_id"] for row in result["rows"]}
        self.assertTrue(matched, "the pack should match at least one symbol on demo data")
        self.assertTrue(matched <= {"nr4", "inside_bar", "volume_spike"},
                        f"a setup outside the selection matched: {matched}")


class MultiTimeframeScanTests(unittest.TestCase):
    def run_multi(self, **overrides):
        with tempfile.TemporaryDirectory() as td:
            app = AppContext(ROOT, Path(td), "test", True)
            payload = {**BASE, "setup_ids": ["nr4", "inside_bar"], "timeframes": ["1d", "1h"],
                       "result_limit": 40, **overrides}
            request = ScanRequest.from_dict(payload)
            return app.engine.run_timeframes(request, threading.Event())

    def test_each_timeframe_leg_is_a_complete_valid_scan_result(self):
        merged, _ = self.run_multi()
        self.assertEqual(sorted(merged["timeframe_results"]), ["1d", "1h"])
        for timeframe, leg in merged["timeframe_results"].items():
            with self.subTest(timeframe=timeframe):
                validate_scan_result(leg)  # the real invariants live per leg, never faked in the merge
                self.assertEqual(leg["timeframe"], timeframe)

    def test_merged_rows_say_which_timeframe_they_came_from(self):
        merged, _ = self.run_multi()
        self.assertTrue(merged["rows"])
        self.assertTrue(all(row["timeframe"] in ("1d", "1h") for row in merged["rows"]))
        self.assertEqual(merged["matched_count"], len(merged["rows"]))

    def test_merged_rows_are_ranked_by_quality_across_timeframes(self):
        merged, _ = self.run_multi()
        qualities = [float(row["setup_quality"]) for row in merged["rows"]]
        self.assertEqual(qualities, sorted(qualities, reverse=True))

    def test_counts_are_summed_over_the_legs_that_actually_ran(self):
        merged, _ = self.run_multi()
        legs = merged["timeframe_results"].values()
        self.assertEqual(merged["catalog_count"], sum(leg["catalog_count"] for leg in legs))
        self.assertEqual(merged["scanned_count"], sum(leg["scanned_count"] for leg in legs))

    def test_the_result_limit_applies_to_the_merged_ranking(self):
        merged, _ = self.run_multi(result_limit=5)
        self.assertLessEqual(len(merged["rows"]), 5)

    def test_a_leg_whose_setup_cannot_run_is_reported_without_losing_the_others(self):
        # `three_weeks_tight` is daily-only, so the 5m leg cannot run at all.
        daily_only = next(s for s in SETUPS.values() if not s.pack_members and s.supported_timeframes == ("1d",))
        merged, _ = self.run_multi(setup_ids=[daily_only.setup_id], timeframes=["1d", "5m"])
        self.assertEqual(merged["timeframes_completed"], ["1d"])
        self.assertEqual(merged["status"], "partial")
        self.assertTrue(any(f["code"] == "timeframe_not_supported" for f in merged["failures"]),
                        merged["failures"])

    def test_a_single_timeframe_list_still_produces_a_normal_single_scan_result(self):
        # Deliberately synchronous: `manager.start()` would leave a scan thread writing to
        # the SQLite file while the temp directory is being removed.
        with tempfile.TemporaryDirectory() as td:
            app = AppContext(ROOT, Path(td), "test", True)
            request = ScanRequest.from_dict({**BASE, "setup_id": "nr4", "timeframes": ["1d"]})
            result, _ = app.engine.run(request, threading.Event())
        validate_scan_result(result)
        self.assertNotIn("multi_timeframe", result)
        self.assertEqual(result["timeframe"], "1d")


if __name__ == "__main__":
    unittest.main()
