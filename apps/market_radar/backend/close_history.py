"""Whole-market daily close history (the "history" feature tier).

A full-market scan fetches bars only for its ~80 detailed candidates, so every feature that
needs a return series -- RS vs the market, vs the sector, vs the industry, a multi-horizon
RS rating -- was unavailable for ~99% of the snapshot. Yahoo's batched ``spark`` endpoint
returns daily CLOSES (no open/high/low/volume) for up to 20 symbols per request, which is
enough for every close-based relative-strength feature and nothing else. Features that need
highs, lows or volume (ATR, 20-day high/low breaks) stay bar-tier only.

Measured 2026-12-03 against the live endpoint, not assumed:
  * 20 symbols per request is accepted; 50 answers HTTP 400.
  * ~0.5 s per request; 800 symbols in 5.2 s with 4 workers, 40/40 requests OK, no 429s.
  * the payload carries ``close`` only; the current session's bar is present while the
    session is open and is dropped here as a partial bar.

Correctness rules this module enforces:
  * Completed sessions only. A partial (in-progress) daily bar never enters the series.
  * Missing is not zero. A symbol whose latest close is older than the session the
    calendar says is complete is served as stale (``None``), never as a flat return.
  * Incremental refresh never splices unadjusted and adjusted prices: if an overlapping
    close differs from the cached one (a split re-adjusts all of Yahoo's history), that
    symbol is refetched in full.
  * Never called for provider ``local``/``demo``: the caller gates on the Yahoo provider.
"""
from __future__ import annotations

import gzip
import json
import logging
import os
import random
import tempfile
import threading
import time
from array import array
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from .market_calendar import NY, bar_is_partial, daily_bar_date, last_completed_session_close
from .market_data import RateLimiter
from .schemas import iso_utc, utc_now

LOG = logging.getLogger(__name__)

SPARK_URL = "https://query1.finance.yahoo.com/v7/finance/spark"
SPARK_BATCH = 20            # measured: 20 accepted, 50 -> HTTP 400
FULL_RANGE = "2y"           # >= 253 completed sessions, enough for a 252-session return
INCREMENTAL_RANGE = "5d"
KEEP_SESSIONS = 320          # 252-session high/low or RS horizon + a 60-session breadth / rank-change window
MAX_INCREMENTAL_GAP_DAYS = 6    # calendar days; older caches are refetched in full
SPLIT_TOLERANCE = 0.005         # relative mismatch on an overlapping close => refetch
CIRCUIT_CONSECUTIVE_FAILURES = 5
CACHE_SCHEMA = 3             # 3: series lengthened to KEEP_SESSIONS=320
RATING_LAGS = (0, 5, 20)     # ratings now, and as they stood 5 and 20 sessions ago
SPARK_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) MarketRadar/2.8",
    "Accept": "application/json,text/plain,*/*",
    "Accept-Language": "en-US,en;q=0.8",
}

FetchJson = Callable[[str], dict]

# Yahoo's split adjustment is NOT reliable (measured 2026-12-03): after 1:10 and 1:20
# reverse splits (MKDW 2026-11-18, TOPS 2026-11-06, COSM 2026-11-13) the spark endpoint
# served unadjusted closes at every range, and chart v8 did so for range=2y only, while
# reporting the split event. A one-session close ratio this extreme inside a return window
# is far more often an unadjusted corporate action than a real move, so the series is
# treated as unknown for return-based features rather than ranked on a fake +1,000%.
DISCONTINUITY_RATIO = 3.0
DISCONTINUITY_WINDOW = 253   # covers the longest RS horizon (252 sessions)


def has_price_discontinuity(closes, window: int = DISCONTINUITY_WINDOW, ratio: float = DISCONTINUITY_RATIO) -> bool:
    recent = list(closes)[-window:]
    for previous, current in zip(recent, recent[1:]):
        if previous > 0 and current > 0 and (current / previous > ratio or previous / current > ratio):
            return True
    return False


def yahoo_symbol(symbol: str) -> str:
    return symbol.replace(".", "-")


def session_key(now_utc: datetime) -> str:
    """NY date of the most recent COMPLETED regular session."""
    return last_completed_session_close(now_utc).astimezone(NY).date().isoformat()


