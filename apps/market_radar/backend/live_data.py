"""Live, display-oriented market data.

Scan decisions keep using completed bars only. This module feeds the chart and
the grid's live price column, where the currently forming bar is shown but is
always flagged ``is_partial_bar`` and never evaluated by a setup.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from http.cookiejar import CookieJar
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import HTTPCookieProcessor, Request, build_opener, urlopen

from .market_calendar import NY, TIMEFRAME_SECONDS, bar_is_partial, freshness_state, market_session, session_bounds
from .schemas import Bar, iso_utc, parse_utc, utc_now

UTC = timezone.utc
BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36",
    "Accept": "application/json,text/plain,*/*",
    "Accept-Language": "en-US,en;q=0.8",
}
NASDAQ_SCREENER_URL = "https://api.nasdaq.com/api/screener/stocks?tableonly=true&limit=25&offset=0&download=true"
LIVE_RANGE = {"5m": ("5m", "5d"), "15m": ("15m", "1mo"), "1h": ("60m", "6mo"), "1d": ("1d", "2y")}


class LiveDataError(RuntimeError):
    pass


class TtlMemo:
    """Tiny thread-safe in-memory cache with a per-entry TTL."""

    def __init__(self, max_entries: int = 512):
        self._data: dict[str, tuple[float, Any]] = {}
        self._lock = threading.Lock()
        self.max_entries = max_entries

    def get(self, key: str, max_age: float | None = None) -> Any | None:
        with self._lock:
            item = self._data.get(key)
            now = time.monotonic()
            if not item or item[0] < now or (max_age is not None and now - item[2] > max_age):
                return None
            return item[1]

    def set(self, key: str, value: Any, ttl: float) -> None:
        with self._lock:
            if len(self._data) >= self.max_entries:
                now = time.monotonic()
                for stale in [k for k, (expiry, _, _) in self._data.items() if expiry < now] or list(self._data)[: self.max_entries // 4]:
                    self._data.pop(stale, None)
            now = time.monotonic()
            self._data[key] = (now + ttl, value, now)


class YahooSession:
    """Cookie + crumb session required by Yahoo's v7 quote endpoint since 2024."""

    def __init__(self, timeout: float):
        self.timeout = timeout
        self._opener = build_opener(HTTPCookieProcessor(CookieJar()))
        self._crumb: str | None = None
        self._crumb_at = 0.0
        self._lock = threading.Lock()

    def _open(self, url: str):
        return self._opener.open(Request(url, headers=BROWSER_HEADERS), timeout=self.timeout)

    def crumb(self, refresh: bool = False) -> str:
        with self._lock:
            if self._crumb and not refresh and time.monotonic() - self._crumb_at < 3600:
                return self._crumb
            try:
                self._open("https://fc.yahoo.com")
            except HTTPError:
                pass  # fc.yahoo.com answers 404 but still sets the session cookie
            except URLError as exc:
                raise LiveDataError(f"yahoo_session_unavailable:{exc}") from exc
            try:
                value = self._open("https://query1.finance.yahoo.com/v1/test/getcrumb").read().decode("utf-8").strip()
            except (HTTPError, URLError, TimeoutError) as exc:
                raise LiveDataError(f"yahoo_crumb_unavailable:{exc}") from exc
            if not value or len(value) > 64 or "<" in value:
                raise LiveDataError("yahoo_crumb_invalid")
            self._crumb, self._crumb_at = value, time.monotonic()
            return value

    def get_json(self, url: str) -> dict:
        for attempt in range(2):
            crumb = self.crumb(refresh=attempt > 0)
            joiner = "&" if "?" in url else "?"
            try:
                with self._open(f"{url}{joiner}crumb={quote(crumb)}") as response:
                    return json.load(response)
            except HTTPError as exc:
                if exc.code in {401, 403} and attempt == 0:
                    continue
                raise LiveDataError(f"yahoo_http_{exc.code}") from exc
            except (URLError, TimeoutError, ValueError) as exc:
                raise LiveDataError(f"yahoo_unavailable:{type(exc).__name__}") from exc
        raise LiveDataError("yahoo_unauthorized")


