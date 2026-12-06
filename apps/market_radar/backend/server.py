from __future__ import annotations

import argparse
import gzip
import json
import logging
import mimetypes
import os
import signal
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .api import API
from .cache import FileCache
from .close_history import CloseHistory
from .broker_alpaca import FEED_SYMBOL_LIMIT, AlpacaProvider
from .config_contract import ConfigError, validate_configs
from .feature_snapshot import FeatureSnapshotStore
from .live_data import LiveService
from .market_context import MarketContextService
from .stream import serve_stream
from .watch import AlertMonitor, WatchStore, WatchlistUniverses
from .market_calendar import calendar_status
from .market_data import DemoProvider, LocalBarsProvider, YahooProvider, local_data_root_from_environment
from .tvremix import TvremixSnapshotProvider
from .scanner import ScanEngine, ScanManager
from .schemas import iso_utc, utc_now
from .security import MAX_BODY_BYTES, SECURITY_HEADERS, safe_static_path
from .storage import DEFAULT_MAX_STORED_SCANS, Storage
from .universe import UniverseCatalog


PROVIDER_CAPABILITIES = {
    # `provider_limits`: caps imposed by the upstream provider itself (would fail even with different code).
    # `internal_safety_caps`: caps this codebase chose to impose on top of a provider that would allow more.
    "yahoo": {"history": True, "quotes": True, "trades": False, "stream": False, "delay": "up to 15 min (exchange dependent)", "coverage": "US listed, full market", "auth": "none (cookie+crumb for quotes)",
              "provider_limits": ["undocumented, unofficial endpoint; ~1,000 symbols accepted per quote request in practice"],
              "internal_safety_caps": ["chart/history requests rate limited to 180/min here", "quote batches capped at 800 symbols per request here"], "cost": "free, no SLA"},
    "nasdaq": {"history": False, "quotes": True, "trades": False, "stream": False, "delay": "delayed snapshot", "coverage": "about 7,000 US stocks", "auth": "none",
               "provider_limits": ["single bulk endpoint, no pagination control"], "internal_safety_caps": ["cached 60 s here to avoid hammering the endpoint"], "cost": "free, no SLA"},
    "alpaca": {"history": True, "quotes": True, "trades": True, "stream": True, "delay": "real time", "coverage": "iex feed: IEX trades only (a few percent of consolidated volume); sip feed: consolidated NBBO/tape",
               "auth": "encrypted local store (DPAPI) or environment variables",
               "provider_limits": ["iex (Basic, free): ~30 WebSocket symbols per connection — Alpaca's own cap", "REST ~200 requests/min on the free plan"],
               "internal_safety_caps": [f"sip feed subscription capped at {FEED_SYMBOL_LIMIT['sip']} symbols here, even though Alpaca's paid Plus/SIP plan allows unlimited WS subscriptions — see backend/broker_alpaca.py"],
               "cost": "iex free with an account; sip requires a paid Alpaca market data plan"},
    "local": {"history": True, "quotes": True, "trades": False, "stream": False, "delay": "as exported", "coverage": "files under ALGOTDS_MARKET_DATA", "auth": "none",
              "provider_limits": [], "internal_safety_caps": ["disk and file layout conventions in backend/market_data.py"], "cost": "free"},
    "tvremix": {"history": True, "quotes": False, "trades": False, "stream": False, "delay": "snapshot time", "coverage": "imported MCP snapshots", "auth": "handled by the MCP host, never by this app",
                "provider_limits": [], "internal_safety_caps": ["only symbols already imported as a validated snapshot"], "cost": "per TVREMIX plan"},
    "demo": {"history": True, "quotes": True, "trades": False, "stream": False, "delay": "fixed July 2026 sample", "coverage": "24 symbols", "auth": "none", "provider_limits": [], "internal_safety_caps": [], "cost": "free"},
}


