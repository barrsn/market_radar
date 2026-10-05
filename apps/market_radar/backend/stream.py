"""Server-Sent Events stream of quotes and the forming chart bar.

One HTTP connection pushes a ``tick`` event every ``interval`` seconds. The
data is only as fast as the upstream source: Yahoo quotes and charts are
delayed snapshots, not an exchange tick feed. Display only; never used by
setup decisions and never an order path.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from urllib.parse import parse_qs, urlparse

from .api import CHART_PROVIDERS, CHART_TIMEFRAMES, SYMBOL_PATTERN
from .live_data import LiveDataError
from .market_data import ProviderError
from .schemas import iso_utc, utc_now

MAX_STREAMS = 4
MAX_SECONDS = 15 * 60
MIN_INTERVAL, MAX_INTERVAL = 2.0, 30.0
BROKER_MIN_INTERVAL = 0.5  # a broker WebSocket feed is pushed to the browser up to twice a second
_slots = threading.BoundedSemaphore(MAX_STREAMS)


class StreamRequestError(ValueError):
    pass


def parse_stream_query(path: str, min_interval: float = MIN_INTERVAL) -> dict:
    query = parse_qs(urlparse(path).query)
    symbols = [s for s in (query.get("symbols") or [""])[0].upper().split(",") if s]
    chart = (query.get("chart") or [""])[0].strip().upper()
    timeframe = (query.get("timeframe") or ["1d"])[0]
    provider = (query.get("provider") or ["auto"])[0]
    try:
        interval = float((query.get("interval") or ["5"])[0])
    except ValueError as exc:
        raise StreamRequestError("interval must be a number") from exc
    if len(symbols) > 200 or not all(SYMBOL_PATTERN.match(s) for s in symbols):
        raise StreamRequestError("invalid symbols")
    if chart and not SYMBOL_PATTERN.match(chart):
        raise StreamRequestError("invalid chart symbol")
    if timeframe not in CHART_TIMEFRAMES or provider not in CHART_PROVIDERS:
        raise StreamRequestError("invalid timeframe or provider")
    if not symbols and not chart:
        raise StreamRequestError("nothing to stream")
    return {"symbols": symbols, "chart": chart, "timeframe": timeframe, "provider": provider,
            "interval": min(MAX_INTERVAL, max(min_interval, interval))}


def build_tick(live, spec: dict, watch=None, cursor: list | None = None) -> dict:
    tick = {"type": "tick", "at": iso_utc(utc_now())}
    if watch is not None and cursor is not None:
        events = watch.events(after_id=cursor[0], limit=20)
        if events:
            cursor[0] = max(event["id"] for event in events)
            tick["alert_events"] = events
    if spec["symbols"]:
        tick["quotes"] = live.quotes(spec["symbols"], ttl=max(0.4, spec["interval"] - 0.5))
    if spec["chart"]:
        try:
            chart = live.chart(spec["chart"], spec["timeframe"], spec["provider"], 30, ttl=None if live.broker() else max(1.0, spec["interval"] - 0.5))
            tick["chart"] = {key: chart.get(key) for key in ("symbol", "timeframe", "provider", "fetched_at", "last_price", "last_trade_at", "has_partial_bar", "last_completed_ts", "market_session", "freshness")}
            tick["chart"]["bars"] = chart["bars"][-3:]
        except (LiveDataError, ProviderError, ValueError) as exc:
            tick["chart_error"] = str(exc)[:160]
    return tick


def serve_stream(handler, live, watch=None) -> None:
    try:
        spec = parse_stream_query(handler.path, BROKER_MIN_INTERVAL if live.broker() else MIN_INTERVAL)
    except StreamRequestError as exc:
        handler._json(400, {"error": "invalid_stream_query", "message": str(exc)})
        return
    if not _slots.acquire(blocking=False):
        handler._json(429, {"error": "too_many_streams", "message": f"at most {MAX_STREAMS} live streams"})
        return
    # `handler.server.lifecycle` (see backend/server.py::StreamLifecycle) lets a caller (server
    # shutdown, or a test's tearDown) wait for this loop to actually exit instead of racing it.
    # Not every caller of serve_stream() runs under that Server (a unit test may pass a bare stub
    # handler), so this degrades to "always keep going" rather than failing when it's absent.
    lifecycle = getattr(handler.server, "lifecycle", None)
    shutdown_event = lifecycle.shutdown_event if lifecycle else None
    if lifecycle:
        lifecycle.stream_started()
    try:
        handler._headers(200, "text/event-stream; charset=utf-8")
        started = time.monotonic()
        latest = watch.events(limit=1) if watch is not None else []
        cursor = [latest[0]["id"] if latest else 0]
        handler.wfile.write(b"retry: 3000\n\n")
        while time.monotonic() - started < MAX_SECONDS:
            if shutdown_event is not None and shutdown_event.is_set():
                return  # deterministic shutdown: exit before touching app/DB state again
            began = time.monotonic()
            payload = json.dumps(build_tick(live, spec, watch, cursor), separators=(",", ":"))
            handler.wfile.write(f"event: tick\ndata: {payload}\n\n".encode("utf-8"))
            handler.wfile.flush()
            sleep_for = max(0.2, spec["interval"] - (time.monotonic() - began))
            if shutdown_event is not None and shutdown_event.wait(sleep_for):
                return  # woke up because of shutdown, not the timer -- exit immediately
            elif shutdown_event is None:
                time.sleep(sleep_for)
        handler.wfile.write(b"event: end\ndata: {}\n\n")
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
        pass  # the browser closed the stream
    except Exception:  # any other failure ends this stream only; the browser reconnects
        logging.getLogger(__name__).exception("stream ended by an error")
    finally:
        _slots.release()
        if lifecycle:
            lifecycle.stream_finished()
