from __future__ import annotations

import json
import re
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .schemas import iso_utc, utc_now

_SYMBOL_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,11}$")
NASDAQ_LISTED_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt"
OTHER_LISTED_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt"


class UniverseError(RuntimeError):
    pass


class UniverseCatalog:
    def __init__(self, config_path: Path, runtime_cache: Path | None = None, timeout_seconds: float = 6.0):
        self.config_path = config_path.resolve()
        self.app_root = self.config_path.parents[1]
        raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        self._items = {item["universe_id"]: dict(item) for item in raw["universes"]}
        self.runtime_cache = runtime_cache
        self.timeout_seconds = float(timeout_seconds)
        if runtime_cache:
            runtime_cache.mkdir(parents=True, exist_ok=True)

    def _load_file_symbols(self, relative: str) -> list[str]:
        path = (self.app_root / relative).resolve()
        if self.app_root not in path.parents:
            raise UniverseError("universe file escapes application root")
        payload = json.loads(path.read_text(encoding="utf-8"))
        return self._normalize(payload.get("symbols", []))

    @staticmethod
    def _normalize(symbols) -> list[str]:
        out: list[str] = []
        seen: set[str] = set()
        for raw in symbols:
            symbol = str(raw).strip().upper().replace("/", ".")
            if not _SYMBOL_RE.fullmatch(symbol) or symbol in seen:
                continue
            seen.add(symbol)
            out.append(symbol)
        return out

    def _cache_path(self) -> Path | None:
        return self.runtime_cache / "us-listed.json" if self.runtime_cache else None

    def _read_cached_us(self, max_age_seconds: int | None = None) -> dict | None:
        path = self._cache_path()
        if not path or not path.is_file():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if max_age_seconds is not None and time.time() - path.stat().st_mtime > max_age_seconds:
                return None
            symbols = self._normalize(payload.get("symbols", []))
            if not symbols:
                return None
            return {**payload, "symbols": symbols}
        except (OSError, ValueError, TypeError):
            return None

    def _download_text(self, url: str) -> str:
        request = Request(url, headers={"User-Agent": "MarketRadar/2.1 (+local research application)", "Accept": "text/plain"})
        with urlopen(request, timeout=self.timeout_seconds) as response:
            if response.status != 200:
                raise UniverseError(f"symbol directory HTTP {response.status}")
            return response.read(4_000_000).decode("utf-8", errors="replace")

    @staticmethod
    def _parse_pipe_table(text: str, symbol_field: str) -> list[str]:
        lines = [line for line in text.splitlines() if line and not line.startswith("File Creation Time")]
        if not lines:
            return []
        headers = lines[0].split("|")
        try:
            symbol_index = headers.index(symbol_field)
        except ValueError as exc:
            raise UniverseError(f"symbol field {symbol_field} missing") from exc
        test_index = headers.index("Test Issue") if "Test Issue" in headers else None
        etf_index = headers.index("ETF") if "ETF" in headers else None
        symbols: list[str] = []
        for line in lines[1:]:
            parts = line.split("|")
            if len(parts) <= symbol_index or parts[0].startswith("File Creation Time"):
                continue
            if test_index is not None and len(parts) > test_index and parts[test_index] == "Y":
                continue
            symbol = parts[symbol_index].strip().upper()
            if _SYMBOL_RE.fullmatch(symbol):
                symbols.append(symbol)
        return symbols

    def refresh_us_market(self, force: bool = False) -> dict:
        item = self._items.get("us_all")
        if not item:
            raise UniverseError("us_all universe is not configured")
        ttl = int(item.get("cache_ttl_seconds", 86400))
        cached = None if force else self._read_cached_us(ttl)
        if cached:
            return {**cached, "source_status": "official_cache", "catalog_quality": "official_current_cache"}
        try:
            nasdaq = self._parse_pipe_table(self._download_text(NASDAQ_LISTED_URL), "Symbol")
            other = self._parse_pipe_table(self._download_text(OTHER_LISTED_URL), "ACT Symbol")
            symbols = self._normalize(nasdaq + other)
            if len(symbols) < 1000:
                raise UniverseError(f"official symbol directory unexpectedly small: {len(symbols)}")
            payload = {
                "schema_version": "1.0.0",
                "source": "nasdaq_trader_symbol_directory",
                "refreshed_at": iso_utc(utc_now()),
                "point_in_time": False,
                "symbols": symbols,
            }
            path = self._cache_path()
            if path:
                temporary = path.with_suffix(".tmp")
                temporary.write_text(json.dumps(payload, separators=(",", ":")) + "\n", encoding="utf-8")
                temporary.replace(path)
            return {**payload, "source_status": "official_live", "catalog_quality": "official_current"}
        except (HTTPError, URLError, TimeoutError, OSError, ValueError, TypeError, UniverseError) as exc:
            stale = self._read_cached_us(None)
            if stale:
                return {**stale, "source_status": "official_stale_cache", "catalog_quality": "official_stale", "warning": str(exc)[:200]}
            fallback = self._load_file_symbols(item["fallback_file"])
            return {
                "schema_version": "1.0.0",
                "source": "bundled_fallback",
                "refreshed_at": None,
                "point_in_time": False,
                "symbols": fallback,
                "source_status": "fallback",
                "catalog_quality": "incomplete_fallback",
                "warning": str(exc)[:200],
            }

    def _resolve(self, item: dict, refresh: bool = False) -> dict:
        source = item.get("source", "inline")
        if source == "inline":
            symbols = self._normalize(item.get("symbols", []))
            meta = {"source_status": "bundled", "catalog_quality": "configured"}
        elif source == "file":
            symbols = self._load_file_symbols(item["file"])
            meta = {"source_status": "bundled_file", "catalog_quality": "configured_fallback"}
        elif source == "nasdaq_trader_us":
            payload = self.refresh_us_market(force=refresh)
            symbols = payload["symbols"]
            meta = {key: payload.get(key) for key in ("source_status", "catalog_quality", "refreshed_at", "warning") if payload.get(key) is not None}
        else:
            raise UniverseError(f"unsupported universe source: {source}")
        return {**item, **meta, "symbols": symbols, "catalog_count": len(symbols)}

    def list(self) -> list[dict]:
        result = []
        for item in self._items.values():
            source = item.get("source", "inline")
            if source == "inline":
                count = len(self._normalize(item.get("symbols", [])))
                status = "bundled"
            elif source == "file":
                count = len(self._load_file_symbols(item["file"]))
                status = "bundled_file"
            else:
                cached = self._read_cached_us(None)
                if cached:
                    count = len(cached["symbols"])
                    status = "official_cache"
                else:
                    count = len(self._load_file_symbols(item["fallback_file"]))
                    status = "fallback_ready"
            result.append({
                "universe_id": item["universe_id"],
                "display_name": item["display_name"],
                "description": item["description"],
                "point_in_time": bool(item.get("point_in_time", False)),
                "source": source,
                "source_status": status,
                "catalog_count": count,
            })
        return result

    def get(self, universe_id: str, refresh: bool = False) -> dict:
        try:
            item = self._items[universe_id]
        except KeyError as exc:
            raise ValueError(f"unknown universe_id: {universe_id}") from exc
        return self._resolve(item, refresh=refresh)
