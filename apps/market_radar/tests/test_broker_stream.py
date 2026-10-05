from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import struct
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from backend import broker_alpaca
from backend.broker_alpaca import AlpacaProvider, AlpacaStream, LiveBook, bucket_start, credentials, parse_rfc3339
from backend.schemas import Bar, iso_utc
from backend.server import AppContext
from backend.ws_client import GUID, OP_CLOSE, OP_PING, OP_TEXT, WebSocket, apply_mask, encode_frame

ROOT = Path(__file__).resolve().parents[1]
UTC = timezone.utc


class FakeAlpacaServer(threading.Thread):
    """One-connection WebSocket server that speaks the Alpaca data protocol."""

    def __init__(self, trades):
        super().__init__(daemon=True)
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.trades = trades
        self.received = []

    def read_frame(self, conn):
        head = conn.recv(2)
        length = head[1] & 0x7F
        if length == 126:
            length = struct.unpack("!H", conn.recv(2))[0]
        key = conn.recv(4)
        data = b""
        while len(data) < length:
            data += conn.recv(length - len(data))
        return head[0] & 0x0F, apply_mask(data, key)

    def run(self):
        try:
            self.serve()
        except OSError:
            pass  # the client may drop the connection first

    def serve(self):
        conn, _ = self.sock.accept()
        try:
            request = b""
            while b"\r\n\r\n" not in request:
                request += conn.recv(1024)
            key = [line.split(b": ")[1] for line in request.split(b"\r\n") if line.lower().startswith(b"sec-websocket-key")][0]
            accept = base64.b64encode(hashlib.sha1(key + GUID.encode()).digest())
            conn.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: " + accept + b"\r\n\r\n")
            send = lambda obj: conn.sendall(encode_frame(OP_TEXT, json.dumps(obj).encode(), mask=False))
            send([{"T": "success", "msg": "connected"}])
            _, auth = self.read_frame(conn)
            self.received.append(json.loads(auth))
            conn.sendall(encode_frame(OP_PING, b"hi", mask=False))
            send([{"T": "success", "msg": "authenticated"}])
            opcode, pong = self.read_frame(conn)
            self.received.append({"pong": pong.decode(), "opcode": opcode})
            _, subscribe = self.read_frame(conn)
            self.received.append(json.loads(subscribe))
            send(self.trades)
            time.sleep(0.2)
            conn.sendall(encode_frame(OP_CLOSE, struct.pack("!H", 1000), mask=False))
            time.sleep(0.2)
        finally:
            # The client (AlpacaStream.stop()) may already have torn its side down by the time we
            # get here, making any of the sends above raise OSError -- conn/sock must still close
            # deterministically instead of leaking (this was the source of the ResourceWarning:
            # unclosed socket seen in this test file's output).
            conn.close()
            self.sock.close()


class WebSocketFrameTests(unittest.TestCase):
    def test_mask_round_trip_and_lengths(self):
        for size in (0, 5, 125, 126, 70000):
            payload = os.urandom(size)
            frame = encode_frame(OP_TEXT, payload)
            self.assertEqual(frame[0], 0x81)
            offset = 2 + (2 if 126 <= size < 65536 else 8 if size >= 65536 else 0)
            key = frame[offset:offset + 4]
            self.assertEqual(apply_mask(frame[offset + 4:], key), payload)

    def test_rejects_non_websocket_url(self):
        with self.assertRaises(Exception):
            WebSocket("http://example.com").connect()


