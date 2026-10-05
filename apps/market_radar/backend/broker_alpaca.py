"""Alpaca market data (read-only): REST history and snapshots plus a live WebSocket feed.

Credentials come only from the environment (APCA_API_KEY_ID / APCA_API_SECRET_KEY,
the names Alpaca's own SDKs use) and are never logged, stored or returned by the
API. The free `iex` feed carries IEX trades only, so its volume is a small share
of consolidated volume; `sip` needs a paid Alpaca data plan. There is no order
path here: this module only reads market data.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from . import secrets_store
from .market_calendar import NY, TIMEFRAME_SECONDS, bar_is_partial, session_bounds
from .market_data import ProviderError
from .schemas import Bar, iso_utc, parse_utc, utc_now, validate_bars
from .ws_client import WebSocket, WebSocketError

UTC = timezone.utc
DATA_URL = "https://data.alpaca.markets/v2"
STREAM_URL = "wss://stream.data.alpaca.markets/v2/{feed}"
REST_TIMEFRAME = {"5m": "5Min", "15m": "15Min", "1h": "1Hour", "1d": "1Day"}
LOOKBACK_DAYS = {"5m": 10, "15m": 30, "1h": 120, "1d": 800}
# `iex: 30` is Alpaca's own Basic-plan WebSocket symbol cap (a real PROVIDER_LIMIT).
# `sip: 1000` is not an Alpaca limit — Alpaca's Plus/SIP plan allows unlimited WS
# subscriptions. It is an INTERNAL_SAFETY_CAP: past a few hundred names a single
# process fanning out per-symbol state stops being "hot symbols" and starts being
# a second full-market scanner, which belongs in the cross-sectional path instead.
FEED_SYMBOL_LIMIT = {"iex": 30, "sip": 1000}
FEED_SYMBOL_LIMIT_KIND = {"iex": "PROVIDER_LIMIT", "sip": "INTERNAL_SAFETY_CAP"}
log = logging.getLogger(__name__)


def parse_rfc3339(stamp: str) -> datetime:
    """Alpaca timestamps carry up to nanoseconds; Python accepts at most microseconds."""
    text = stamp.rstrip("Z")
    if "." in text:
        head, fraction = text.split(".", 1)
        text = f"{head}.{fraction[:6]}"
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


def credentials() -> tuple[str, str] | None:
    """Prefer the local encrypted store (`python -m backend.secrets_store set alpaca`),
    fall back to environment variables for compatibility and non-Windows/CI use."""
    stored = secrets_store.load_secret("alpaca")
    if stored:
        key, secret = stored.get("key_id", "").strip(), stored.get("secret_key", "").strip()
        if key and secret:
            return key, secret
    # Alpaca SDK names first, then the names OpenTerminalUI uses.
    key = (os.environ.get("APCA_API_KEY_ID") or os.environ.get("ALPACA_API_KEY") or "").strip()
    secret = (os.environ.get("APCA_API_SECRET_KEY") or os.environ.get("ALPACA_SECRET_KEY") or "").strip()
    return (key, secret) if key and secret else None


def credentials_source() -> str | None:
    if secrets_store.load_secret("alpaca"):
        return "encrypted local store (DPAPI)"
    if credentials():
        return "environment variables"
    return None


def bucket_start(ts: datetime, timeframe: str) -> datetime:
    """Start of the bar that contains ``ts`` (intraday bars are anchored at the session open)."""
    if timeframe == "1d":
        return datetime.combine(ts.astimezone(NY).date(), datetime.min.time(), UTC)
    step = TIMEFRAME_SECONDS[timeframe]
    bounds = session_bounds(ts.astimezone(NY).date())
    anchor = bounds[0] if bounds else ts.replace(minute=0, second=0, microsecond=0)
    offset = int((ts - anchor).total_seconds()) // step * step
    return anchor + timedelta(seconds=offset)


class LiveBook:
    """Latest trade/quote per symbol and forming bars built from trades."""

    TIMEFRAMES = ("5m", "15m", "1h")

    def __init__(self):
        self.lock = threading.Lock()
        self.trades: dict[str, dict] = {}
        self.quotes: dict[str, dict] = {}
        self.forming: dict[tuple[str, str], dict] = {}

    def on_trade(self, symbol: str, price: float, size: float, stamp: str) -> None:
        ts = parse_rfc3339(stamp)
        with self.lock:
            self.trades[symbol] = {"price": price, "size": size, "at": iso_utc(ts)}
            bounds = session_bounds(ts.astimezone(NY).date())
            if not bounds or not bounds[0] <= ts < bounds[1]:
                return  # extended-hours prints update the last price only
            for timeframe in self.TIMEFRAMES:
                start = bucket_start(ts, timeframe)
                key = (symbol, timeframe)
                bar = self.forming.get(key)
                if bar is None or bar["start"] != start:
                    self.forming[key] = {"start": start, "open": price, "high": price, "low": price, "close": price, "volume": size}
                else:
                    bar["high"] = max(bar["high"], price)
                    bar["low"] = min(bar["low"], price)
                    bar["close"] = price
                    bar["volume"] += size

    def on_quote(self, symbol: str, bid: float, ask: float, stamp: str) -> None:
        with self.lock:
            self.quotes[symbol] = {"bid": bid, "ask": ask, "at": iso_utc(parse_rfc3339(stamp))}

    def forming_bar(self, symbol: str, timeframe: str, now: datetime) -> Bar | None:
        with self.lock:
            bar = self.forming.get((symbol, timeframe))
            if not bar:
                return None
            return Bar(iso_utc(bar["start"]), bar["open"], bar["high"], bar["low"], bar["close"], bar["volume"], bar_is_partial(bar["start"], timeframe, now))


class AlpacaStream:
    """Background WebSocket consumer with reconnect and subscription diffing."""

    def __init__(self, book: LiveBook, feed: str, creds: tuple[str, str]):
        self.book = book
        self.feed = feed
        self._creds = creds
        self.wanted: set[str] = set()
        self.subscribed: set[str] = set()
        self._interest: dict[str, float] = {}
        self._lock = threading.Lock()
        self._ws: WebSocket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.state = {"connected": False, "authenticated": False, "messages": 0, "last_message_at": None, "last_error": None, "reconnects": 0}

    INTEREST_SECONDS = 60.0

    def want(self, symbols: set[str]) -> None:
        """Register interest; symbols stay subscribed for a minute after the last request."""
        limit = FEED_SYMBOL_LIMIT.get(self.feed, 30)
        now = time.monotonic()
        with self._lock:
            for symbol in symbols:
                self._interest[symbol] = now
            self._interest = {s: t for s, t in self._interest.items() if now - t <= self.INTEREST_SECONDS}
            recent = sorted(self._interest, key=lambda s: (-self._interest[s], s))[:limit]
            changed = set(recent) != self.wanted
            self.wanted = set(recent)
        if not changed and self._thread is not None and self._thread.is_alive():
            return
        self._sync()
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="alpaca-stream", daemon=True)
            self._thread.start()

    def stop(self, join_timeout: float = 5.0) -> None:
        self._stop.set()
        if self._ws:
            self._ws.close()
        if self._thread is not None:
            self._thread.join(join_timeout)

    def _sync(self) -> None:
        ws = self._ws
        if not ws or not self.state["authenticated"]:
            return
        with self._lock:
            add, remove = self.wanted - self.subscribed, self.subscribed - self.wanted
            self.subscribed = set(self.wanted)
        try:
            if add:
                ws.send_text(json.dumps({"action": "subscribe", "trades": sorted(add), "quotes": sorted(add)}))
            if remove:
                ws.send_text(json.dumps({"action": "unsubscribe", "trades": sorted(remove), "quotes": sorted(remove)}))
        except (OSError, WebSocketError) as exc:
            self.state["last_error"] = f"subscribe failed: {type(exc).__name__}"

    def handle(self, raw: str) -> None:
        try:
            messages = json.loads(raw)
        except ValueError:
            return
        for message in messages if isinstance(messages, list) else [messages]:
            kind = message.get("T")
            if kind == "t":
                self.book.on_trade(message["S"], float(message["p"]), float(message.get("s") or 0), message["t"])
            elif kind == "q":
                self.book.on_quote(message["S"], float(message.get("bp") or 0), float(message.get("ap") or 0), message["t"])
            elif kind == "success" and message.get("msg") == "authenticated":
                self.state["authenticated"] = True
            elif kind == "error":
                self.state["last_error"] = f"{message.get('code')}: {message.get('msg')}"
        self.state["messages"] += 1
        self.state["last_message_at"] = iso_utc(utc_now())

    def _run(self) -> None:
        delay = 1.0
        while not self._stop.is_set():
            try:
                ws = WebSocket(STREAM_URL.format(feed=self.feed), timeout=15).connect()
                ws.sock.settimeout(None)  # blocking reads keep frames intact; stop() closes the socket
                self._ws = ws
                self.state.update(connected=True, authenticated=False)
                ws.send_text(json.dumps({"action": "auth", "key": self._creds[0], "secret": self._creds[1]}))
                with self._lock:
                    self.subscribed = set()
                while not self._stop.is_set():
                    raw = ws.recv()
                    if raw is None:
                        break
                    was_authenticated = self.state["authenticated"]
                    self.handle(raw)
                    if self.state["authenticated"] and not was_authenticated:
                        delay = 1.0
                        self._sync()
            except (OSError, WebSocketError, ValueError, KeyError) as exc:
                self.state["last_error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
            finally:
                self.state.update(connected=False, authenticated=False)
                if self._ws:
                    self._ws.close()
                self._ws = None
            if self._stop.wait(delay):
                break
            self.state["reconnects"] += 1
            delay = min(delay * 2, 30.0)


class AlpacaProvider:
    provider_id = "alpaca"

    def __init__(self, timeout: float = 8.0):
        self.creds = credentials()
        self.feed = (os.environ.get("ALPACA_DATA_FEED") or os.environ.get("ALPACA_FEED") or "iex").strip().lower()
        self.available = self.creds is not None
        self.timeout = timeout
        self.book = LiveBook()
        self.stream = AlpacaStream(self.book, self.feed, self.creds) if self.creds else None

    def _get(self, path: str, params: dict) -> dict:
        if not self.creds:
            raise ProviderError("alpaca_not_configured")
        request = Request(f"{DATA_URL}{path}?{urlencode(params)}", headers={
            "APCA-API-KEY-ID": self.creds[0], "APCA-API-SECRET-KEY": self.creds[1], "Accept": "application/json",
        })
        try:
            with urlopen(request, timeout=self.timeout) as response:
                return json.load(response)
        except HTTPError as exc:
            raise ProviderError("rate_limited" if exc.code == 429 else f"alpaca_http_{exc.code}") from exc
        except (URLError, TimeoutError, ValueError) as exc:
            raise ProviderError(f"provider_unavailable:alpaca:{type(exc).__name__}") from exc

    def raw_bars(self, symbol: str, timeframe: str, end: datetime) -> list[Bar]:
        params = {"timeframe": REST_TIMEFRAME[timeframe], "start": iso_utc(end - timedelta(days=LOOKBACK_DAYS[timeframe])),
                  "end": iso_utc(end), "limit": 10000, "adjustment": "split", "feed": self.feed, "sort": "asc"}
        bars: list[Bar] = []
        token = None
        for _ in range(5):
            payload = self._get(f"/stocks/{quote(symbol)}/bars", {**params, **({"page_token": token} if token else {})})
            for row in payload.get("bars") or []:
                o, h, l, c = float(row["o"]), float(row["h"]), float(row["l"]), float(row["c"])
                bars.append(Bar(iso_utc(parse_rfc3339(row["t"])), o, max(h, o, c), min(l, o, c), c, float(row.get("v") or 0), False))
            token = payload.get("next_page_token")
            if not token:
                break
        return bars

    def fetch_bars(self, symbol: str, timeframe: str, as_of: str, required: int, cancel_event=None) -> list[Bar]:
        cutoff = parse_utc(as_of)
        bars = [bar for bar in self.raw_bars(symbol, timeframe, min(cutoff, utc_now())) if not bar_is_partial(parse_utc(bar.timestamp), timeframe, cutoff)]
        if len(bars) < required:
            raise ProviderError(f"insufficient_history:{len(bars)}/{required}")
        validate_bars(bars, as_of)
        return bars[-max(required + 20, 400):]

    def snapshots(self, symbols: list[str]) -> list[dict]:
        rows = []
        for start in range(0, len(symbols), 500):
            payload = self._get("/stocks/snapshots", {"symbols": ",".join(symbols[start:start + 500]), "feed": self.feed})
            for symbol, snap in payload.items():
                trade = (snap or {}).get("latestTrade") or {}
                daily = (snap or {}).get("dailyBar") or {}
                previous = (snap or {}).get("prevDailyBar") or {}
                price = trade.get("p") or daily.get("c")
                if not price:
                    continue
                rows.append({
                    "symbol": symbol, "price": float(price),
                    "change_percent": (float(price) / float(previous["c"]) - 1.0) if previous.get("c") else None,
                    # Missing is not zero: the snapshot endpoint carries today's volume but
                    # no trailing average at all, and publishing 0.0 made every
                    # Alpaca-sourced row look like a verified zero-average-volume symbol to
                    # the prefilter and to relative-volume scoring. Absent stays absent.
                    "volume": float(daily["v"]) if daily.get("v") is not None else None,
                    "avg_volume": None,
                    "last_trade_at": iso_utc(parse_rfc3339(trade["t"])) if trade.get("t") else None,
                    "quote_source": f"alpaca_{self.feed}", "quote_fetched_at": iso_utc(utc_now()),
                })
        return rows

    def fetch_quotes(self, symbols: list[str], cancel_event=None, progress=None) -> tuple[list[dict], list[dict]]:
        try:
            rows = self.snapshots(symbols)
        except ProviderError as exc:
            return [], [{"symbol": "*", "code": "batch_quote_unavailable", "message": str(exc)[:200]}]
        if progress:
            progress(len(symbols), len(symbols))
        found = {row["symbol"] for row in rows}
        return rows, [{"symbol": s, "code": "quote_missing", "message": "No Alpaca snapshot"} for s in symbols if s not in found]

    def live_overlay(self, symbol: str, timeframe: str, bars: list[Bar], now: datetime) -> tuple[list[Bar], dict]:
        """Append or replace the forming bar from the live trade feed."""
        trade = self.book.trades.get(symbol)
        forming = self.book.forming_bar(symbol, timeframe, now) if timeframe != "1d" else None
        if forming and forming.is_partial_bar:
            if bars and bars[-1].timestamp == forming.timestamp:
                bars = bars[:-1]
            if not bars or bars[-1].timestamp < forming.timestamp:
                bars = [*bars, forming]
        return bars, {"last_price": trade["price"] if trade else (bars[-1].close if bars else None), "last_trade_at": trade["at"] if trade else None}

    def status(self) -> dict:
        return {
            "configured": self.available,
            "feed": self.feed,
            "stream": dict(self.stream.state) if self.stream else None,
            "subscribed": len(self.stream.subscribed) if self.stream else 0,
            "symbol_limit": FEED_SYMBOL_LIMIT.get(self.feed),
            "symbol_limit_kind": FEED_SYMBOL_LIMIT_KIND.get(self.feed),
            "credentials_source": credentials_source(),
        }
