from __future__ import annotations

import gzip
import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import Request, urlopen

from backend.intraday import time_of_day_rvol
from backend.schemas import Bar, ScanRequest, iso_utc
from backend.server import AppContext, Handler, Server
from backend.watch import WatchStore, condition_met

ROOT = Path(__file__).resolve().parents[1]
UTC = timezone.utc


class WatchStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = WatchStore(Path(self.tmp.name) / "w.sqlite3")

    def tearDown(self):
        self.tmp.cleanup()

    def test_watchlist_crud_and_validation(self):
        self.assertEqual([w["name"] for w in self.store.watchlists()], ["Default"])
        self.store.create_watchlist("Swing ideas")
        self.store.add_symbols("Swing ideas", ["aapl", "MSFT", "AAPL"])
        self.assertEqual(self.store.symbols("Swing ideas"), ["AAPL", "MSFT"])
        self.store.remove_symbol("Swing ideas", "aapl")
        self.assertEqual(self.store.symbols("Swing ideas"), ["MSFT"])
        for bad in (lambda: self.store.add_symbols("Default", ["../x"]), lambda: self.store.create_watchlist("x" * 41), lambda: self.store.symbols("missing")):
            with self.assertRaises(ValueError):
                bad()
        self.store.delete_watchlist("Swing ideas")
        self.assertEqual([w["name"] for w in self.store.watchlists()], ["Default"])

    def test_alert_fires_once_per_transition_with_cooldown(self):
        rule = self.store.add_rule("AAPL", "price_above", 100, cooldown_minutes=10)
        quote = lambda p: {"AAPL": {"symbol": "AAPL", "price": p, "change_percent": 0.01}}
        self.assertEqual(self.store.evaluate(quote(105), now_epoch=0), [])  # already above when first seen: no alert
        self.assertEqual(self.store.evaluate(quote(95), now_epoch=10), [])
        fired = self.store.evaluate(quote(101), now_epoch=20)
        self.assertEqual(len(fired), 1)
        self.assertIn("AAPL", fired[0]["message"])
        self.assertEqual(self.store.evaluate(quote(102), now_epoch=30), [])  # still above: no repeat
        self.store.evaluate(quote(99), now_epoch=40)
        self.assertEqual(self.store.evaluate(quote(101), now_epoch=50), [], "cooldown suppresses a quick re-cross")
        self.store.set_enabled(rule["id"], False)
        self.assertEqual(self.store.rules(enabled_only=True), [])
        self.assertEqual(len(self.store.events()), 1)

    def test_rule_validation_and_change_alerts(self):
        with self.assertRaises(ValueError):
            self.store.add_rule("AAPL", "order_buy", 1)
        self.assertTrue(condition_met("change_below", -3, {"change_percent": -0.05}))
        self.assertIsNone(condition_met("price_above", 1, {}))


class TimeOfDayRvolTests(unittest.TestCase):
    def bars(self, today_volume):
        out = []
        for day in range(5):
            open_ = datetime(2026, 9, 14 + day, 13, 30, tzinfo=UTC)
            count = 6 if day == 4 else 78
            for i in range(count):
                volume = today_volume if day == 4 else 1000.0
                out.append(Bar(iso_utc(open_ + timedelta(minutes=5 * i)), 1, 1, 1, 1, volume, False))
        return out

    def test_compares_same_time_of_day(self):
        self.assertEqual(time_of_day_rvol(self.bars(1000.0))["tod_rvol"], 1.0)
        result = time_of_day_rvol(self.bars(3000.0))
        self.assertEqual((result["tod_rvol"], result["tod_sessions"], result["tod_cutoff"]), (3.0, 4, "09:55"))
        self.assertIsNone(time_of_day_rvol(self.bars(1000.0)[:200]))


class WatchApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = AppContext(ROOT, Path(self.tmp.name), "test", True)
        self.server = Server(("127.0.0.1", 0), Handler, self.app)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def post(self, path, payload):
        request = Request(self.base + path, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"}, method="POST")
        with urlopen(request) as response:
            return json.load(response)

    def test_watchlist_universe_scan_and_alert_api(self):
        self.post("/api/watchlists", {"action": "add", "name": "Default", "symbols": ["AAPL", "NVDA", "MSFT"]})
        with urlopen(self.base + "/api/universes") as response:
            self.assertIn("watchlist:Default", [u["universe_id"] for u in json.load(response)])
        result, _ = self.app.engine.run(ScanRequest("nr4", "1d", "watchlist:Default", "demo", 50, 0, "setup_quality", "2026-07-30T14:00:00Z", scan_mode="direct"), threading.Event())
        self.assertEqual(result["catalog_count"], 3)
        created = self.post("/api/alerts", {"action": "create", "symbol": "AAPL", "kind": "price_below", "level": 10})
        with urlopen(self.base + "/api/alerts") as response:
            alerts = json.load(response)
        self.assertEqual(alerts["rules"][0]["id"], created["id"])
        self.assertIn("price_above", alerts["kinds"])

    def test_large_json_is_gzipped_when_accepted(self):
        request = Request(self.base + "/api/config", headers={"Accept-Encoding": "gzip"})
        with urlopen(request) as response:
            self.assertEqual(response.headers["Content-Encoding"], "gzip")
            raw = response.read()
        self.assertIn("setups", json.loads(gzip.decompress(raw)))
        with urlopen(self.base + "/api/config") as response:
            self.assertIsNone(response.headers["Content-Encoding"])


if __name__ == "__main__":
    unittest.main()