def parse_spark(payload: dict, now_utc: datetime) -> dict[str, list[tuple[int, float]]]:
    """Completed daily closes per (Yahoo) symbol, as (date ordinal, close), oldest first.

    Null closes are dropped (missing, not zero), the in-progress session is dropped
    (partial), duplicate dates keep the last value, and non-positive closes are rejected
    as provider junk rather than turned into a price."""
    out: dict[str, list[tuple[int, float]]] = {}
    for item in ((payload or {}).get("spark") or {}).get("result") or []:
        try:
            data = item["response"][0]
            stamps = data.get("timestamp") or []
            closes = data["indicators"]["quote"][0]["close"]
        except (KeyError, IndexError, TypeError):
            continue
        series: dict[int, float] = {}
        for epoch, close in zip(stamps, closes):
            if close is None:
                continue
            try:
                value = float(close)
            except (TypeError, ValueError):
                continue
            if not value > 0.0:
                continue
            stamp = datetime.fromtimestamp(int(epoch), timezone.utc)
            if bar_is_partial(stamp, "1d", now_utc):
                continue
            series[daily_bar_date(stamp).toordinal()] = value
        if series and item.get("symbol"):
            out[str(item["symbol"])] = sorted(series.items())
    return out


def default_fetch_json(url: str, timeout: float = 20.0, retries: int = 2) -> dict:
    """GET with retry, exponential backoff and jitter on 429/5xx/network errors."""
    last: Exception | None = None
    for attempt in range(retries + 1):
        try:
            with urlopen(Request(url, headers=SPARK_HEADERS), timeout=timeout) as response:  # noqa: S310 - fixed Yahoo host
                return json.load(response)
        except HTTPError as exc:
            last = exc
            if exc.code not in (429, 500, 502, 503, 504):
                break
        except (URLError, TimeoutError, ValueError) as exc:
            last = exc
        if attempt < retries:
            time.sleep(0.5 * (2 ** attempt) + random.uniform(0.0, 0.25))
    raise RuntimeError(f"spark_unavailable:{type(last).__name__}:{last}")


