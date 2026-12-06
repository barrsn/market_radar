"""Canonical cross-cutting data types (2.8).

Everything else in this codebase already has a working, tested shape of its
own — `Bar`/`ScanRequest` in `schemas.py`, the provider `.status()` dicts,
the scan result row. This module does not replace any of them (that would be
the rewrite the owner explicitly asked us not to do). It gives the pieces
that are genuinely new in 2.8 (`backend/feature_store.py`, provider health
reporting, the real-time event pipeline) one shared vocabulary, and gives
every future caller conversion helpers from the existing shapes instead of a
second, competing set of field names.

Every object that describes something observed from a provider carries:
  - market_timestamp: when the event happened at the exchange (UTC)
  - received_at: when this process received it (UTC)
  - normalized_at: when this process finished normalizing it (UTC), where applicable
  - provider / feed: source identity
  - freshness: a short machine-checkable label, not prose
  - provenance: a dict with enough detail to explain the value's origin
  - quality: a tuple of quality flags (never silently repaired; see QualityFlag)

No-data and no-match are different states everywhere in this module: a
missing value is `None` with a quality flag explaining why, never a
synthetic zero or an interpolated guess.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .schemas import Bar as RuntimeBar
from .schemas import iso_utc, parse_utc, utc_now


class QualityFlag:
    """String constants, not an enum, so provenance dicts stay plain-JSON-serializable."""
    DUPLICATE = "duplicate"
    MISSING = "missing"
    OUT_OF_ORDER = "out_of_order"
    NEGATIVE_PRICE = "negative_price"
    NEGATIVE_VOLUME = "negative_volume"
    HIGH_LT_LOW = "high_lt_low"
    OOC_OUT_OF_RANGE = "ooc_out_of_range"  # open/close outside [low, high]; widened, not dropped — see market_data.py
    TZ_ERROR = "tz_error"
    STALE = "stale"
    PARTIAL = "partial"
    PARTIAL_RESPONSE = "partial_response"
    PROVIDER_REVISION = "provider_revision"
    FEED_MISMATCH = "feed_mismatch"
    ADJUSTMENT_MISMATCH = "adjustment_mismatch"
    UNKNOWN = "unknown"


def now_iso() -> str:
    return iso_utc(utc_now())



# Warrants, units and rights trade next to the shares and are listed in the same Nasdaq
# Trader directory; Yahoo labels many of them quote_type EQUITY. NYSE-style symbols carry a
# suffix (AAC.W, AAC.U, XYZ.R); Nasdaq uses a fifth letter (RVMDW, ACGCU, ...RR). Measured
# live 2026-12-03: they topped Top % Gainers (+2,295% from open) and Gap Down (-100%).
DERIVATIVE_SUFFIXES = (".W", ".WS", ".WT", ".U", ".R", ".RT")


def is_derivative_listing(symbol: str, name: str | None = None) -> bool:
    text = str(symbol or "").upper()
    if text.endswith(DERIVATIVE_SUFFIXES):
        return True
    if "." not in text and "-" not in text and len(text) == 5 and text[-1] in "WUR":
        return True
    # Names only for warrants: "unit" / "right" also occur in real company names
    # (United ..., Unit Corp), so those rely on the symbol conventions above.
    return "warrant" in str(name or "").lower()

@dataclass(frozen=True)
class SymbolMaster:
    """Identity and classification for one tradeable symbol.

    `asset_id` is set equal to `symbol` today: no provider this app talks to (Yahoo,
    Nasdaq screener, Alpaca, tvremix) supplies a ticker-independent stable identifier
    (a CIK, FIGI, or provider-internal numeric ID), so there is nothing else honest to
    put there. This is a placeholder equivalence, not a claim that `asset_id` survives
    a ticker being reused by a different company after a delisting — documented here so
    a future caller doesn't mistake it for real stable identity.
    """
    symbol: str
    provider_symbol: str
    name: str | None
    exchange: str | None
    primary_exchange: str | None
    security_type: str  # "EQUITY" | "ETF" | "INDEX" | ...
    active: bool
    tradable: bool
    sector_id: str | None
    sector_name: str | None
    industry_id: str | None
    industry_name: str | None
    sub_industry: str | None
    classification_provider: str | None
    classification_version: str | None
    effective_from: str
    last_verified_at: str
    provenance: dict[str, Any] = field(default_factory=dict)
    quality_flags: tuple[str, ...] = ()

    @property
    def asset_id(self) -> str:
        return self.symbol

    @classmethod
    def from_quote_row(cls, row: dict[str, Any], provider: str) -> "SymbolMaster":
        has_sector, has_industry, has_exchange = bool(row.get("sector")), bool(row.get("industry")), bool(row.get("exchange"))
        # Mirrors backend/feature_store.py's own convention exactly: a missing quote_type
        # becomes "" (never a fabricated "EQUITY" default) so unknown-type coverage is honest.
        security_type = str(row.get("quote_type") or "").upper()
        has_security_type = bool(security_type)
        quality: list[str] = []
        if not has_sector:
            quality.append("sector_" + QualityFlag.MISSING)
        if not has_industry:
            quality.append("industry_" + QualityFlag.MISSING)
        if not has_exchange:
            quality.append("exchange_" + QualityFlag.MISSING)
        if not has_security_type:
            quality.append("security_type_" + QualityFlag.MISSING)
        fetched = row.get("quote_fetched_at") or now_iso()
        return cls(
            symbol=row["symbol"], provider_symbol=row.get("provider_symbol", row["symbol"]),
            name=row.get("name"), exchange=row.get("exchange"), primary_exchange=row.get("exchange"),
            security_type=security_type,
            active=True, tradable=True,
            sector_id=row.get("sector"), sector_name=row.get("sector"),
            industry_id=row.get("industry"), industry_name=row.get("industry"),
            sub_industry=None,
            classification_provider=provider if (has_sector or has_industry) else None, classification_version=None,
            effective_from=fetched, last_verified_at=fetched,
            provenance={"quote_source": row.get("quote_source")}, quality_flags=tuple(quality),
        )

    def coverage_flags(self) -> dict[str, bool]:
        """Per-dimension "is this symbol classified" booleans, for aggregate coverage ratios.
        Never infers a value from the ticker spelling or from ETF-name similarity -- a
        dimension counts as covered only when a classification provider actually supplied it."""
        return {
            "sector": self.sector_name is not None,
            "industry": self.industry_name is not None,
            "exchange": self.exchange is not None,
            "security_type": self.security_type != "",
        }


def build_symbol_masters(quotes: list[dict[str, Any]], provider: str) -> list[SymbolMaster]:
    return [SymbolMaster.from_quote_row(row, provider) for row in quotes]


def classification_coverage(masters: list[SymbolMaster]) -> dict[str, float | None]:
    """Fraction of `masters` with each dimension actually classified -- the canonical
    coverage metric Section 7/"Expose classification coverage" asks for. `None` (not 0.0)
    when there is nothing to report, so an empty scan is never rendered as "0% coverage"."""
    dimensions = ("sector", "industry", "exchange", "security_type")
    if not masters:
        return {dimension: None for dimension in dimensions}
    totals = dict.fromkeys(dimensions, 0)
    for master in masters:
        flags = master.coverage_flags()
        for dimension in dimensions:
            totals[dimension] += flags[dimension]
    return {dimension: round(totals[dimension] / len(masters), 4) for dimension in dimensions}


@dataclass(frozen=True)
class ProvenanceEnvelope:
    """Shared timing/source fields every observed-data object carries."""
    market_timestamp: str | None
    received_at: str
    normalized_at: str | None
    provider: str
    feed: str | None
    freshness: str
    provenance: dict[str, Any] = field(default_factory=dict)
    quality: tuple[str, ...] = ()


@dataclass(frozen=True)
class QuoteSnapshot:
    envelope: ProvenanceEnvelope
    symbol: str
    price: float | None
    change_percent: float | None
    volume: float | None
    avg_volume: float | None
    bid: float | None = None
    ask: float | None = None

    @classmethod
    def from_quote_row(cls, row: dict[str, Any], provider: str, feed: str | None = None) -> "QuoteSnapshot":
        received = now_iso()
        quality = () if row.get("price") is not None else (QualityFlag.MISSING,)
        return cls(
            envelope=ProvenanceEnvelope(
                market_timestamp=row.get("last_trade_at"), received_at=received, normalized_at=received,
                provider=provider, feed=feed or row.get("quote_source"),
                freshness="live" if row.get("last_trade_at") else "unknown",
                provenance={"quote_source": row.get("quote_source")}, quality=quality,
            ),
            symbol=row["symbol"], price=row.get("price"), change_percent=row.get("change_percent"),
            volume=row.get("volume"), avg_volume=row.get("avg_volume"), bid=row.get("bid"), ask=row.get("ask"),
        )


@dataclass(frozen=True)
class TradeEvent:
    """One normalized trade print from a streaming feed (e.g. Alpaca `t` messages)."""
    envelope: ProvenanceEnvelope
    symbol: str
    price: float
    size: float
    sequence: int | None = None


@dataclass(frozen=True)
class Bar:
    """Canonical OHLCV bar. `to_runtime_bar`/`from_runtime_bar` convert to the
    existing `schemas.Bar` that setup evaluators and the chart already use —
    that dataclass is unchanged; this is a superset with provenance attached."""
    envelope: ProvenanceEnvelope
    symbol: str
    timeframe: str
    open: float
    high: float
    low: float
    close: float
    volume: float
    is_partial: bool
    is_adjusted: bool = True
    revision: int = 0

    def to_runtime_bar(self) -> RuntimeBar:
        return RuntimeBar(self.envelope.market_timestamp, self.open, self.high, self.low, self.close, self.volume, self.is_partial)

    @classmethod
    def from_runtime_bar(cls, bar: RuntimeBar, symbol: str, timeframe: str, provider: str, feed: str | None = None, revision: int = 0) -> "Bar":
        received = now_iso()
        return cls(
            envelope=ProvenanceEnvelope(
                market_timestamp=bar.timestamp, received_at=received, normalized_at=received,
                provider=provider, feed=feed, freshness="partial" if bar.is_partial_bar else "closed",
                quality=(QualityFlag.PARTIAL,) if bar.is_partial_bar else (),
            ),
            symbol=symbol, timeframe=timeframe, open=bar.open, high=bar.high, low=bar.low, close=bar.close,
            volume=bar.volume, is_partial=bar.is_partial_bar, revision=revision,
        )


@dataclass(frozen=True)
class FeatureSnapshot:
    """One symbol's row in the cross-sectional feature table (`backend/feature_store.py`).
    Values are `None`, with a quality flag, rather than estimated — see module docstring."""
    envelope: ProvenanceEnvelope
    symbol: str
    features: dict[str, float | None]

    def get(self, name: str) -> float | None:
        return self.features.get(name)


@dataclass(frozen=True)
class MarketContextSnapshot:
    envelope: ProvenanceEnvelope
    regime_label: str
    regime_score: int
    breadth: dict[str, Any]
    sample_size: int
    sample_scope: str


@dataclass(frozen=True)
class ProviderHealth:
    provider: str
    feed: str | None
    configured: bool
    connected: bool
    last_success_at: str | None
    last_error_at: str | None
    last_error: str | None
    consecutive_failures: int
    as_of: str = field(default_factory=now_iso)

    @classmethod
    def from_status_dict(cls, provider: str, status: dict[str, Any], channel: str = "bars") -> "ProviderHealth":
        """Adapts the existing ad-hoc `.status()` dicts (YahooProvider, AlpacaProvider)
        without changing them — those dicts stay the wire format `/api/status` already ships."""
        channel_status = status.get(channel, status) if isinstance(status.get(channel), dict) else status
        return cls(
            provider=provider, feed=status.get("feed"), configured=bool(status.get("configured", True)),
            connected=bool(status.get("connected", channel_status.get("last_success_at") is not None)),
            last_success_at=channel_status.get("last_success_at"), last_error_at=channel_status.get("last_error_at"),
            last_error=channel_status.get("last_error"), consecutive_failures=int(channel_status.get("consecutive_failures", 0) or 0),
        )


@dataclass(frozen=True)
class ClassificationSnapshot:
    symbol: str
    taxonomy: str
    sector: str | None
    industry: str | None
    sub_industry: str | None
    provider: str
    effective_from: str
    confidence: float
    as_of: str = field(default_factory=now_iso)
