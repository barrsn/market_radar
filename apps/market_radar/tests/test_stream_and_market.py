from __future__ import annotations

import json
import logging
import shutil
import sqlite3
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from urllib.request import urlopen

from backend import stream
from backend.market_context import quadrant, regime_label, rrg_trail, snapshot_breadth
from backend.schemas import Bar, iso_utc
from backend.server import AppContext, Handler, Server, StreamLifecycle

ROOT = Path(__file__).resolve().parents[1]
UTC = timezone.utc


def daily(closes, start=datetime(2025, 1, 6, 21, tzinfo=UTC)):
    return [Bar(iso_utc(start + timedelta(days=i)), c, c, c, c, 0.0, False) for i, c in enumerate(closes)]


class StreamQueryTests(unittest.TestCase):
    def test_valid_query_and_interval_clamp(self):
        spec = stream.parse_stream_query("/api/stream?symbols=aapl,msft&chart=nvda&timeframe=5m&interval=0.1")
        self.assertEqual((spec["symbols"], spec["chart"], spec["interval"]), (["AAPL", "MSFT"], "NVDA", 2.0))
        self.assertEqual(stream.parse_stream_query("/api/stream?chart=SPY&interval=999")["interval"], 30.0)

    def test_invalid_queries(self):
        for query in ("", "symbols=../x", "chart=SPY&timeframe=2m", "chart=SPY&provider=broker", "chart=SPY&interval=x", "symbols=" + ",".join(["A"] * 201)):
            with self.subTest(query=query[:40]), self.assertRaises(stream.StreamRequestError):
                stream.parse_stream_query(f"/api/stream?{query}")


class StreamHttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = AppContext(ROOT, Path(self.tmp.name), "test", True)
        self.server = Server(("127.0.0.1", 0), Handler, self.app)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        drained = self.server.wait_for_streams_drained(timeout=5.0)
        self.assertTrue(drained, "an /api/stream handler thread did not exit after shutdown")
        self.server.server_close()
        self.tmp.cleanup()

    def test_event_stream_delivers_ticks(self):
        response = urlopen(f"{self.base}/api/stream?symbols=AAPL,MSFT&chart=AAPL&timeframe=1d&interval=2", timeout=15)
        self.assertTrue(response.headers["Content-Type"].startswith("text/event-stream"))
        ticks = []
        started = time.monotonic()
        for raw in response:
            line = raw.decode("utf-8").strip()
            if line.startswith("data:"):
                ticks.append(json.loads(line[5:]))
                if len(ticks) == 2:
                    break
        response.close()
        self.assertGreaterEqual(time.monotonic() - started, 1.5)
        self.assertEqual({row["symbol"] for row in ticks[0]["quotes"]["rows"]}, {"AAPL", "MSFT"})
        self.assertEqual(ticks[0]["chart"]["symbol"], "AAPL")
        self.assertEqual(len(ticks[0]["chart"]["bars"]), 3)

    def test_stream_limit_and_bad_request(self):
        with self.assertRaises(HTTPError) as bad:
            urlopen(f"{self.base}/api/stream?symbols=../x", timeout=5)
        self.assertEqual(bad.exception.code, 400)
        taken = 0
        while stream._slots.acquire(blocking=False):
            taken += 1
        try:
            with self.assertRaises(HTTPError) as busy:
                urlopen(f"{self.base}/api/stream?chart=AAPL", timeout=5)
            self.assertEqual(busy.exception.code, 429)
        finally:
            for _ in range(taken):
                stream._slots.release()

    def test_market_endpoint_in_demo(self):
        with urlopen(f"{self.base}/api/market", timeout=30) as response:
            payload = json.load(response)
        # The demo fixture has no index or sector ETFs; they are reported missing, never invented.
        self.assertEqual(payload["sectors"], [])
        self.assertIn("XLK", payload["missing"])
        self.assertIsNone(payload["market_breadth"])
        self.assertIn(payload["regime"]["label"], {"risk_on", "risk_off", "mixed"})
        self.assertTrue(payload["demo"])


