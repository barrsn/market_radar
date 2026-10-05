"""Blocked sockets must not pin server threads or stream slots forever.

Found by review: a POST that declares Content-Length and withholds the body blocked a
worker thread indefinitely, and an SSE client that stops reading without closing (a tab
the OS or Chrome has frozen) blocked the tick write forever and never released its slot
-- four such clients killed live streaming for everyone until a restart.
"""
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from backend import stream as stream_module
from backend.security import safe_static_path
from backend.server import SOCKET_TIMEOUT_SECONDS, AppContext, Handler, Server
from backend.watch import MAX_WATCHLIST_SYMBOLS, WatchStore

ROOT = Path(__file__).resolve().parents[1]


class HandlerTimeoutTests(unittest.TestCase):
    def test_the_handler_has_a_finite_socket_timeout(self):
        self.assertIsNotNone(Handler.timeout)
        self.assertGreater(Handler.timeout, 0)
        self.assertEqual(Handler.timeout, SOCKET_TIMEOUT_SECONDS)

    def test_a_post_that_withholds_its_body_is_dropped_instead_of_pinning_a_thread(self):
        class QuickTimeoutHandler(Handler):
            timeout = 1  # keep the test fast; production uses SOCKET_TIMEOUT_SECONDS

        with tempfile.TemporaryDirectory() as td:
            app = AppContext(ROOT, Path(td), "test", True)
            server = Server(("127.0.0.1", 0), QuickTimeoutHandler, app)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                client = socket.create_connection(("127.0.0.1", server.server_port), timeout=10)
                client.sendall(b"POST /api/watchlists HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n"
                               b"Content-Length: 2\r\n\r\n")
                started = time.monotonic()
                # The server gives up on the missing body and closes the connection.
                data = b""
                while True:
                    chunk = client.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                elapsed = time.monotonic() - started
                client.close()
            finally:
                server.shutdown()
                server.server_close()
        self.assertLess(elapsed, 8.0, "a stalled request must be released by the socket timeout")


class StreamSlotReleaseTests(unittest.TestCase):
    def test_a_write_that_times_out_releases_the_stream_slot(self):
        # The socket timeout turns a forever-blocked write into a TimeoutError; the stream
        # must end and give its slot back, or MAX_STREAMS such clients exhaust streaming.
        for _ in range(stream_module.MAX_STREAMS + 2):
            handler = mock.MagicMock()
            handler.path = "/api/stream?symbols=AAPL&interval=5"
            handler.server = mock.MagicMock(spec=[])  # no lifecycle attribute
            handler.wfile.write.side_effect = TimeoutError("timed out")
            live = mock.MagicMock()
            live.broker.return_value = None
            stream_module.serve_stream(handler, live)
            # A 429 would mean the previous call leaked its slot.
            rejected = [call for call in handler._json.call_args_list if call.args and call.args[0] == 429]
            self.assertEqual(rejected, [], "a timed-out stream leaked its slot")
        # Every slot is still available afterwards.
        acquired = [stream_module._slots.acquire(blocking=False) for _ in range(stream_module.MAX_STREAMS)]
        try:
            self.assertTrue(all(acquired))
        finally:
            for ok in acquired:
                if ok:
                    stream_module._slots.release()


class WatchlistCapTests(unittest.TestCase):
    def test_concurrent_adds_cannot_overshoot_the_cap(self):
        with tempfile.TemporaryDirectory() as td:
            store = WatchStore(Path(td) / "w.sqlite3")
            store.create_watchlist("Race")
            store.add_symbols("Race", [f"S{i:03d}" for i in range(MAX_WATCHLIST_SYMBOLS - 3)])
            errors = []

            def add(index):
                try:
                    store.add_symbols("Race", [f"N{index:02d}"])
                except ValueError as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=add, args=(i,)) for i in range(10)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertLessEqual(len(store.symbols("Race")), MAX_WATCHLIST_SYMBOLS)
            self.assertEqual(len(errors), 7)

    def test_re_adding_a_present_symbol_to_a_full_list_is_a_no_op(self):
        with tempfile.TemporaryDirectory() as td:
            store = WatchStore(Path(td) / "w.sqlite3")
            store.create_watchlist("Full")
            store.add_symbols("Full", [f"S{i:03d}" for i in range(MAX_WATCHLIST_SYMBOLS)])
            store.add_symbols("Full", ["S000"])  # already present: must not raise
            self.assertEqual(len(store.symbols("Full")), MAX_WATCHLIST_SYMBOLS)


class StaticPathTests(unittest.TestCase):
    def test_an_embedded_nul_is_a_not_found_not_a_server_error(self):
        self.assertIsNone(safe_static_path(ROOT / "frontend", "/index.html%00.txt"))
        self.assertIsNone(safe_static_path(ROOT / "frontend", "/index.html\x00.txt"))

    def test_a_normal_file_still_resolves(self):
        self.assertIsNotNone(safe_static_path(ROOT / "frontend", "/app.js"))


if __name__ == "__main__":
    unittest.main()
