from __future__ import annotations

import csv
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from .cache import FileCache
from .live_data import LiveDataError, NasdaqSnapshot, YahooSession
from .market_calendar import bar_is_partial, data_lag, expected_latest_bar_end, market_session
from .schemas import Bar, iso_utc, parse_utc, utc_now, validate_bars

UTC = timezone.utc


class ProviderError(RuntimeError):
    pass


class InsufficientHistory(ProviderError):
    """The provider answered, but the symbol has fewer bars than the setup needs."""


def provider_level_failure(message: str) -> bool:
    """True for failures that say the PROVIDER is struggling (throttling, 5xx, network,
    timeouts) -- the only ones a circuit breaker should count. A 404 or an empty chart for
    one delisted ticker says nothing about the next symbol."""
    text = message.lower()
    return any(token in text for token in ("http error 429", "http error 5", "urlerror", "timeouterror", "timed out", "connection"))


class RateLimiter:
    def __init__(self, per_minute: int):
        self.interval = 60.0 / max(1, int(per_minute))
        self.lock = threading.Lock()
        self.next_allowed = 0.0

    def wait(self, cancel_event=None):
        with self.lock:
            delay = self.next_allowed - time.monotonic()
            if delay > 0:
                if cancel_event and cancel_event.wait(delay):
                    raise ProviderError("cancelled")
                if not cancel_event:
                    time.sleep(delay)
            self.next_allowed = max(time.monotonic(), self.next_allowed) + self.interval


class DemoProvider:
    provider_id = "demo"

    def __init__(self, fixture_path: Path):
        self.data = json.loads(fixture_path.read_text(encoding="utf-8"))

    def fetch_bars(self, symbol: str, timeframe: str, as_of: str, required: int, cancel_event=None) -> list[Bar]:
        key = f"{symbol}:{timeframe}"
        rows = self.data.get("bars", {}).get(key)
        if not rows:
            raise ProviderError(f"demo fixture missing {key}")
        cutoff = parse_utc(as_of)
        bars = [Bar(**row) for row in rows if parse_utc(row["timestamp"]) <= cutoff]
        bars = [Bar(**{**bar.to_dict(), "is_partial_bar": bar_is_partial(parse_utc(bar.timestamp), timeframe, cutoff)}) for bar in bars]
        complete = [bar for bar in bars if not bar.is_partial_bar]
        if len(complete) < required:
            raise ProviderError(f"insufficient_history:{len(complete)}/{required}")
        validate_bars(complete, as_of)
        return complete[-max(required + 20, 320):]

    def fetch_quotes(self, symbols: list[str], cancel_event=None, progress=None) -> tuple[list[dict], list[dict]]:
        quotes = self.data.get("quotes", {})
        out = []
        for index, symbol in enumerate(symbols):
            if cancel_event and cancel_event.is_set():
                break
            row = quotes.get(symbol)
            if row:
                out.append(dict(row))
            if progress:
                progress(index + 1, len(symbols))
        return out, []