class _NullWfile:
    """Discards writes -- these regression tests care about thread lifecycle, not bytes on the wire."""

    def write(self, data):
        pass

    def flush(self):
        pass


class _FakeStreamHandler:
    def __init__(self, server, path):
        self.server = server
        self.path = path
        self.wfile = _NullWfile()

    def _json(self, status, payload):
        raise AssertionError(f"unexpected error response in a lifecycle regression test: {status} {payload}")

    def _headers(self, status, content_type, length=None):
        pass


class _CaptureErrors(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.ERROR)
        self.records: list[logging.LogRecord] = []

    def emit(self, record):
        self.records.append(record)


class StreamLifecycleRegressionTests(unittest.TestCase):
    """Regression for the P0A race: a background /api/stream thread polling watch.events()
    must stop deterministically on shutdown, before whoever owns the runtime directory deletes
    it -- and if the directory disappears without a graceful shutdown (a real bug elsewhere),
    that must still surface as one observable, contained error, not a hang and not silence.

    Uses a fake handler/server pair instead of real sockets so timing is driven by
    `StreamLifecycle`'s events, not by HTTP round trips -- deterministic, not "usually fast enough".
    """

    def _start_stream(self, app):
        server_stub = type("ServerStub", (), {"lifecycle": None})()
        server_stub.lifecycle = StreamLifecycle()
        handler = _FakeStreamHandler(server_stub, "/api/stream?symbols=AAPL&interval=0.1")
        thread = threading.Thread(target=stream.serve_stream, args=(handler, app.live, app.watch), daemon=True)
        thread.start()
        return server_stub, thread

    def test_shutdown_before_deletion_produces_no_error_and_exits_promptly(self):
        capture = _CaptureErrors()
        logger = logging.getLogger("backend.stream")
        logger.addHandler(capture)
        try:
            with mock.patch.object(stream, "MIN_INTERVAL", 0.1):
                with tempfile.TemporaryDirectory() as td:
                    app = AppContext(ROOT, Path(td), "test", True)
                    server_stub, thread = self._start_stream(app)
                    time.sleep(0.3)  # let it tick at least once
                    server_stub.lifecycle.shutdown_event.set()
                    drained = server_stub.lifecycle.wait_for_streams_drained(timeout=5.0)
                    thread.join(2.0)
                # the temp directory (and its sqlite db) is deleted here, on `with` exit --
                # only after the thread above is already confirmed joined/drained.
            self.assertTrue(drained, "stream thread did not exit after shutdown_event was set")
            self.assertFalse(thread.is_alive(), "stream thread outlived shutdown + join timeout")
        finally:
            logger.removeHandler(capture)
        self.assertEqual(capture.records, [], "graceful shutdown must not log an error")

    def test_unexpected_directory_loss_is_observable_and_contained_not_swallowed(self):
        capture = _CaptureErrors()
        logger = logging.getLogger("backend.stream")
        logger.addHandler(capture)
        td = tempfile.mkdtemp()
        try:
            with mock.patch.object(stream, "MIN_INTERVAL", 0.1):
                app = AppContext(ROOT, Path(td), "test", True)
                server_stub, thread = self._start_stream(app)
                time.sleep(0.3)
                shutil.rmtree(td, ignore_errors=True)  # simulate an external bug, not a graceful shutdown
                thread.join(5.0)
            self.assertFalse(thread.is_alive(), "stream thread hung instead of failing the poll and exiting")
        finally:
            logger.removeHandler(capture)
            shutil.rmtree(td, ignore_errors=True)
        # Requirement: unexpected sqlite3.OperationalError must remain observable (not globally
        # swallowed) while staying contained to this one stream -- exactly one logged failure.
        self.assertEqual(len(capture.records), 1)
        self.assertIn("stream ended by an error", capture.records[0].getMessage())
        self.assertIsNotNone(capture.records[0].exc_info)
        self.assertIs(capture.records[0].exc_info[0], sqlite3.OperationalError)