class CloseHistory:
    """Bounded, disk-backed daily close series for the traded universe.

    Thread-safe. ``closes_if_current`` never blocks on the network; ``refresh_async``
    runs one refresh at a time on a daemon thread and keeps the last good data if a
    refresh fails."""

    def __init__(self, cache_path: Path | None, fetch_json: FetchJson | None = None,
                 workers: int = 4, per_minute: int = 480, clock: Callable[[], datetime] = utc_now) -> None:
        self.cache_path = cache_path
        self.fetch_json = fetch_json or default_fetch_json
        self.workers = max(1, min(int(workers), 8))
        self.limiter = RateLimiter(per_minute)
        self.clock = clock
        self._lock = threading.Lock()
        self._dates: dict[str, array] = {}
        self._closes: dict[str, array] = {}
        self._session: str | None = None
        self._thread: threading.Thread | None = None
        self._status: dict[str, Any] = {"state": "empty", "session": None, "symbols": 0}
        self._generation = 0
        self._ratings_cache: tuple[tuple[str, int], dict[str, Any]] | None = None
        self._breadth_cache: tuple[tuple[str, int, int], dict[str, Any] | None] | None = None
        self._load()

    # ------------------------------------------------------------------ reading
    def status(self) -> dict[str, Any]:
        with self._lock:
            status = dict(self._status)
            status["session"] = self._session
            status["symbols"] = len(self._closes)
            status["refreshing"] = bool(self._thread and self._thread.is_alive())
            current = self._session is not None and self._session == session_key(self.clock())
            if status.get("state") == "ready" and not current:
                status["state"] = "stale"
            return status

    def is_current(self) -> bool:
        with self._lock:
            return self._session is not None and self._session == session_key(self.clock())

    def closes_if_current(self, symbols: Iterable[str]) -> dict[str, list[float]] | None:
        """Close series ending at the last completed session, or ``None`` if the cache is
        not for that session. A symbol whose own series ends earlier (halted, delisted,
        no trade) is left out: its return is unknown, not zero."""
        with self._lock:
            target = self._session
            if target is None or target != session_key(self.clock()):
                return None
            target_ordinal = date.fromisoformat(target).toordinal()
            out: dict[str, list[float]] = {}
            for symbol in symbols:
                dates = self._dates.get(symbol)
                if dates is None or not len(dates) or dates[-1] != target_ordinal:
                    continue
                out[symbol] = list(self._closes[symbol])
            return out

    def market_ratings(self) -> dict[str, Any] | None:
        """Whole-market balanced RS ratings now and at each look-back in RATING_LAGS,
        computed once per session over every current series. A look-back rating uses only
        closes up to that session (prefix), so a rank change never sees later data.
        Series with a price discontinuity (unadjusted split) are excluded, not ranked."""
        from .feature_snapshot import balanced_rs_ratings

        with self._lock:
            if self._session is None or self._session != session_key(self.clock()):
                return None
            key = (self._session, self._generation)
            if self._ratings_cache and self._ratings_cache[0] == key:
                return self._ratings_cache[1]
            target = date.fromisoformat(self._session).toordinal()
            series = {s: list(self._closes[s]) for s, d in self._dates.items() if len(d) and d[-1] == target}
        clean = {s: v for s, v in series.items() if not has_price_discontinuity(v, window=DISCONTINUITY_WINDOW + max(RATING_LAGS))}
        ratings = {lag: balanced_rs_ratings({s: (v[:-lag] if lag else v) for s, v in clean.items()}, clean) for lag in RATING_LAGS}
        result = {"session": key[0], "ratings": ratings, "series": len(series), "excluded_discontinuous": len(series) - len(clean)}
        with self._lock:
            if (self._session, self._generation) == key:
                self._ratings_cache = (key, result)
        return result

    def market_breadth(self, universe: Iterable[str] | None = None, groups: Mapping[str, str] | None = None) -> dict[str, Any] | None:
        """Whole-market breadth with a session history (backend/market_breadth.py), once per
        session and universe. Series with a discontinuity anywhere in the kept window are
        excluded and counted, since a split would fake advancers, SMA crosses and highs."""
        from .market_breadth import compute_breadth

        members = frozenset(universe) if universe is not None else None
        with self._lock:
            if self._session is None or self._session != session_key(self.clock()):
                return None
            key = (self._session, self._generation, hash(members), hash(frozenset((groups or {}).items())))
            if self._breadth_cache and self._breadth_cache[0] == key:
                return self._breadth_cache[1]
            target = date.fromisoformat(self._session).toordinal()
            names = members if members is not None else self._closes.keys()
            series = {s: (list(self._dates[s]), list(self._closes[s])) for s in names if s in self._closes}
        excluded = {s: "discontinuity" for s, (_, closes) in series.items() if has_price_discontinuity(closes, window=len(closes))}
        result = compute_breadth({s: v for s, v in series.items() if s not in excluded}, target,
                                 universe=members, excluded=excluded, groups=groups)
        with self._lock:
            if (self._session, self._generation) == key[:2]:
                self._breadth_cache = (key, result)
        return result

    # ------------------------------------------------------------------ refreshing
    def refresh_async(self, symbols: Iterable[str], on_ready: Callable[[], None] | None = None) -> bool:
        """Starts a background refresh unless one is running or the cache is current.
        Returns True when a refresh was started."""
        wanted = sorted(set(symbols))
        with self._lock:
            if self._thread and self._thread.is_alive():
                return False
            if self._session is not None and self._session == session_key(self.clock()) and set(wanted) <= set(self._closes):
                return False

            def run() -> None:
                try:
                    ok = self.refresh(wanted)
                except Exception:  # a background refresh must never take the server down
                    LOG.exception("close history refresh failed")
                    ok = False
                if ok and on_ready is not None:
                    try:
                        on_ready()
                    except Exception:
                        LOG.exception("close history on_ready callback failed")

            self._thread = threading.Thread(target=run, name="close-history", daemon=True)
            self._thread.start()
            return True

    def refresh(self, symbols: Iterable[str]) -> bool:
        """Synchronous refresh to the last completed session. True on success."""
        started = time.monotonic()
        now = self.clock()
        target = session_key(now)
        target_ordinal = date.fromisoformat(target).toordinal()
        wanted = sorted(set(symbols))
        with self._lock:
            cached_session = self._session
            have = {s for s in wanted if s in self._closes}
            self._status.update(state="refreshing", started_at=iso_utc(now), last_error=None)
        incremental_ok = (
            cached_session is not None
            and 0 < target_ordinal - date.fromisoformat(cached_session).toordinal() <= MAX_INCREMENTAL_GAP_DAYS
        )
        if cached_session == target:
            incremental, full = [], [s for s in wanted if s not in have]
        elif incremental_ok:
            incremental, full = sorted(have), [s for s in wanted if s not in have]
        else:
            incremental, full = [], wanted

        fetched_incremental, failed_inc, requests_inc, aborted = self._fetch(incremental, INCREMENTAL_RANGE, now)
        merged: dict[str, tuple[array, array]] = {}
        refetch: list[str] = []
        with self._lock:
            for symbol in incremental:
                new = fetched_incremental.get(symbol)
                if new is None:
                    continue
                result = _merge(self._dates[symbol], self._closes[symbol], new)
                if result is None:
                    refetch.append(symbol)  # overlap mismatch: history was re-adjusted
                else:
                    merged[symbol] = result
        fetched_full, failed_full, requests_full, aborted_full = ({}, 0, 0, aborted) if aborted else self._fetch(full + refetch, FULL_RANGE, now)
        for symbol, series in fetched_full.items():
            merged[symbol] = (array("i", [d for d, _ in series[-KEEP_SESSIONS:]]), array("d", [c for _, c in series[-KEEP_SESSIONS:]]))

        failed = failed_inc + failed_full
        with self._lock:
            keep = set(wanted)
            for symbol, (dates, closes) in merged.items():
                self._dates[symbol], self._closes[symbol] = dates, closes
            for symbol in [s for s in self._closes if s not in keep]:
                del self._dates[symbol], self._closes[symbol]
            if aborted or aborted_full:
                self._status.update(state="failed", last_error="circuit_open: consecutive spark failures",
                                    failed_batches=failed, duration_s=round(time.monotonic() - started, 2))
                return False
            self._session = target
            self._generation += 1
            self._status.update(
                state="ready", fetched_at=iso_utc(self.clock()), mode="incremental" if incremental else "full",
                requests=requests_inc + requests_full, failed_batches=failed, split_refetches=len(refetch),
                duration_s=round(time.monotonic() - started, 2),
            )
        self._save()
        return True

    def _fetch(self, symbols: list[str], range_: str, now: datetime) -> tuple[dict[str, list[tuple[int, float]]], int, int, bool]:
        if not symbols:
            return {}, 0, 0, False
        to_internal = {yahoo_symbol(s): s for s in symbols}
        batches = [list(to_internal)[i:i + SPARK_BATCH] for i in range(0, len(to_internal), SPARK_BATCH)]
        out: dict[str, list[tuple[int, float]]] = {}
        state = {"failed": 0, "consecutive": 0, "aborted": False}
        state_lock = threading.Lock()

        def one(batch: list[str]) -> None:
            with state_lock:
                if state["aborted"]:
                    return
            self.limiter.wait()
            url = f"{SPARK_URL}?range={range_}&interval=1d&symbols=" + ",".join(quote(s) for s in batch)
            try:
                parsed = parse_spark(self.fetch_json(url), now)
            except Exception as exc:
                with state_lock:
                    state["failed"] += 1
                    state["consecutive"] += 1
                    if state["consecutive"] >= CIRCUIT_CONSECUTIVE_FAILURES:
                        state["aborted"] = True
                    LOG.warning("spark batch failed: %s", str(exc)[:160])
                return
            with state_lock:
                state["consecutive"] = 0
                for yahoo_name, series in parsed.items():
                    internal = to_internal.get(yahoo_name)
                    if internal is not None:
                        out[internal] = series

        with ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="spark") as pool:
            list(pool.map(one, batches))
        return out, state["failed"], len(batches), state["aborted"]

    # ------------------------------------------------------------------ persistence
    def _load(self) -> None:
        if self.cache_path is None or not self.cache_path.exists():
            return
        try:
            with gzip.open(self.cache_path, "rt", encoding="utf-8") as handle:
                payload = json.load(handle)
            if payload.get("schema") != CACHE_SCHEMA:
                return
            dates = {s: array("i", v) for s, v in payload["dates"].items()}
            closes = {s: array("d", v) for s, v in payload["closes"].items()}
        except (OSError, ValueError, KeyError, TypeError, EOFError):
            LOG.warning("close history cache unreadable; starting empty")
            return
        with self._lock:
            self._dates, self._closes, self._session = dates, closes, payload.get("session")
            self._generation += 1
            self._status.update(state="ready", fetched_at=payload.get("fetched_at"), mode="disk")

    def _save(self) -> None:
        if self.cache_path is None:
            return
        with self._lock:
            payload = {
                "schema": CACHE_SCHEMA, "session": self._session, "fetched_at": self._status.get("fetched_at"),
                "dates": {s: list(v) for s, v in self._dates.items()},
                "closes": {s: [round(c, 6) for c in v] for s, v in self._closes.items()},
            }
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix="closes", suffix=".tmp", dir=self.cache_path.parent)
            with os.fdopen(fd, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", compresslevel=5) as handle:
                handle.write(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
            os.replace(tmp, self.cache_path)
        except OSError:
            LOG.warning("close history cache write skipped")  # an optimisation, never a failure


def _merge(dates: array, closes: array, new: list[tuple[int, float]]) -> tuple[array, array] | None:
    """Appends ``new`` sessions after the cached ones. Returns None when an overlapping
    session's close disagrees with the cached close -- the provider re-adjusted history
    (typically a split) and splicing would fabricate a return."""
    cached = dict(zip(dates, closes))
    for ordinal, close in new:
        old = cached.get(ordinal)
        if old is not None and abs(close / old - 1.0) > SPLIT_TOLERANCE:
            return None
    last = dates[-1] if len(dates) else -1
    out_dates, out_closes = array("i", dates), array("d", closes)
    for ordinal, close in new:
        if ordinal > last:
            out_dates.append(ordinal)
            out_closes.append(close)
            last = ordinal
    return out_dates[-KEEP_SESSIONS:], out_closes[-KEEP_SESSIONS:]