class LocalBarsProvider:
    provider_id = "local"

    def __init__(self, root: str | Path | None):
        self.root = Path(root).expanduser().resolve() if root else None

    @property
    def available(self) -> bool:
        return bool(self.root and self.root.is_dir())

    @property
    def quote_snapshot_path(self) -> Path | None:
        if not self.root:
            return None
        return next((path for path in (
            self.root / "quotes.json",
            self.root / "market_snapshot.json",
            self.root / "snapshot.json",
        ) if path.is_file()), None)

    @property
    def has_quote_snapshot(self) -> bool:
        return self.quote_snapshot_path is not None

    def _candidates(self, symbol: str, timeframe: str) -> list[Path]:
        if not self.root:
            return []
        safe = symbol.replace(".", "-")
        return [
            self.root / safe / f"{timeframe}.json",
            self.root / safe / f"{timeframe}.csv",
            self.root / f"{safe}_{timeframe}.json",
            self.root / f"{safe}_{timeframe}.csv",
            self.root / timeframe / f"{safe}.json",
            self.root / timeframe / f"{safe}.csv",
        ]

    def filter_available(self, symbols: list[str], timeframe: str) -> list[str]:
        """Return catalog symbols with a local file for the requested timeframe.

        This performs bounded filesystem checks before a scan, avoiding thousands of
        failed worker jobs when a local dataset covers only part of the catalog.
        """
        if not self.available:
            return []
        return [symbol for symbol in symbols if any(path.is_file() for path in self._candidates(symbol, timeframe))]

    def _read_json(self, path: Path) -> list[Bar]:
        payload = json.loads(path.read_text(encoding="utf-8"))
        rows = payload.get("bars", payload) if isinstance(payload, dict) else payload
        if not isinstance(rows, list):
            raise ProviderError("local JSON bars must be an array or an object with bars")
        return [Bar(**row) for row in rows]

    def _read_csv(self, path: Path) -> list[Bar]:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            normalized = {name.lower(): name for name in (reader.fieldnames or [])}
            timestamp_field = normalized.get("timestamp") or normalized.get("datetime") or normalized.get("date")
            if not timestamp_field:
                raise ProviderError("local CSV requires timestamp/date/datetime")
            bars = []
            for row in reader:
                ts = row[timestamp_field].strip()
                if ts.endswith("+00:00"):
                    ts = ts[:-6] + "Z"
                elif len(ts) == 10:
                    ts += "T00:00:00Z"
                bars.append(Bar(
                    ts,
                    float(row[normalized["open"]]),
                    float(row[normalized["high"]]),
                    float(row[normalized["low"]]),
                    float(row[normalized["close"]]),
                    float(row[normalized["volume"]]),
                    str(row.get(normalized.get("is_partial_bar", ""), "false")).lower() in {"1", "true", "yes"},
                ))
        return bars

    def fetch_quotes(self, symbols: list[str], cancel_event=None, progress=None) -> tuple[list[dict], list[dict]]:
        path = self.quote_snapshot_path
        if not path:
            return [], [{"symbol": "*", "code": "local_quote_snapshot_missing", "message": "Local two-stage mode requires quotes.json, market_snapshot.json, or snapshot.json"}]
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            raw = payload.get("quotes", payload) if isinstance(payload, dict) else payload
            if isinstance(raw, dict):
                rows = []
                for symbol, value in raw.items():
                    if isinstance(value, dict):
                        rows.append({"symbol": str(symbol).upper(), **value})
            elif isinstance(raw, list):
                rows = [dict(value) for value in raw if isinstance(value, dict)]
            else:
                raise ProviderError("local quote snapshot must be a list or object")
            requested = set(symbols)
            out = []
            for index, row in enumerate(rows):
                if cancel_event and cancel_event.is_set():
                    break
                symbol = str(row.get("symbol") or "").upper().replace("-", ".")
                if symbol not in requested:
                    continue
                # A snapshot row with no usable price is not a $0.00 security: skip it and
                # let it be counted as a symbol the provider could not supply.
                raw_price = row.get("price") if row.get("price") is not None else row.get("close")
                if raw_price is None:
                    continue
                price = float(raw_price)
                raw_volume = row.get("volume")
                volume = None if raw_volume is None else float(raw_volume)
                # Missing is not zero and unknown is not EQUITY: a local snapshot file that
                # simply doesn't carry avg_volume/quote_type for a row must not have this
                # provider invent a value on its behalf (see backend/data_contracts.py's
                # SymbolMaster, which already treats a genuinely-None quote_type as
                # "unclassified" rather than assuming equity).
                avg_volume_raw = row.get("avg_volume", row.get("average_volume"))
                avg_volume = float(avg_volume_raw) if avg_volume_raw is not None else None
                quote_type_raw = row.get("quote_type")
                normalized = {
                    **row,
                    "symbol": symbol,
                    "price": price,
                    "change_percent": next((float(row[key]) for key in ("change_percent", "change")
                                            if row.get(key) is not None), None),
                    "volume": volume,
                    "avg_volume": avg_volume,
                    "dollar_volume": (float(row["dollar_volume"]) if row.get("dollar_volume") is not None
                                      else (None if volume is None else price * volume)),
                    "quote_type": str(quote_type_raw).upper() if quote_type_raw else None,
                }
                out.append(normalized)
                if progress:
                    progress(min(index + 1, len(symbols)), len(symbols))
            missing = len(requested) - len({row["symbol"] for row in out})
            failures = [] if missing == 0 else [{"symbol": "*", "code": "local_quotes_incomplete", "message": f"Local quote snapshot is missing {missing} requested symbols"}]
            out.sort(key=lambda row: row["symbol"])
            return out, failures
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            return [], [{"symbol": "*", "code": "local_quote_snapshot_invalid", "message": str(exc)[:240]}]

    def fetch_bars(self, symbol: str, timeframe: str, as_of: str, required: int, cancel_event=None) -> list[Bar]:
        if not self.available:
            raise ProviderError("local_data_unavailable")
        if cancel_event and cancel_event.is_set():
            raise ProviderError("cancelled")
        path = next((candidate for candidate in self._candidates(symbol, timeframe) if candidate.is_file()), None)
        if not path:
            raise ProviderError("local_symbol_missing")
        bars = self._read_json(path) if path.suffix.lower() == ".json" else self._read_csv(path)
        cutoff = parse_utc(as_of)
        complete = [bar for bar in bars if not bar.is_partial_bar and parse_utc(bar.timestamp) <= cutoff]
        complete.sort(key=lambda bar: bar.timestamp)
        if len(complete) < required:
            raise ProviderError(f"insufficient_history:{len(complete)}/{required}")
        validate_bars(complete, as_of)
        return complete[-max(required + 20, 400):]