def _number(text: Any) -> float | None:
    if text in (None, "", "NA", "N/A"):
        return None
    try:
        return float(str(text).replace("$", "").replace(",", "").replace("%", "").strip())
    except ValueError:
        return None


class NasdaqSnapshot:
    """Whole-market delayed snapshot (price, change, volume, sector) in a single request."""

    def __init__(self, timeout: float = 20.0, ttl: float = 60.0):
        self.timeout = timeout
        self.ttl = ttl
        self._memo = TtlMemo(4)

    def rows(self) -> dict[str, dict]:
        cached = self._memo.get("all")
        if cached is not None:
            return cached
        headers = {**BROWSER_HEADERS, "Origin": "https://www.nasdaq.com", "Referer": "https://www.nasdaq.com/"}
        try:
            with urlopen(Request(NASDAQ_SCREENER_URL, headers=headers), timeout=self.timeout) as response:
                payload = json.load(response)
        except (HTTPError, URLError, TimeoutError, ValueError) as exc:
            raise LiveDataError(f"nasdaq_snapshot_unavailable:{type(exc).__name__}") from exc
        fetched = iso_utc(utc_now())
        out = {}
        for raw in ((payload.get("data") or {}).get("rows") or []):
            symbol = str(raw.get("symbol") or "").strip().upper().replace("/", ".")
            price = _number(raw.get("lastsale"))
            if not symbol or price is None or price <= 0:
                continue
            change = _number(raw.get("pctchange"))
            volume = _number(raw.get("volume")) or 0.0
            out[symbol] = {
                "symbol": symbol,
                "price": price,
                "change_percent": None if change is None else change / 100.0,
                "volume": volume,
                # Missing is not zero and unknown is not EQUITY: the Nasdaq screener feed
                # does not supply a trailing average-volume figure or a classified security
                # type at all -- inventing 0.0/"EQUITY" here previously made every
                # Nasdaq-sourced row look like a verified, zero-volume, confirmed-equity
                # symbol to every downstream filter and coverage metric. Leave both absent;
                # SymbolMaster/classification_coverage already treat None correctly.
                "avg_volume": None,
                "dollar_volume": price * volume,
                # Missing is not zero, same as avg_volume/quote_type above: a screener row
                # without a marketCap must not be published as a zero-capitalisation company.
                "market_cap": _number(raw.get("marketCap")),
                "sector": raw.get("sector") or None,
                "industry": raw.get("industry") or None,
                "quote_type": None,
                "exchange": None,
                "market_state": None,
                "quote_source": "nasdaq_screener_delayed",
                "quote_fetched_at": fetched,
            }
        if not out:
            raise LiveDataError("nasdaq_snapshot_empty")
        self._memo.set("all", out, self.ttl)
        return out