class WebSocketCloseRaceRegressionTests(unittest.TestCase):
    """Regression: AlpacaStream.stop() (caller thread) and the stream's own reconnect
    teardown / OP_CLOSE handling (background thread) can call WebSocket.close()
    concurrently. A plain "if self.sock is None: return" guard let both threads pass on
    the same socket and race tearing it down, producing an intermittent
    AttributeError: 'NoneType' object has no attribute 'close' (observed directly in a
    20-repetition full-suite run during this P0A pass). Repeats the race deterministically
    with real threads instead of relying on timing luck to reproduce it."""

    def test_many_concurrent_closers_never_raise_and_exactly_one_tears_down(self):
        for _ in range(200):
            ws = WebSocket("ws://127.0.0.1:1")
            sock = mock.Mock()
            ws.sock = sock
            errors = []

            def close_it():
                try:
                    ws.close()
                except Exception as exc:  # pragma: no cover - failure path under test
                    errors.append(exc)

            threads = [threading.Thread(target=close_it) for _ in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(2.0)
            self.assertEqual(errors, [])
            self.assertIsNone(ws.sock)
            sock.close.assert_called_once()


class AlpacaStreamTests(unittest.TestCase):
    def test_stream_authenticates_subscribes_and_builds_bars(self):
        trades = [
            {"T": "t", "S": "AAPL", "p": 100.0, "s": 10, "t": "2026-09-16T14:31:05.123456789Z"},
            {"T": "t", "S": "AAPL", "p": 101.5, "s": 5, "t": "2026-09-16T14:33:00Z"},
            {"T": "t", "S": "AAPL", "p": 99.5, "s": 7, "t": "2026-09-16T14:34:59.9Z"},
            {"T": "q", "S": "AAPL", "bp": 99.4, "ap": 99.6, "t": "2026-09-16T14:35:00Z"},
            {"T": "t", "S": "AAPL", "p": 99.8, "s": 1, "t": "2026-09-16T22:00:00Z"},
        ]
        server = FakeAlpacaServer(trades)
        server.start()
        book = LiveBook()
        stream = AlpacaStream(book, "iex", ("KEY", "SECRET"))
        with mock.patch.object(broker_alpaca, "STREAM_URL", f"ws://127.0.0.1:{server.port}/{{feed}}"):
            stream.want({"AAPL"})
            deadline = time.time() + 10
            while time.time() < deadline and book.trades.get("AAPL", {}).get("price") != 99.8:
                time.sleep(0.05)
            stream.stop()
        server.join(5)
        self.assertEqual(server.received[0], {"action": "auth", "key": "KEY", "secret": "SECRET"})
        self.assertEqual(server.received[1], {"pong": "hi", "opcode": 0xA})
        self.assertEqual(server.received[2], {"action": "subscribe", "trades": ["AAPL"], "quotes": ["AAPL"]})
        bar = book.forming_bar("AAPL", "5m", datetime(2026, 9, 16, 14, 34, tzinfo=UTC))
        self.assertEqual((bar.timestamp, bar.open, bar.high, bar.low, bar.close, bar.volume), ("2026-09-16T14:30:00Z", 100.0, 101.5, 99.5, 99.5, 22.0))
        self.assertTrue(bar.is_partial_bar)
        self.assertEqual(book.trades["AAPL"]["price"], 99.8)  # after-hours print updates the last price only
        self.assertEqual(book.quotes["AAPL"]["bid"], 99.4)
        self.assertNotIn("SECRET", json.dumps(stream.state))

    def test_interest_expires_and_is_capped(self):
        stream = AlpacaStream(LiveBook(), "iex", ("k", "s"))
        stream._thread = mock.Mock(is_alive=lambda: True)
        stream.want({f"S{i}" for i in range(40)})
        self.assertEqual(len(stream.wanted), 30)
        with mock.patch.object(broker_alpaca.time, "monotonic", return_value=time.monotonic() + 120):
            stream.want({"NEW"})
        self.assertEqual(stream.wanted, {"NEW"})


class AlpacaRestTests(unittest.TestCase):
    def response(self, payload):
        handle = mock.MagicMock()
        handle.__enter__.return_value.read.return_value = json.dumps(payload).encode()
        return handle

    def test_credentials_from_environment_only(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(credentials())
            self.assertFalse(AlpacaProvider().available)
        with mock.patch.dict(os.environ, {"ALPACA_API_KEY": "KEYVALUE123", "ALPACA_SECRET_KEY": "S3CRETVALUE"}, clear=True):
            provider = AlpacaProvider()
            self.assertTrue(provider.available)
            status = json.dumps(provider.status())
            self.assertNotIn("S3CRETVALUE", status)
            self.assertNotIn("KEYVALUE123", status)

    def test_bars_pagination_headers_and_partial_filter(self):
        pages = [
            {"bars": [{"t": "2026-09-14T04:00:00Z", "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 10}], "next_page_token": "abc"},
            {"bars": [{"t": "2026-09-15T04:00:00Z", "o": 1.5, "h": 2.5, "l": 1, "c": 2, "v": 20}, {"t": "2026-09-16T04:00:00Z", "o": 2, "h": 3, "l": 1.9, "c": 2.9, "v": 5}], "next_page_token": None},
        ]
        with mock.patch.dict(os.environ, {"APCA_API_KEY_ID": "id", "APCA_API_SECRET_KEY": "sk"}, clear=True):
            provider = AlpacaProvider()
            with mock.patch("backend.broker_alpaca.urlopen", side_effect=[self.response(p) for p in pages]) as opener:
                bars = provider.fetch_bars("AAPL", "1d", "2026-09-16T18:00:00Z", 2)
        request = opener.call_args_list[1].args[0]
        self.assertEqual(request.get_header("Apca-api-key-id"), "id")
        self.assertIn("page_token=abc", request.full_url)
        self.assertIn("feed=iex", request.full_url)
        self.assertEqual([b.timestamp for b in bars], ["2026-09-14T04:00:00Z", "2026-09-15T04:00:00Z"])  # today's bar is still forming

    def test_snapshots_and_live_overlay(self):
        payload = {"AAPL": {"latestTrade": {"p": 110.0, "t": "2026-09-16T15:00:00.5Z"}, "dailyBar": {"c": 110, "v": 1000}, "prevDailyBar": {"c": 100}}}
        with mock.patch.dict(os.environ, {"APCA_API_KEY_ID": "id", "APCA_API_SECRET_KEY": "sk"}, clear=True):
            provider = AlpacaProvider()
            with mock.patch("backend.broker_alpaca.urlopen", return_value=self.response(payload)):
                rows, failures = provider.fetch_quotes(["AAPL", "MSFT"])
        self.assertAlmostEqual(rows[0]["change_percent"], 0.10)
        self.assertEqual(failures[0]["symbol"], "MSFT")
        provider.book.on_trade("AAPL", 111.0, 3, "2026-09-16T15:01:00Z")
        history = [Bar("2026-09-16T14:55:00Z", 1, 1, 1, 1, 1, False)]
        bars, extra = provider.live_overlay("AAPL", "5m", history, datetime(2026, 9, 16, 15, 2, tzinfo=UTC))
        self.assertEqual(bars[-1].timestamp, "2026-09-16T15:00:00Z")
        self.assertTrue(bars[-1].is_partial_bar)
        self.assertEqual(extra["last_price"], 111.0)

    def test_bucket_start_and_timestamps(self):
        self.assertEqual(iso_utc(bucket_start(datetime(2026, 9, 16, 14, 44, 59, tzinfo=UTC), "15m")), "2026-09-16T14:30:00Z")
        self.assertEqual(iso_utc(bucket_start(datetime(2026, 9, 16, 15, 10, tzinfo=UTC), "1h")), "2026-09-16T14:30:00Z")
        self.assertEqual(parse_rfc3339("2026-09-16T15:00:00.123456789Z").microsecond, 123456)


class LiveServiceBrokerTests(unittest.TestCase):
    def test_chart_and_quotes_route_through_broker(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"APCA_API_KEY_ID": "id", "APCA_API_SECRET_KEY": "sk"}):
            app = AppContext(ROOT, Path(tmp), "test", False)
            broker = app.providers["alpaca"]
            broker.stream = mock.Mock(wanted=set(), subscribed=set(), state={"authenticated": True})
            broker.raw_bars = mock.Mock(return_value=[Bar("2026-09-16T14:30:00Z", 1, 2, 0.5, 1.5, 10, False)])
            broker.snapshots = mock.Mock(return_value=[{"symbol": "AAPL", "price": 100.0, "change_percent": 0.0, "last_trade_at": "2026-09-16T14:00:00Z"}])
            broker.book.on_trade("AAPL", 101.0, 1, "2026-09-16T14:31:00Z")
            chart = app.live.chart("AAPL", "5m", "auto", 100)
            quotes = app.live.quotes(["AAPL"])
            self.assertEqual(chart["provider"], "alpaca")
            self.assertEqual(chart["freshness"], "alpaca_iex_streaming")
            self.assertEqual(quotes["rows"][0]["price"], 101.0)
            self.assertAlmostEqual(quotes["rows"][0]["change_percent"], 0.01)
            self.assertEqual(app.data_state(), "broker_streaming")
            broker.stream.want.assert_called()


class ChartFreshnessStateIntegrationTests(unittest.TestCase):
    """P0 integration proof: LiveService.chart() actually wires freshness_state() in,
    not just that the function exists in isolation. Mocks `utc_now()` to a controlled
    mid-session instant so the assertion is deterministic regardless of when this test
    actually runs -- the exact "1D shows yesterday's close during today's session"
    scenario that was reported as looking stale."""

    def test_daily_chart_showing_yesterdays_close_mid_session_reports_current(self):
        with tempfile.TemporaryDirectory() as tmp:
            # force_demo=False: chart() forces provider="demo" whenever force_demo is
            # True, which would bypass the mocked "local" provider entirely.
            app = AppContext(ROOT, Path(tmp), "test", False)
            local = mock.Mock()
            local.fetch_bars = mock.Mock(return_value=[Bar("2026-09-15T13:30:00Z", 10, 10.5, 9.5, 10.2, 1000, False)])
            app.providers["local"] = local
            mid_session = datetime(2026, 9, 16, 15, 30, tzinfo=UTC)  # Wed, 11:30 ET
            with mock.patch("backend.live_data.utc_now", return_value=mid_session):
                chart = app.live.chart("AAPL", "1d", "local", 30)
        self.assertEqual(chart["freshness_state"]["state"], "CURRENT")
        self.assertEqual(chart["freshness_state"]["bars_behind"], 0)

    def test_daily_chart_missing_todays_bar_long_after_close_reports_provider_delayed(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = AppContext(ROOT, Path(tmp), "test", False)
            local = mock.Mock()
            local.fetch_bars = mock.Mock(return_value=[Bar("2026-09-15T13:30:00Z", 10, 10.5, 9.5, 10.2, 1000, False)])
            app.providers["local"] = local
            long_after_close = datetime(2026, 9, 16, 21, 0, tzinfo=UTC)  # well past the 20:00 UTC close
            with mock.patch("backend.live_data.utc_now", return_value=long_after_close):
                chart = app.live.chart("AAPL", "1d", "local", 30)
        self.assertEqual(chart["freshness_state"]["state"], "PROVIDER_DELAYED")


if __name__ == "__main__":
    unittest.main()
