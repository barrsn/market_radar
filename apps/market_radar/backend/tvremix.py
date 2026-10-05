from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from statistics import fmean
from typing import Any

from .market_calendar import bar_is_partial
from .schemas import Bar, iso_utc, parse_utc, utc_now, validate_bars

UTC = timezone.utc
TVREMIX_SCHEMA_VERSION = "1.0.0"
TVREMIX_SOURCE_TOOL = "mcp__tvremix__get_ohlcv"
TVREMIX_PROVIDER_ID = "tvremix"

_INTERVAL_MAP = {
    "5": "5m",
    "5m": "5m",
    "15": "15m",
    "15m": "15m",
    "60": "1h",
    "1h": "1h",
    "1d": "1d",
    "d": "1d",
}
_RESOLVED_SYMBOL = re.compile(r"^[A-Z0-9_]+:[A-Z0-9][A-Z0-9._!/-]*$")
_MARKET_SYMBOL = re.compile(r"^[A-Z0-9][A-Z0-9.-]*$")
_EQUITY_EXCHANGES = {"AMEX", "ARCA", "BATS", "CBOE", "NASDAQ", "NYSE", "NYSEARCA"}
_FORBIDDEN_KEY_PARTS = (
    "api_key",
    "apikey",
    "authorization",
    "cookie",
    "credential",
    "password",
    "secret",
    "session_token",
    "token",
)


class TvremixSnapshotError(RuntimeError):
    pass