def parse_live_chart(payload: dict, timeframe: str, now: datetime) -> dict:
    """Parse a Yahoo v8 chart payload keeping the forming bar, flagged as partial.

    Observed, reproducible Yahoo quirk (confirmed by direct queries against the live
    endpoint, not assumed): the most recent daily bar can carry a null `close` for
    HOURS after the session has actually closed, while `open`/`high`/`low`/`volume`
    for that same bar are already populated. The previous version of this function
    required all four OHLC fields to be non-null and silently dropped the entire bar
    otherwise -- which meant the whole trading day vanished from the 1D chart even
    though the exchange session was long over, producing exactly the "1D looks a day
    behind 5m" symptom. `meta.regularMarketPrice` (the live/last trade price Yahoo
    already exposes) is used as a stand-in close so the day is not erased outright,
    and the bar is explicitly flagged partial/provisional rather than presented as a
    normal, finalized close -- see `provisional_close_bars` in the return value.
    """
    try:
        result = payload["chart"]["result"][0]
    except (KeyError, IndexError, TypeError) as exc:
        raise LiveDataError("chart_payload_invalid") from exc
    meta = result.get("meta") or {}
    timestamps = result.get("timestamp") or []
    quote_data = ((result.get("indicators") or {}).get("quote") or [{}])[0]
    bars: list[Bar] = []
    bar_epochs: list[int] = []
    provisional_close_bars: list[str] = []
    for index, epoch in enumerate(timestamps):
        open_, high, low, close, volume = [(quote_data.get(key) or [None] * len(timestamps))[index] for key in ("open", "high", "low", "close", "volume")]
        if open_ is None or high is None or low is None:
            continue  # genuinely unusable row -- nothing to build a bar from
        close_is_provisional = False
        if close is None:
            close = meta.get("regularMarketPrice")
            if close is None:
                continue  # no live price either; still nothing usable
            close_is_provisional = True
        dt = datetime.fromtimestamp(epoch, UTC)
        if dt > now:
            continue
        open_, high, low, close = float(open_), float(high), float(low), float(close)
        volume = float(volume or 0.0)
        high, low = max(high, open_, close), min(low, open_, close)
        bounds = session_bounds(dt.astimezone(NY).date()) if timeframe != "1d" else None
        at_or_after_close = bool(bounds) and dt >= bounds[1]
        is_partial = bar_is_partial(dt, timeframe, now) or close_is_provisional
        if bars and (epoch - bar_epochs[-1] < TIMEFRAME_SECONDS[timeframe] or at_or_after_close):
            # Yahoo appends the latest trade as an off-grid tick; fold it into the forming bar.
            last = bars[-1]
            bars[-1] = Bar(last.timestamp, last.open, max(last.high, high), min(last.low, low), close, last.volume + volume, last.is_partial_bar)
            continue
        if at_or_after_close or (bars and epoch <= bar_epochs[-1]):
            continue
        bars.append(Bar(iso_utc(dt), open_, high, low, close, volume, is_partial))
        bar_epochs.append(epoch)
        if close_is_provisional:
            provisional_close_bars.append(iso_utc(dt))
    market_time = meta.get("regularMarketTime")
    return {
        "bars": bars,
        "last_price": meta.get("regularMarketPrice"),
        "previous_close": meta.get("chartPreviousClose") or meta.get("previousClose"),
        "last_trade_at": iso_utc(datetime.fromtimestamp(market_time, UTC)) if market_time else None,
        "exchange_timezone": meta.get("exchangeTimezoneName"),
        "currency": meta.get("currency"),
        "provisional_close_bars": provisional_close_bars,
    }