class MarketContextMathTests(unittest.TestCase):
    def test_rrg_quadrants_follow_relative_strength(self):
        bench = daily([100.0] * 400)
        # A move that began within the z-score window pushes both coordinates the same way;
        # a move that rose and then flattened stays strong but loses momentum.
        rising = daily([100.0] * 370 + [100.0 + 0.6 * i for i in range(30)])
        falling = daily([100.0] * 370 + [100.0 - 0.6 * i for i in range(30)])
        faded = daily([100.0] * 300 + [100.0 + 0.6 * i for i in range(60)] + [136.0] * 40)
        self.assertEqual(quadrant(rrg_trail(rising, bench)[-1]), "leading")
        self.assertEqual(quadrant(rrg_trail(falling, bench)[-1]), "lagging")
        self.assertEqual(quadrant(rrg_trail(faded, bench)[-1]), "weakening")
        self.assertEqual(rrg_trail(daily([100.0] * 50), bench), [])

    def test_regime_label(self):
        up = {"above_sma50": True, "above_sma200": True}
        self.assertEqual(regime_label(up, {"last": 14.0}, {"advancers_pct": 0.7})["label"], "risk_on")
        down = {"above_sma50": False, "above_sma200": False}
        self.assertEqual(regime_label(down, {"last": 30.0}, {"advancers_pct": 0.2})["label"], "risk_off")
        self.assertEqual(regime_label(up, {"last": 30.0}, {"advancers_pct": 0.2})["label"], "mixed")

    def test_snapshot_breadth_groups_industries(self):
        rows = {}
        for i in range(12):
            rows[f"UP{i}"] = {"symbol": f"UP{i}", "change_percent": 0.02, "market_cap": 1e9 * (i + 1), "sector": "Technology", "industry": "Semis", "dollar_volume": 1e6}
            rows[f"DN{i}"] = {"symbol": f"DN{i}", "change_percent": -0.01, "market_cap": 1e9, "sector": "Energy", "industry": "Oil", "dollar_volume": 1e6}
        rows["TINY"] = {"symbol": "TINY", "change_percent": 0.5, "market_cap": 1, "sector": "Energy", "industry": "Rare"}
        breadth, sectors, industries = snapshot_breadth(rows)
        self.assertEqual((breadth["advancers"], breadth["decliners"]), (13, 12))
        self.assertEqual([item["industry"] for item in industries], ["Semis", "Oil"])
        self.assertEqual(industries[0]["top_by_cap"], ["UP11", "UP10", "UP9"])
        self.assertEqual(sectors[0]["etf"], "XLK")

    def test_a_sector_with_no_market_caps_ranks_on_its_median_not_as_flat(self):
        # Market cap is genuinely missing for ~37% of symbols (ETFs, many ADRs). A sector
        # whose members all lack it has no cap-weighted change; it used to rank as 0.0,
        # putting a -8% sector between a +1% and a -1% one.
        rows = {}
        for i in range(5):
            rows[f"C{i}"] = {"symbol": f"C{i}", "change_percent": 0.01, "market_cap": 1e9, "sector": "Utilities"}
            rows[f"B{i}"] = {"symbol": f"B{i}", "change_percent": -0.01, "market_cap": 1e9, "sector": "Energy"}
            rows[f"A{i}"] = {"symbol": f"A{i}", "change_percent": -0.082, "market_cap": None, "sector": "Real Estate"}
        _, sectors, _ = snapshot_breadth(rows)
        self.assertEqual([s["sector"] for s in sectors], ["Utilities", "Energy", "Real Estate"])
        self.assertIsNone(sectors[-1]["cap_weighted_change"])

    def test_sector_order_is_deterministic_on_ties(self):
        rows = {}
        for name in ("Zeta", "Alpha", "Mid"):
            for i in range(5):
                rows[f"{name}{i}"] = {"symbol": f"{name}{i}", "change_percent": 0.01, "market_cap": 1e9, "sector": name}
        _, sectors, _ = snapshot_breadth(rows)
        self.assertEqual([s["sector"] for s in sectors], ["Alpha", "Mid", "Zeta"])


if __name__ == "__main__":
    unittest.main()
