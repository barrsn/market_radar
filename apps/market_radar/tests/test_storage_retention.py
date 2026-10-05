import tempfile
import unittest
from pathlib import Path

from backend.storage import Storage


def result(scan_id: str, created_at: str) -> dict:
    return {"scan_id": scan_id, "created_at": created_at, "status": "completed", "setup_id": "nr4",
            "timeframe": "1d", "provider": "demo", "matched_count": 0, "rows": []}


class ScanHistoryRetentionTests(unittest.TestCase):
    """scan_runs had no retention: every scan, every auto-rescan (up to ~288 a trading
    day) and every multi-timeframe leg stored its full result (~85 KB measured) forever."""

    def test_history_is_capped_to_the_newest_runs(self):
        with tempfile.TemporaryDirectory() as td:
            storage = Storage(Path(td) / "db.sqlite3", max_stored_scans=3)
            for index in range(6):
                storage.save_result(result(f"scan_{index}", f"2026-09-2{index}T10:00:00Z"))
            kept = [row["scan_id"] for row in storage.list_snapshots()]
        self.assertEqual(kept, ["scan_5", "scan_4", "scan_3"])

    def test_saved_scans_are_never_pruned_with_history(self):
        with tempfile.TemporaryDirectory() as td:
            storage = Storage(Path(td) / "db.sqlite3", max_stored_scans=1)
            storage.save_scan_preset("My preset", {"setup_id": "nr4"}, "2026-09-01T00:00:00Z")
            for index in range(4):
                storage.save_result(result(f"scan_{index}", f"2026-09-2{index}T10:00:00Z"))
            self.assertEqual([item["name"] for item in storage.list_saved_scans()], ["My preset"])
            self.assertEqual(len(storage.list_snapshots()), 1)

    def test_equal_timestamps_prune_deterministically(self):
        with tempfile.TemporaryDirectory() as td:
            storage = Storage(Path(td) / "db.sqlite3", max_stored_scans=2)
            for scan_id in ("scan_b", "scan_a", "scan_c"):
                storage.save_result(result(scan_id, "2026-09-22T10:00:00Z"))
            kept = sorted(row["scan_id"] for row in storage.list_snapshots())
        self.assertEqual(kept, ["scan_b", "scan_c"])


if __name__ == "__main__":
    unittest.main()