class LiveService:
    def __init__(self, providers: dict, force_demo: bool, timeout: float = 6.0):
        self.providers = providers
        self.force_demo = force_demo
        self.timeout = timeout
        yahoo = providers.get("yahoo")
        self.yahoo_session = getattr(yahoo, "session", None) or YahooSession(timeout)
        self.nasdaq = getattr(yahoo, "snapshot", None) or NasdaqSnapshot()
        self._memo = TtlMemo()

    # -- charts ---------------------------------------------------------
    def broker(self):
        broker = self.providers.get("alpaca")
        return broker if broker is not None and getattr(broker, "available", False) and not self.force_demo else None

    def chart(self, symbol: str, timeframe: str, provider: str, limit: int, ttl: float | None = None) -> dict:
        now = utc_now()
        provider = "demo" if self.force_demo else provider
        broker = self.broker()
        if provider == "alpaca" or (provider == "auto" and broker is not None):
            if broker is None:
                raise LiveDataError("alpaca_not_configured")
            key = f"alpaca:{symbol}:{timeframe}"
            history = self._memo.get(key, max_age=ttl if ttl is not None else 15.0)
            if history is None:
                try:
                    history = broker.raw_bars(symbol, timeframe, now)
                except Exception as exc:
                    raise LiveDataError(str(exc)) from exc
                history = [Bar(b.timestamp, b.open, b.high, b.low, b.close, b.volume, bar_is_partial(parse_utc(b.timestamp), timeframe, now)) for b in history]
                self._memo.set(key, history, 60.0 if timeframe == "1d" else 15.0)
            if timeframe != "1d" and broker.stream:
                broker.stream.want({symbol})
            bars, extra = broker.live_overlay(symbol, timeframe, list(history), now)
            used = "alpaca"
            live = bool(broker.stream and broker.stream.state["authenticated"])
            freshness = f"alpaca_{broker.feed}_{'streaming' if live else 'rest'}"
        elif provider in {"auto", "yahoo"}:
            key = f"chart:{symbol}:{timeframe}"
            parsed = self._memo.get(key, max_age=ttl)
            if parsed is None:
                interval, range_ = LIVE_RANGE[timeframe]
                params = urlencode({"interval": interval, "range": range_, "includePrePost": "false", "events": "div,splits"})
                url = f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(symbol.replace('.', '-'))}?{params}"
                try:
                    with urlopen(Request(url, headers=BROWSER_HEADERS), timeout=self.timeout) as response:
                        parsed = parse_live_chart(json.load(response), timeframe, now)
                except (HTTPError, URLError, TimeoutError, ValueError) as exc:
                    raise LiveDataError(f"yahoo_chart_unavailable:{type(exc).__name__}") from exc
                self._memo.set(key, parsed, ttl if ttl is not None else (10.0 if timeframe != "1d" else 30.0))
                yahoo = self.providers.get("yahoo")
                if yahoo is not None and hasattr(yahoo, "_record"):
                    yahoo._record("bars", True)
            bars = parsed["bars"]
            used = "yahoo"
            extra = {k: v for k, v in parsed.items() if k != "bars"}
            freshness = "live_delayed_up_to_15m"
        else:
            source = self.providers.get(provider)
            if source is None:
                raise LiveDataError("unknown_provider")
            bars = source.fetch_bars(symbol, timeframe, iso_utc(now), 30)
            used = provider
            extra = {"last_price": bars[-1].close if bars else None, "last_trade_at": bars[-1].timestamp if bars else None}
            freshness = "fixture" if provider == "demo" else "snapshot"
        bars = bars[-limit:]
        completed = [bar for bar in bars if not bar.is_partial_bar]
        has_partial = bool(bars and bars[-1].is_partial_bar)
        # `freshness` above (e.g. "alpaca_iex_streaming", "live_delayed_up_to_15m") only
        # ever described the PROVIDER/FEED/MODE -- it never reflected whether the bars
        # returned are actually current relative to the calendar, which is exactly why a
        # 1D chart correctly showing yesterday's close during today's session looked
        # indistinguishable from genuine staleness. `freshness_state` is the real,
        # computed answer, reusing the same data_lag() the scanner already trusts for
        # staleness exclusion (see backend/market_calendar.py::freshness_state).
        latest_completed_start = parse_utc(completed[-1].timestamp) if completed else None
        state = freshness_state(latest_completed_start, timeframe, now, has_partial_bar=has_partial)
        state = {**state, "expected_bar_end": iso_utc(state["expected_bar_end"]) if state["expected_bar_end"] else None,
                 "latest_bar_end": iso_utc(state["latest_bar_end"]) if state["latest_bar_end"] else None}
        return {
            "schema_version": "1.2.0",
            "symbol": symbol,
            "timeframe": timeframe,
            "provider": used,
            "fetched_at": iso_utc(now),
            "market_session": market_session(now),
            "freshness": freshness,
            "freshness_state": state,
            "partial_bar_policy": "displayed_flagged_never_evaluated",
            "last_completed_ts": completed[-1].timestamp if completed else None,
            "has_partial_bar": has_partial,
            "bars": [bar.to_dict() for bar in bars],
            **extra,
        }

    # -- quotes ---------------------------------------------------------
    def yahoo_quotes(self, symbols: list[str]) -> list[dict]:
        params = urlencode({"symbols": ",".join(s.replace(".", "-") for s in symbols), "formatted": "false", "lang": "en-US", "region": "US"})
        payload = self.yahoo_session.get_json(f"https://query1.finance.yahoo.com/v7/finance/quote?{params}")
        fetched = iso_utc(utc_now())
        rows = []
        for raw in (payload.get("quoteResponse") or {}).get("result") or []:
            price = raw.get("regularMarketPrice")
            if price is None:
                continue
            market_time = raw.get("regularMarketTime")
            rows.append({
                "symbol": str(raw.get("symbol", "")).upper().replace("-", "."),
                "price": float(price),
                "change_percent": None if raw.get("regularMarketChangePercent") is None else float(raw["regularMarketChangePercent"]) / 100.0,
                # Missing is not zero, and this path feeds the live grid's RVOL: an absent
                # trailing average (measured at ~9% of real symbols) must not read as a
                # verified zero. Same rule as the batch quote path.
                "volume": None if raw.get("regularMarketVolume") is None else float(raw["regularMarketVolume"]),
                "avg_volume": next((float(raw[key]) for key in ("averageDailyVolume3Month", "averageDailyVolume10Day")
                                    if raw.get(key) is not None), None),
                "market_state": raw.get("marketState"),
                "last_trade_at": iso_utc(datetime.fromtimestamp(market_time, UTC)) if market_time else None,
                "quote_source": "yahoo_quote",
                "quote_fetched_at": fetched,
            })
        return rows

    def quotes(self, symbols: list[str], ttl: float = 10.0) -> dict:
        symbols = list(dict.fromkeys(s.strip().upper() for s in symbols if s.strip()))[:200]
        now = iso_utc(utc_now())
        if self.force_demo:
            demo = self.providers["demo"].data.get("quotes") or []
            by_symbol = {row.get("symbol"): row for row in demo} if isinstance(demo, list) else demo
            rows = [{**by_symbol[s], "symbol": s, "quote_source": "demo_fixture", "quote_fetched_at": now} for s in symbols if s in by_symbol]
            return {"fetched_at": now, "source": "demo_fixture", "rows": rows, "errors": []}
        errors: list[str] = []
        rows: list[dict] = []
        broker = self.broker()
        if broker is not None:
            return self._broker_quotes(broker, symbols, ttl, now)
        key = "quotes:" + ",".join(sorted(symbols))
        cached = self._memo.get(key, max_age=ttl)
        if cached is not None:
            return cached
        try:
            for start in range(0, len(symbols), 50):
                rows.extend(self.yahoo_quotes(symbols[start:start + 50]))
            source = "yahoo_quote"
        except LiveDataError as exc:
            errors.append(str(exc))
            try:
                snapshot = self.nasdaq.rows()
                rows = [snapshot[s] for s in symbols if s in snapshot]
                source = "nasdaq_screener_delayed"
            except LiveDataError as fallback:
                errors.append(str(fallback))
                source = "unavailable"
        payload = {"fetched_at": now, "source": source, "rows": rows, "errors": errors}
        self._memo.set(key, payload, ttl)
        return payload

    def _broker_quotes(self, broker, symbols: list[str], ttl: float, now: str) -> dict:
        """REST snapshots at most every ``ttl`` seconds, overlaid with live trades from the stream."""
        key = "alpaca-quotes:" + ",".join(sorted(symbols))
        payload = self._memo.get(key, max_age=max(ttl, 5.0))
        errors: list[str] = []
        if payload is None:
            try:
                payload = {row["symbol"]: row for row in broker.snapshots(symbols)}
            except Exception as exc:
                payload = {}
                errors.append(str(exc)[:160])
            self._memo.set(key, payload, 60.0)
        if broker.stream:
            broker.stream.want(set(symbols))
        rows = []
        for symbol in symbols:
            row = dict(payload.get(symbol) or {})
            trade = broker.book.trades.get(symbol)
            if trade and (not row.get("last_trade_at") or trade["at"] >= row["last_trade_at"]):
                if row.get("price") and row.get("change_percent") is not None:
                    previous = row["price"] / (1.0 + row["change_percent"])
                    row["change_percent"] = trade["price"] / previous - 1.0
                row.update(symbol=symbol, price=trade["price"], last_trade_at=trade["at"], quote_source=f"alpaca_{broker.feed}_stream")
            quote_ = broker.book.quotes.get(symbol)
            if quote_:
                row.update(bid=quote_["bid"], ask=quote_["ask"])
            if row.get("price"):
                rows.append(row)
        return {"fetched_at": now, "source": f"alpaca_{broker.feed}", "rows": rows, "errors": errors}