class YahooProvider:
    provider_id = "yahoo"
    MAP = {"5m": ("5m", "5d"), "15m": ("15m", "1mo"), "1h": ("60m", "3mo"), "1d": ("1d", "2y")}

    def __init__(self, cache: FileCache, timeout_seconds=6, retries=2, per_minute=120, batch_per_minute=360, batch_workers=8, batch_size=80):
        self.cache = cache
        self.timeout = float(timeout_seconds)
        self.retries = int(retries)
        self.rate = RateLimiter(per_minute)
        self.batch_rate = RateLimiter(batch_per_minute)
        self.batch_workers = max(1, min(int(batch_workers), 16))
        self.batch_size = max(10, min(int(batch_size), 1000))  # Yahoo v7 accepts ~1000 symbols per request
        self._circuit_lock = threading.Lock()
        self._circuit_open_until = 0.0
        self._consecutive_failures = 0
        self.session = YahooSession(self.timeout)
        self.snapshot = NasdaqSnapshot()
        self.health = {"bars": {}, "quotes": {}}

    def _record(self, kind: str, ok: bool, detail: str | None = None) -> None:
        entry = self.health[kind]
        now = iso_utc(utc_now())
        if ok:
            entry.update(last_success_at=now, consecutive_failures=0)
        else:
            entry.update(last_error_at=now, last_error=(detail or "")[:160], consecutive_failures=entry.get("consecutive_failures", 0) + 1)

    def status(self) -> dict:
        return {"provider": "yahoo", "circuit_open": time.monotonic() < self._circuit_open_until, **{kind: dict(value) for kind, value in self.health.items()}}

    @staticmethod
    def _symbol(symbol: str) -> str:
        return symbol.replace(".", "-")

    def _request_json(self, urls: list[str], limiter: RateLimiter, cancel_event=None) -> dict:
        last_error = None
        for url in urls:
            for attempt in range(self.retries + 1):
                if cancel_event and cancel_event.is_set():
                    raise ProviderError("cancelled")
                try:
                    limiter.wait(cancel_event)
                    request = Request(url, headers={
                        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) MarketRadar/2.7",
                        "Accept": "application/json,text/plain,*/*",
                        "Accept-Language": "en-US,en;q=0.8",
                    })
                    with urlopen(request, timeout=self.timeout) as response:
                        return json.load(response)
                except (HTTPError, URLError, TimeoutError, ValueError, KeyError, TypeError) as exc:
                    last_error = exc
                    if attempt < self.retries:
                        delay = 0.25 * (2 ** attempt)
                        if cancel_event and cancel_event.wait(delay):
                            raise ProviderError("cancelled")
                        if not cancel_event:
                            time.sleep(delay)
        raise ProviderError(f"provider_unavailable:{type(last_error).__name__}:{last_error}")

    def fetch_bars(self, symbol: str, timeframe: str, as_of: str, required: int, cancel_event=None) -> list[Bar]:
        with self._circuit_lock:
            if time.monotonic() < self._circuit_open_until:
                raise ProviderError("provider_circuit_open")
        interval, range_ = self.MAP[timeframe]
        cutoff = parse_utc(as_of)
        expected = expected_latest_bar_end(timeframe, min(cutoff, utc_now()))
        # Keyed by the bar the calendar expects, so a cached history expires exactly when a newer bar should exist.
        key = f"yahoo:chart:v2:{symbol}:{timeframe}:{iso_utc(expected)}"
        cached = self.cache.get(key, max_age=7 * 86400)
        if cached:
            bars = [Bar(**row) for row in cached]
            validate_bars(bars, as_of)
            self._record("bars", True)  # a cache hit is still current data (keys expire when a new bar is due)
            return bars
        params = urlencode({"interval": interval, "range": range_, "includePrePost": "false", "events": "div,splits"})
        encoded = quote(self._symbol(symbol))
        try:
            payload = self._request_json([
                f"https://query1.finance.yahoo.com/v8/finance/chart/{encoded}?{params}",
                f"https://query2.finance.yahoo.com/v8/finance/chart/{encoded}?{params}",
            ], self.rate, cancel_event)
            bars = self._parse_chart(payload, timeframe, as_of)
            if len(bars) < required:
                # A young listing is a property of the SYMBOL, not a provider fault: the
                # request succeeded. Counting it toward the breaker opened the circuit on
                # three recent IPOs in a row and failed 45 healthy symbols in one live
                # full-market scan (2026-12-03).
                self._record("bars", True)
                raise InsufficientHistory(f"insufficient_history:{len(bars)}/{required}")
            bars = bars[-max(required + 20, 400):]
            if data_lag(parse_utc(bars[-1].timestamp), timeframe, cutoff)["bars_behind"] == 0:
                self.cache.set(key, [bar.to_dict() for bar in bars])  # a lagging feed is refetched next time
            with self._circuit_lock:
                self._consecutive_failures = 0
                self._circuit_open_until = 0.0
            self._record("bars", True)
            return bars
        except InsufficientHistory:
            raise
        except Exception as exc:
            if str(exc) == "cancelled":
                raise
            self._record("bars", False, str(exc))
            if not provider_level_failure(str(exc)):
                raise
            with self._circuit_lock:
                self._consecutive_failures += 1
                if self._consecutive_failures >= 3:
                    self._circuit_open_until = time.monotonic() + 30.0
            raise

    def _parse_chart(self, payload, timeframe, as_of):
        result = payload["chart"]["result"][0]
        timestamps = result.get("timestamp") or []
        quote_data = result["indicators"]["quote"][0]
        cutoff = parse_utc(as_of)
        bars = []
        for index, epoch in enumerate(timestamps):
            values = [quote_data.get(key, [None] * len(timestamps))[index] for key in ("open", "high", "low", "close", "volume")]
            if any(value is None for value in values):
                continue
            dt = datetime.fromtimestamp(epoch, UTC)
            if dt > cutoff or bar_is_partial(dt, timeframe, cutoff):
                continue
            open_, high, low, close, volume = (float(v) for v in values)
            # Yahoo occasionally ships an open or close a tick outside the bar range; widen the range instead of dropping the history.
            bars.append(Bar(iso_utc(dt), open_, max(high, open_, close), min(low, open_, close), close, volume, False))
        validate_bars(bars, as_of)
        return bars

    def _quote_batch(self, symbols: list[str], cancel_event=None) -> tuple[list[dict], list[dict]]:
        normalized = [self._symbol(symbol) for symbol in symbols]
        key = "yahoo:quotes:" + ",".join(symbols)
        cached = self.cache.get(key, max_age=60 if market_session(utc_now()) == "regular" else 900)
        if cached:
            return cached, []
        params = urlencode({
            "symbols": ",".join(normalized),
            "formatted": "false",
            "lang": "en-US",
            "region": "US",
            "corsDomain": "finance.yahoo.com",
        })
        try:
            self.batch_rate.wait(cancel_event)
            try:
                payload = self.session.get_json(f"https://query1.finance.yahoo.com/v7/finance/quote?{params}")
                self._record("quotes", True)
            except LiveDataError as exc:
                self._record("quotes", False, str(exc))
                return self._snapshot_fallback(symbols, str(exc))
            results = payload.get("quoteResponse", {}).get("result", [])
            rows = []
            requested = {self._symbol(symbol): symbol for symbol in symbols}
            for raw in results:
                yahoo_symbol = str(raw.get("symbol", "")).upper()
                original = requested.get(yahoo_symbol, yahoo_symbol.replace("-", "."))
                price = raw.get("regularMarketPrice")
                volume = raw.get("regularMarketVolume")
                avg_volume = raw.get("averageDailyVolume3Month") or raw.get("averageDailyVolume10Day")
                if price is None:
                    continue
                rows.append({
                    "symbol": original,
                    "price": float(price),
                    # Measured across 600 live symbols these are always present, but an
                    # absent value must still read as unknown rather than as "unchanged"
                    # or "no volume" -- those are claims, and a fabricated 0.0% change
                    # would rank as a real flat quote in every gainers/losers list.
                    "change_percent": None if raw.get("regularMarketChangePercent") is None else float(raw["regularMarketChangePercent"]) / 100.0,
                    "volume": None if volume is None else float(volume),
                    # Missing is not zero: when Yahoo supplies neither trailing-average field,
                    # leave avg_volume absent rather than implying zero trading activity.
                    "avg_volume": float(avg_volume) if avg_volume is not None else None,
                    # Unknown volume makes dollar volume unknown, not zero: a fabricated
                    # 0 would be silently rejected by a min_dollar_volume floor as if it
                    # had been measured and found too small.
                    "dollar_volume": None if volume is None else float(price) * float(volume),
                    # Missing is not zero: Yahoo genuinely omits marketCap for ETFs (verified
                    # live against SPY/XLK), and a fabricated 0.0 makes an ETF look like a
                    # real zero-capitalisation company to every downstream weighting and
                    # filter. Same discipline as avg_volume/quote_type above.
                    "market_cap": float(raw["marketCap"]) if raw.get("marketCap") is not None else None,
                    # Free fields: the same v7 quote response already carries the session's
                    # OHLC and the prior close, so the full-market sweep can populate
                    # session/level features for every symbol at zero extra network cost
                    # (previously fetched and thrown away -- only detail-scanned candidates
                    # with bars had them).
                    "open": raw.get("regularMarketOpen"),
                    "day_high": raw.get("regularMarketDayHigh"),
                    "day_low": raw.get("regularMarketDayLow"),
                    "previous_close": raw.get("regularMarketPreviousClose"),
                    "fifty_day_average": raw.get("fiftyDayAverage"),
                    "two_hundred_day_average": raw.get("twoHundredDayAverage"),
                    "fifty_two_week_high": raw.get("fiftyTwoWeekHigh"),
                    "fifty_two_week_low": raw.get("fiftyTwoWeekLow"),
                    # 12-month price change, present for ~96% of the market (measured over a
                    # catalog-wide sample). UNITS: Yahoo reports this one in PERCENT POINTS
                    # (SPY 16.63 = +16.63%), unlike fiftyTwoWeekHighChangePercent, which it
                    # reports as a fraction -- verified against SPY/AAPL/NVDA before use.
                    "fifty_two_week_change_pct": raw.get("fiftyTwoWeekChangePercent"),
                    # Company name: present in every quote response and previously
                    # discarded, which left `name` at 0% coverage across the whole
                    # snapshot. longName is the full legal name, shortName the truncated
                    # one; prefer the full name and fall back rather than inventing.
                    "name": raw.get("longName") or raw.get("shortName") or None,
                    "quote_type": raw.get("quoteType"),
                    "exchange": raw.get("fullExchangeName") or raw.get("exchange"),
                    "market_state": raw.get("marketState"),
                    "quote_source": "yahoo_quote",
                })
            self.cache.set(key, rows)
            missing = sorted(set(symbols) - {row["symbol"] for row in rows})
            failures = [{"symbol": symbol, "code": "quote_missing", "message": "No quote returned"} for symbol in missing]
            return rows, failures
        except ProviderError as exc:
            return [], [{"symbol": "*", "code": "batch_quote_unavailable", "message": str(exc)[:240]}]

    def _snapshot_fallback(self, symbols: list[str], reason: str) -> tuple[list[dict], list[dict]]:
        """Nasdaq's delayed whole-market screener when Yahoo quotes are refused."""
        try:
            snapshot = self.snapshot.rows()
        except LiveDataError as exc:
            return [], [{"symbol": "*", "code": "batch_quote_unavailable", "message": f"{reason}; {exc}"[:240]}]
        rows = [snapshot[symbol] for symbol in symbols if symbol in snapshot]
        missing = sorted(set(symbols) - {row["symbol"] for row in rows})
        failures = [{"symbol": symbol, "code": "quote_missing", "message": "Not in Nasdaq snapshot"} for symbol in missing]
        return rows, failures

    def fetch_quotes(self, symbols: list[str], cancel_event=None, progress=None) -> tuple[list[dict], list[dict]]:
        chunks = [symbols[index:index + self.batch_size] for index in range(0, len(symbols), self.batch_size)]
        if not chunks:
            return [], []
        quotes: list[dict] = []
        failures: list[dict] = []
        completed = 0
        executor = ThreadPoolExecutor(max_workers=min(self.batch_workers, len(chunks)), thread_name_prefix="market-sweep")
        futures = {executor.submit(self._quote_batch, chunk, cancel_event): chunk for chunk in chunks}
        try:
            for future in as_completed(futures):
                if cancel_event and cancel_event.is_set():
                    break
                try:
                    rows, errors = future.result()
                    quotes.extend(rows)
                    failures.extend(errors)
                except Exception as exc:
                    failures.append({"symbol": "*", "code": "batch_quote_failed", "message": str(exc)[:240]})
                completed += len(futures[future])
                if progress:
                    progress(min(completed, len(symbols)), len(symbols))
        finally:
            for future in futures:
                future.cancel()
            executor.shutdown(wait=False, cancel_futures=True)
        quotes.sort(key=lambda row: row["symbol"])
        failures.sort(key=lambda row: (row["symbol"], row["code"]))
        self._add_sectors(quotes)
        return quotes, failures

    def _add_sectors(self, quotes: list[dict]) -> None:
        """Yahoo quotes carry no sector; borrow it from the (cached) Nasdaq snapshot when reachable."""
        if not quotes or all(row.get("sector") for row in quotes):
            return
        try:
            snapshot = self.snapshot.rows()
        except LiveDataError:
            return
        for row in quotes:
            match = snapshot.get(row["symbol"])
            if match and not row.get("sector"):
                row["sector"] = match.get("sector")
                row["industry"] = match.get("industry")


def local_data_root_from_environment() -> str | None:
    value = os.environ.get("ALGOTDS_MARKET_DATA") or os.environ.get("MARKET_RADAR_LOCAL_DATA")
    return value.strip() if value and value.strip() else None