def _reject_credentials(value: Any, path: str = "$") -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            normalized = str(key).lower().replace("-", "_")
            if normalized in {"auth", "authentication", "bearer"} or any(part in normalized for part in _FORBIDDEN_KEY_PARTS):
                raise TvremixSnapshotError(f"credentials_not_allowed:{path}.{key}")
            _reject_credentials(child, f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _reject_credentials(child, f"{path}[{index}]")


def _unwrap_payload(value: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    _reject_credentials(value)
    market_symbol = value.get("market_symbol")
    source_tool = value.get("source_tool")
    if source_tool is not None and source_tool != TVREMIX_SOURCE_TOOL:
        raise TvremixSnapshotError("unsupported_source_tool")
    payload: Any = value.get("payload", value)
    if isinstance(payload, dict) and isinstance(payload.get("structuredContent"), dict):
        payload = payload["structuredContent"]
    if not isinstance(payload, dict):
        raise TvremixSnapshotError("tvremix_payload_must_be_object")
    return payload, str(market_symbol).upper() if market_symbol else None


def _timeframe(interval: Any) -> str:
    normalized = str(interval or "").strip().lower()
    timeframe = _INTERVAL_MAP.get(normalized)
    if timeframe is None:
        raise TvremixSnapshotError(f"unsupported_interval:{interval}")
    return timeframe


def _finite_number(value: Any, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise TvremixSnapshotError(f"invalid_bar_field:{field}")
    return float(value)


def _snapshot_digest(snapshot: dict[str, Any]) -> str:
    material = {key: value for key, value in snapshot.items() if key != "payload_sha256"}
    encoded = json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def normalize_tvremix_ohlcv(
    value: dict[str, Any],
    *,
    received_at: str | None = None,
) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TvremixSnapshotError("tvremix_payload_must_be_object")
    payload, requested_market_symbol = _unwrap_payload(value)
    if payload.get("success") is not True:
        raise TvremixSnapshotError("tvremix_request_not_successful")

    resolved_symbol = str(payload.get("symbol") or "").strip().upper()
    if not _RESOLVED_SYMBOL.fullmatch(resolved_symbol):
        raise TvremixSnapshotError("resolved_tv_symbol_required")
    exchange, ticker = resolved_symbol.split(":", 1)
    market_symbol = requested_market_symbol or ticker.replace("-", ".")
    if not _MARKET_SYMBOL.fullmatch(market_symbol):
        raise TvremixSnapshotError("invalid_market_symbol")

    timeframe = _timeframe(payload.get("interval"))
    received_at = received_at or iso_utc(utc_now())
    cutoff = parse_utc(received_at)
    raw_bars = payload.get("bars")
    if not isinstance(raw_bars, list) or not raw_bars:
        raise TvremixSnapshotError("tvremix_bars_required")
    if len(raw_bars) > 5000:
        raise TvremixSnapshotError("tvremix_bar_limit_exceeded")

    bars: list[Bar] = []
    for index, raw in enumerate(raw_bars):
        if not isinstance(raw, dict):
            raise TvremixSnapshotError(f"invalid_bar:{index}")
        epoch = _finite_number(raw.get("t"), "t")
        try:
            timestamp = datetime.fromtimestamp(epoch, UTC)
        except (OverflowError, OSError, ValueError) as exc:
            raise TvremixSnapshotError(f"invalid_bar_timestamp:{index}") from exc
        bar = Bar(
            timestamp=iso_utc(timestamp),
            open=_finite_number(raw.get("o"), "o"),
            high=_finite_number(raw.get("h"), "h"),
            low=_finite_number(raw.get("l"), "l"),
            close=_finite_number(raw.get("c"), "c"),
            volume=_finite_number(raw.get("v"), "v"),
            is_partial_bar=bar_is_partial(timestamp, timeframe, cutoff),
        )
        bars.append(bar)

    try:
        validate_bars(bars, received_at)
    except ValueError as exc:
        raise TvremixSnapshotError(f"invalid_tvremix_bars:{exc}") from exc

    source_count = payload.get("count", len(bars))
    if isinstance(source_count, bool) or not isinstance(source_count, int) or source_count != len(bars):
        raise TvremixSnapshotError("tvremix_count_mismatch")

    snapshot = {
        "schema_version": TVREMIX_SCHEMA_VERSION,
        "provider": "tvremix_mcp_snapshot",
        "source_tool": TVREMIX_SOURCE_TOOL,
        "received_at": received_at,
        "resolved_symbol": resolved_symbol,
        "exchange": exchange,
        "symbol": market_symbol,
        "timeframe": timeframe,
        "source_interval": str(payload.get("interval")),
        "source_count": source_count,
        "bars": [bar.to_dict() for bar in bars],
    }
    snapshot["payload_sha256"] = _snapshot_digest(snapshot)
    return snapshot


class TvremixSnapshotProvider:
    provider_id = TVREMIX_PROVIDER_ID

    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self._write_lock = threading.Lock()

    @property
    def available(self) -> bool:
        return self.snapshot_count > 0

    @property
    def has_quote_snapshot(self) -> bool:
        return self.available

    @property
    def snapshot_count(self) -> int:
        return sum(1 for _ in self.root.glob("*/*.json"))

    def status(self) -> dict[str, Any]:
        paths = list(self.root.glob("*/*.json"))
        return {
            "available": bool(paths),
            "snapshot_count": len(paths),
            "symbol_count": len({path.parent.name for path in paths}),
            "transport": "validated_mcp_snapshot",
            "source_tool": TVREMIX_SOURCE_TOOL,
        }

    def _path(self, symbol: str, timeframe: str) -> Path:
        normalized = str(symbol).upper().replace("-", ".")
        if not _MARKET_SYMBOL.fullmatch(normalized):
            raise TvremixSnapshotError("invalid_market_symbol")
        if timeframe not in {"5m", "15m", "1h", "1d"}:
            raise TvremixSnapshotError("unsupported_timeframe")
        return self.root / normalized / f"{timeframe}.json"

    def ingest(self, value: dict[str, Any], *, received_at: str | None = None) -> dict[str, Any]:
        snapshot = normalize_tvremix_ohlcv(value, received_at=received_at)
        path = self._path(snapshot["symbol"], snapshot["timeframe"])
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._write_lock:
            fd, tmp_name = tempfile.mkstemp(prefix=path.name, suffix=".tmp", dir=path.parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                    json.dump(snapshot, handle, ensure_ascii=False, indent=2)
                    handle.write("\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp_name, path)
            finally:
                try:
                    os.unlink(tmp_name)
                except FileNotFoundError:
                    pass
        return {
            "provider": TVREMIX_PROVIDER_ID,
            "symbol": snapshot["symbol"],
            "resolved_symbol": snapshot["resolved_symbol"],
            "timeframe": snapshot["timeframe"],
            "received_at": snapshot["received_at"],
            "bar_count": len(snapshot["bars"]),
            "payload_sha256": snapshot["payload_sha256"],
            "partial_bars": sum(bool(bar["is_partial_bar"]) for bar in snapshot["bars"]),
        }

    def _load(self, symbol: str, timeframe: str) -> dict[str, Any]:
        path = self._path(symbol, timeframe)
        if not path.is_file():
            raise TvremixSnapshotError("tvremix_snapshot_missing")
        try:
            snapshot = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise TvremixSnapshotError("tvremix_snapshot_invalid") from exc
        required = {
            "schema_version",
            "provider",
            "source_tool",
            "received_at",
            "resolved_symbol",
            "symbol",
            "timeframe",
            "bars",
            "payload_sha256",
        }
        if not isinstance(snapshot, dict) or required - set(snapshot):
            raise TvremixSnapshotError("tvremix_snapshot_invalid")
        if (
            snapshot["schema_version"] != TVREMIX_SCHEMA_VERSION
            or snapshot["provider"] != "tvremix_mcp_snapshot"
            or snapshot["source_tool"] != TVREMIX_SOURCE_TOOL
            or snapshot["symbol"] != str(symbol).upper().replace("-", ".")
            or snapshot["timeframe"] != timeframe
            or snapshot["payload_sha256"] != _snapshot_digest(snapshot)
        ):
            raise TvremixSnapshotError("tvremix_snapshot_identity_mismatch")
        try:
            parse_utc(snapshot["received_at"])
            stored = [Bar(**row) for row in snapshot["bars"]]
            validate_bars(stored, snapshot["received_at"])
        except (TypeError, ValueError) as exc:
            raise TvremixSnapshotError(f"tvremix_snapshot_invalid:{exc}") from exc
        return snapshot

    def filter_available(self, symbols: list[str], timeframe: str) -> list[str]:
        available = []
        for symbol in symbols:
            try:
                if self._path(symbol, timeframe).is_file():
                    available.append(symbol)
            except TvremixSnapshotError:
                continue
        return available

    def metadata(self, symbol: str, timeframe: str) -> dict[str, Any]:
        snapshot = self._load(symbol, timeframe)
        return {
            "transport": "validated_mcp_snapshot",
            "source_tool": snapshot["source_tool"],
            "resolved_symbol": snapshot["resolved_symbol"],
            "received_at": snapshot["received_at"],
            "payload_sha256": snapshot["payload_sha256"],
        }

    def fetch_bars(
        self,
        symbol: str,
        timeframe: str,
        as_of: str,
        required: int,
        cancel_event=None,
    ) -> list[Bar]:
        if cancel_event and cancel_event.is_set():
            raise TvremixSnapshotError("cancelled")
        snapshot = self._load(symbol, timeframe)
        cutoff = parse_utc(as_of)
        complete: list[Bar] = []
        for row in snapshot["bars"]:
            bar = Bar(**row)
            timestamp = parse_utc(bar.timestamp)
            if timestamp > cutoff or bar.is_partial_bar or bar_is_partial(timestamp, timeframe, cutoff):
                continue
            complete.append(Bar(**{**bar.to_dict(), "is_partial_bar": False}))
        validate_bars(complete, as_of) if complete else None
        if len(complete) < required:
            raise TvremixSnapshotError(f"insufficient_history:{len(complete)}/{required}")
        return complete[-max(required + 20, 400):]

    def _quote_snapshot(self, symbol: str) -> dict[str, Any]:
        path = self._path(symbol, "1d")
        if not path.is_file():
            candidates = sorted((self.root / str(symbol).upper().replace("-", ".")).glob("*.json"))
            if not candidates:
                raise TvremixSnapshotError("tvremix_snapshot_missing")
            timeframe = candidates[0].stem
        else:
            timeframe = "1d"
        snapshot = self._load(symbol, timeframe)
        bars = [Bar(**row) for row in snapshot["bars"] if not bool(row.get("is_partial_bar"))]
        if not bars:
            raise TvremixSnapshotError("tvremix_complete_bars_missing")
        latest = bars[-1]
        # change_percent, volume and avg_volume are DAILY quote fields everywhere else in
        # the app. When only an intraday snapshot exists (the fallback above takes the
        # first file alphabetically, e.g. 15m.json), deriving them from intraday bars
        # produced a 15-minute "change" and an average 15-minute volume (~1/26 of a day),
        # which the prefilter then rejected as low volume. Only a daily series can supply
        # them; otherwise they are unknown. The price is still the latest completed close.
        daily = timeframe == "1d"
        previous = bars[-2] if daily and len(bars) > 1 else None
        exchange = str(snapshot.get("exchange") or snapshot["resolved_symbol"].split(":", 1)[0]).upper()
        return {
            "symbol": str(symbol).upper().replace("-", "."),
            "price": latest.close,
            # Missing is not zero: one bar, or a zero prior close, means the change is
            # unknown -- not "unchanged".
            "change_percent": (latest.close / previous.close - 1.0) if previous is not None and previous.close else None,
            "volume": latest.volume if daily else None,
            "avg_volume": fmean(bar.volume for bar in bars[-20:]) if daily else None,
            "dollar_volume": latest.close * latest.volume if daily else None,
            "quote_timeframe": timeframe,
            "quote_type": "EQUITY" if exchange in _EQUITY_EXCHANGES else "UNKNOWN",
            "exchange": exchange,
            "provider": TVREMIX_PROVIDER_ID,
            "resolved_symbol": snapshot["resolved_symbol"],
            "received_at": snapshot["received_at"],
        }

    def fetch_quotes(
        self,
        symbols: list[str],
        cancel_event=None,
        progress=None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
        quotes: list[dict[str, Any]] = []
        failures: list[dict[str, str]] = []
        for index, symbol in enumerate(symbols):
            if cancel_event and cancel_event.is_set():
                break
            try:
                quotes.append(self._quote_snapshot(symbol))
            except TvremixSnapshotError as exc:
                failures.append({"symbol": symbol, "code": "tvremix_snapshot_missing", "message": str(exc)})
            if progress:
                progress(index + 1, len(symbols))
        quotes.sort(key=lambda row: row["symbol"])
        return quotes, failures
