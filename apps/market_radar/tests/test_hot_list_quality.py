"""Hot-list data quality found live on 2026-12-03: warrants/units topped the movers lists,
a zero pre-trade open printed "Gap Down -100%", and rows carried only symbol + one number.
No network."""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.request import urlopen

from backend.feature_snapshot import build_snapshot
from backend.hot_lists import CONTEXT_FIELDS, HOT_LIST_REGISTRY, run_hot_list

ROOT = Path(__file__).resolve().parents[1]
NOW = "2026-12-03T15:00:00Z"


def quote(symbol, **extra):
    row = {"symbol": symbol, "price": 20.0, "quote_type": "EQUITY", "change_percent": 0.01, "previous_close": 19.8,
           "open": 19.9, "volume": 3_000_000, "avg_volume": 1_000_000, "name": f"{symbol} Inc."}
    row.update(extra)
    return row


class FeatureTests(unittest.TestCase):
    def test_zero_open_is_unknown_and_rel_volume_is_computed(self):
        snap = build_snapshot([quote("A", open=0.0), quote("B")], {}, ("yahoo",), NOW)
        rows = {r.symbol: r for r in snap.rows}
        self.assertIsNone(rows["A"].get("gap_pct"))
        self.assertIsNone(rows["A"].get("from_open_pct"))
        self.assertIsNotNone(rows["B"].get("gap_pct"))
        self.assertEqual(rows["B"].get("rel_volume"), 3.0)
        self.assertFalse(rows["B"].get("is_derivative"))

    def test_rows_carry_context_columns(self):
        snap = build_snapshot([quote(f"S{k}", price=20.0 + k) for k in range(5)], {}, ("yahoo",), NOW)
        result = run_hot_list(snap, HOT_LIST_REGISTRY["top_pct_gainers"])
        for field in ("name", "rel_volume", "dollar_volume", "dist_52w_high_pct", "rs_rating_market"):
            self.assertIn(field, CONTEXT_FIELDS)
            self.assertIn(field, result.rows[0])
        self.assertEqual(result.rows[0]["symbol"], "S4")

    def test_unusual_volume_list(self):
        snap = build_snapshot([quote("HOT", volume=5_000_000), quote("QUIET", volume=900_000), quote("THIN", volume=50_000, avg_volume=10_000)],
                              {}, ("yahoo",), NOW)
        result = run_hot_list(snap, HOT_LIST_REGISTRY["unusual_volume"])
        self.assertEqual([r["symbol"] for r in result.rows], ["HOT"])  # THIN: average volume below 100K


class EndpointTests(unittest.TestCase):
    def test_derivatives_hidden_by_default_and_available_on_request(self):
        from backend.server import AppContext, Handler, Server
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        app = AppContext(ROOT, Path(tmp.name), "test", True)
        server = Server(("127.0.0.1", 0), Handler, app)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        quotes = [quote("RVMD", price=20.5), quote("RVMDW", price=60.0), quote("AAC.U", price=30.0)]
        app.feature_snapshots.publish(build_snapshot(quotes, {}, ("yahoo",), NOW))
        get = lambda path: json.load(urlopen(f"http://127.0.0.1:{server.server_port}{path}"))  # noqa: E731
        shares = get("/api/hotlists/top_pct_gainers?limit=10")
        self.assertEqual([r["symbol"] for r in shares["rows"]], ["RVMD"])
        self.assertFalse(shares["tradability_filter"]["include_derivatives"])
        everything = get("/api/hotlists/top_pct_gainers?limit=10&instruments=all")
        self.assertEqual([r["symbol"] for r in everything["rows"]], ["RVMDW", "AAC.U", "RVMD"])


if __name__ == "__main__":
    unittest.main()