class AppContext:
    def __init__(self, app_root: Path, runtime_root: Path, instance_token: str, force_demo=False):
        self.app_root = app_root
        self.runtime_root = runtime_root
        self.instance_token = instance_token
        self.version = (app_root / "VERSION").read_text().strip()
        self.config = json.loads((app_root / "configs/app.json").read_text())
        # Fail at startup with every problem named, rather than as a KeyError or a
        # silently out-of-range value in the middle of a scan.
        config_errors = validate_configs(app_root)
        if config_errors:
            raise ConfigError("invalid configuration:\n  - " + "\n  - ".join(config_errors))
        self.column_presets = json.loads((app_root / "configs/column_presets.json").read_text(encoding="utf-8"))
        self.frontend_root = app_root / "frontend"
        self.handoff_root = runtime_root / "snapshots" / "scanner_handoff"
        for directory in [runtime_root / "cache", runtime_root / "logs", runtime_root / "snapshots", runtime_root / "database", self.handoff_root]:
            directory.mkdir(parents=True, exist_ok=True)
        self.universes = UniverseCatalog(
            app_root / "configs/universes.json",
            runtime_root / "cache" / "universe",
            timeout_seconds=self.config.get("universe", {}).get("timeout_seconds", 6),
        )
        self.storage = Storage(runtime_root / "database" / "market_radar.sqlite3",
                               int(self.config["scanner"].get("max_stored_scans", DEFAULT_MAX_STORED_SCANS)))
        self.watch = WatchStore(runtime_root / "database" / "market_radar.sqlite3")
        self.universes = WatchlistUniverses(self.universes, self.watch)
        cache = FileCache(runtime_root / "cache" / "market_data", int(self.config["provider"]["cache_ttl_seconds"]))
        provider_config = self.config["provider"]
        self.providers = {
            "demo": DemoProvider(app_root / "fixtures/demo-bars.json"),
            "local": LocalBarsProvider(local_data_root_from_environment()),
            "tvremix": TvremixSnapshotProvider(runtime_root / "snapshots" / "tvremix"),
            "alpaca": AlpacaProvider(float(provider_config["timeout_seconds"]) + 4.0),
            "yahoo": YahooProvider(
                cache,
                timeout_seconds=provider_config["timeout_seconds"],
                retries=provider_config["retries"],
                per_minute=provider_config["rate_limit_per_minute"],
                batch_per_minute=provider_config.get("batch_rate_limit_per_minute", 360),
                batch_workers=provider_config.get("batch_workers", 8),
                batch_size=provider_config.get("batch_size", 80),
            ),
        }
        self.market_cache = cache
        # Keep the runtime cache bounded: histories are re-keyed whenever a new bar is due.
        self.pruned_cache_entries = cache.prune(max_age_seconds=3 * 86400)
        self.force_demo = force_demo
        self.live = LiveService(self.providers, force_demo, float(provider_config["timeout_seconds"]))
        self.market = MarketContextService(self.providers, self.live, force_demo)
        self.alert_monitor = AlertMonitor(self.watch, self.live)
        self.feature_snapshots = FeatureSnapshotStore()
        self.close_history = None
        if not force_demo and provider_config.get("close_history_enabled", True):
            self.close_history = CloseHistory(runtime_root / "cache" / "close_history" / "daily_closes.json.gz")
        self.engine = ScanEngine(self.universes, self.providers, self.storage, self.version, self.config, self.feature_snapshots,
                                 close_history=self.close_history)
        self.manager = ScanManager(self.engine, self.config["scanner"].get("max_in_memory_scans", 25))
        self.api = API(self)

    def data_state(self) -> str:
        if self.force_demo:
            return "demo"
        alpaca = self.providers["alpaca"].status()
        if alpaca["configured"]:
            stream = alpaca["stream"] or {}
            return "broker_streaming" if stream.get("authenticated") else "broker_rest"
        yahoo = self.providers["yahoo"].status()
        if yahoo["circuit_open"] or yahoo["bars"].get("consecutive_failures", 0) >= 3:
            return "degraded"
        if yahoo["quotes"].get("consecutive_failures", 0) >= 3:
            return "quotes_fallback"
        return "live" if yahoo["bars"].get("last_success_at") else "idle"

    def status(self):
        now = utc_now()
        local = self.providers["local"]
        tvremix = self.providers["tvremix"]
        return {
            "status": "ok",
            "version": self.version,
            "backend": "connected",
            "host": "127.0.0.1",
            "provider": "demo" if self.force_demo else "auto",
            "mode": "demo" if self.force_demo else "auto",
            **{key: (iso_utc(value) if hasattr(value, "tzinfo") else value) for key, value in calendar_status(now).items() if key != "calendar_quality"},
            "market_calendar_quality": calendar_status(now)["calendar_quality"],
            "data": {
                "state": self.data_state(),
                "yahoo": self.providers["yahoo"].status(),
                "alpaca": self.providers["alpaca"].status(),
                "cache": {**self.market_cache.stats(), "pruned_at_start": self.pruned_cache_entries},
                "close_history": self.close_history.status() if self.close_history else {"state": "disabled"},
                "capabilities": PROVIDER_CAPABILITIES,
            },
            "as_of": iso_utc(now),
            "research_only": True,
            "order_execution": False,
            "broker_access": "market data read-only" if self.providers["alpaca"].available else "not configured",
            "runtime_root": str(self.runtime_root),
            "local_data": {
                "available": bool(local.available),
                "root": str(local.root) if local.root else None,
                "environment_variable": "ALGOTDS_MARKET_DATA",
            },
            "tvremix": tvremix.status(),
        }


