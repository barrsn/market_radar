import json
import tempfile
import threading
import unittest
from pathlib import Path

from backend.market_data import LocalBarsProvider
from backend.schemas import ScanRequest
from backend.server import AppContext

ROOT = Path(__file__).resolve().parents[1]


class SingleUniverse:
    def get(self, universe_id, refresh=False):
        return {
            "universe_id": universe_id,
            "point_in_time": False,
            "source_status": "local_test",
            "catalog_quality": "local_test",
            "symbols": ["AAPL"],
            "catalog_count": 1,
        }


class LocalProviderTests(unittest.TestCase):
    def test_local_json_provider_supports_true_direct_detail_scan(self):
        fixture = json.loads((ROOT / "fixtures/demo-bars.json").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as td:
            data_root = Path(td) / "bars"
            symbol_root = data_root / "AAPL"
            symbol_root.mkdir(parents=True)
            (symbol_root / "1d.json").write_text(json.dumps({"bars": fixture["bars"]["AAPL:1d"]}), encoding="utf-8")
            app = AppContext(ROOT, Path(td) / "runtime", "test", True)
            app.providers["local"] = LocalBarsProvider(data_root)
            app.engine.providers = app.providers
            app.engine.universes = SingleUniverse()
            request = ScanRequest("opportunity_radar", "1d", "local_all", "local", 100, 0, "setup_quality", "2026-07-30T14:00:00Z", "direct", 100)
            result, bars = app.engine.run(request, threading.Event())
        self.assertEqual(result["scan_scope"], "direct_detail")
        self.assertEqual(result["catalog_count"], 1)
        self.assertEqual(result["selected_count"], 1)
        self.assertEqual(result["scanned_count"], 1)
        self.assertEqual(result["provider"], "local")
        self.assertIn("AAPL", bars)
        self.assertEqual(result["market_coverage_ratio"], 1.0)

class LocalTwoStageTests(unittest.TestCase):
    def test_local_two_stage_uses_local_snapshot_without_network(self):
        fixture = json.loads((ROOT / "fixtures/demo-bars.json").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as td:
            data_root = Path(td) / "bars"
            symbol_root = data_root / "AAPL"
            symbol_root.mkdir(parents=True)
            (symbol_root / "1d.json").write_text(json.dumps({"bars": fixture["bars"]["AAPL:1d"]}), encoding="utf-8")
            quote = dict(fixture["quotes"]["AAPL"])
            quote["quote_type"] = "EQUITY"
            (data_root / "quotes.json").write_text(json.dumps({"quotes": {"AAPL": quote}}), encoding="utf-8")
            app = AppContext(ROOT, Path(td) / "runtime", "test", True)
            app.providers["local"] = LocalBarsProvider(data_root)

            class NetworkForbidden:
                def fetch_quotes(self, *args, **kwargs):
                    raise AssertionError("network quote sweep must not be called")
                def fetch_bars(self, *args, **kwargs):
                    raise AssertionError("network bars must not be called")

            app.providers["yahoo"] = NetworkForbidden()
            app.engine.providers = app.providers
            app.engine.universes = SingleUniverse()
            request = ScanRequest("opportunity_radar", "1d", "local_all", "local", 100, 0, "setup_quality", "2026-07-30T14:00:00Z", "two_stage", 1)
            result, _ = app.engine.run(request, threading.Event())
        self.assertEqual(result["scan_scope"], "full_market_two_stage")
        self.assertEqual(result["market_coverage_ratio"], 1.0)
        self.assertEqual(result["provider"], "local")
        self.assertFalse(any(item["code"] == "local_quote_snapshot_missing" for item in result["failures"]))

    def test_local_two_stage_without_snapshot_falls_back_explicitly(self):
        fixture = json.loads((ROOT / "fixtures/demo-bars.json").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as td:
            data_root = Path(td) / "bars"
            symbol_root = data_root / "AAPL"
            symbol_root.mkdir(parents=True)
            (symbol_root / "1d.json").write_text(json.dumps({"bars": fixture["bars"]["AAPL:1d"]}), encoding="utf-8")
            app = AppContext(ROOT, Path(td) / "runtime", "test", True)
            app.providers["local"] = LocalBarsProvider(data_root)
            app.engine.providers = app.providers
            app.engine.universes = SingleUniverse()
            request = ScanRequest("nr4", "1d", "local_all", "local", 10, 0, "setup_quality", "2026-07-30T14:00:00Z", "two_stage", 1)
            result, _ = app.engine.run(request, threading.Event())
        self.assertEqual(result["scan_scope"], "direct_detail")
        self.assertTrue(any(item["code"] == "local_quote_snapshot_missing" for item in result["failures"]))