# Per socket operation, not per connection: StreamRequestHandler applies it with
# settimeout(), so it bounds one blocked read or write and never an idle SSE stream
# (which sleeps between ticks without touching the socket). Without it a client that
# sends Content-Length and withholds the body pinned a worker thread forever, and an
# SSE client that stops reading without closing -- a browser tab the OS or Chrome has
# frozen does exactly that -- blocked the tick write forever and never released its
# stream slot; four such tabs killed live streaming for everyone until a restart.
SOCKET_TIMEOUT_SECONDS = 60


class Handler(BaseHTTPRequestHandler):
    server_version = "MarketRadar/2.8"
    timeout = SOCKET_TIMEOUT_SECONDS

    def log_message(self, fmt, *args):
        logging.getLogger("http").info("%s - %s", self.address_string(), fmt % args)

    @property
    def app(self):
        return self.server.app

    def _headers(self, status, content_type, length=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        for key, value in SECURITY_HEADERS.items():
            self.send_header(key, value)
        if length is not None:
            self.send_header("Content-Length", str(length))
        self.end_headers()

    def _json(self, status, payload):
        data = (json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
        if len(data) > 2048 and "gzip" in (self.headers.get("Accept-Encoding") or ""):
            data = gzip.compress(data, compresslevel=5)  # scan results shrink several-fold
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
            for key, value in SECURITY_HEADERS.items():
                self.send_header(key, value)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
        else:
            self._headers(status, "application/json; charset=utf-8", len(data))
        self.wfile.write(data)

    def do_GET(self):
        try:
            if self.path.startswith("/api/stream"):
                serve_stream(self, self.app.live, self.app.watch)
                return
            if self.path.startswith("/api/"):
                status, payload = self.app.api.get(self.path)
                self._json(status, payload)
                return
            path = safe_static_path(self.app.frontend_root, self.path)
            if path is None:
                path = self.app.frontend_root / "index.html" if "." not in self.path else None
            if path is None or not path.is_file():
                self._json(404, {"error": "not_found"})
                return
            data = path.read_bytes()
            content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            self._headers(200, content_type, len(data))
            self.wfile.write(data)
        except Exception as exc:
            logging.exception("GET failed")
            self._json(500, {"error": "internal_error", "message": str(exc)[:200]})

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 0 or length > MAX_BODY_BYTES:
                self._json(413, {"error": "body_too_large"})
                return
            if self.headers.get_content_type() != "application/json":
                self._json(415, {"error": "json_required"})
                return
            try:
                raw = self.rfile.read(length)
            except TimeoutError:
                # The client declared a body and never sent it: drop the connection
                # quietly rather than letting the timeout surface as a server traceback.
                self.close_connection = True
                return
            payload = json.loads(raw or b"{}")
            if not isinstance(payload, dict):
                raise ValueError("JSON body must be object")
            status, response = self.app.api.post(self.path, payload)
            self._json(status, response)
        except (ValueError, KeyError, TypeError) as exc:
            self._json(400, {"error": "invalid_request", "message": str(exc)})
        except Exception as exc:
            logging.exception("POST failed")
            self._json(500, {"error": "internal_error", "message": str(exc)[:200]})


class StreamLifecycle:
    """Tracks in-flight SSE (`/api/stream`) handler threads.

    SSE handlers run on `ThreadingHTTPServer` daemon request threads, so
    `ThreadingHTTPServer.server_close()` never waits for them: `socketserver` only joins
    non-daemon threads, and `Server.daemon_threads = True` below (deliberately, so one stuck
    connection can never block process shutdown). Left alone, a stream thread can keep polling
    app state -- including a SQLite path under a test's temp `runtime_root` -- after whoever
    owns that state has torn it down, producing a background `sqlite3.OperationalError` traceback
    that races the test that "already passed". `shutdown_event` lets `stream.serve_stream` notice
    a shutdown and exit within one poll interval instead of waiting for the next failed socket
    write; `wait_for_streams_drained` lets a caller (a test's tearDown, or a future graceful-
    shutdown path) block until every such thread has actually finished, so cleanup ordering is
    deterministic instead of "probably fast enough".
    """

    def __init__(self) -> None:
        self.shutdown_event = threading.Event()
        self._count_lock = threading.Lock()
        self._active_count = 0
        self._drained = threading.Event()
        self._drained.set()

    def stream_started(self) -> None:
        with self._count_lock:
            self._active_count += 1
            self._drained.clear()

    def stream_finished(self) -> None:
        with self._count_lock:
            self._active_count -= 1
            if self._active_count <= 0:
                self._active_count = 0
                self._drained.set()

    def wait_for_streams_drained(self, timeout: float = 5.0) -> bool:
        """Block until every in-flight `/api/stream` handler has returned. Returns False on
        timeout (a caller that cares should treat that as a bug, not silently proceed)."""
        return self._drained.wait(timeout)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler, app):
        super().__init__(address, handler)
        self.app = app
        self.lifecycle = StreamLifecycle()

    def shutdown(self) -> None:
        self.lifecycle.shutdown_event.set()
        super().shutdown()

    def wait_for_streams_drained(self, timeout: float = 5.0) -> bool:
        return self.lifecycle.wait_for_streams_drained(timeout)


def write_instance(runtime_root, pid, token, app_root, port):
    value = {
        "pid": pid,
        "instance_token": token,
        "app_root": str(app_root.resolve()),
        "port": port,
        "created_at": iso_utc(utc_now()),
    }
    (runtime_root / "instance.json").write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--runtime-root", required=True)
    parser.add_argument("--instance-token", required=True)
    parser.add_argument("--demo", action="store_true")
    args = parser.parse_args(argv)
    if args.host not in {"127.0.0.1", "localhost"}:
        raise SystemExit("Market Radar binds to loopback only")
    app_root = Path(__file__).resolve().parents[1]
    runtime = Path(args.runtime_root).expanduser().resolve()
    runtime.mkdir(parents=True, exist_ok=True)
    (runtime / "logs").mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=runtime / "logs" / "market_radar.log", level=logging.INFO, format="%(asctime)sZ %(levelname)s %(name)s %(message)s")
    app = AppContext(app_root, runtime, args.instance_token, args.demo)
    app.alert_monitor.start()
    server = Server((args.host, args.port), Handler, app)
    write_instance(runtime, os.getpid(), args.instance_token, app_root, args.port)

    def stop(*_):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    logging.info("started host=%s port=%s version=%s", args.host, args.port, app.version)
    try:
        server.serve_forever(poll_interval=0.25)
    finally:
        server.server_close()
        try:
            (runtime / "instance.json").unlink()
        except FileNotFoundError:
            pass


if __name__ == "__main__":
    main()
