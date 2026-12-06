"""FeatureSnapshot: the immutable, atomically-published current-market feature table
(2.9, Phase 2).

This is the primary architectural object queries operate on. A query (filter, sort,
multi-sort, groupby, Scan DSL) must never call a provider, never download history, and
never recompute a rolling indicator interactively -- it only ever reads an already-
published `Snapshot`. All history-dependent computation happens once, in
`build_snapshot()`, from bar data the CALLER already fetched (e.g. a two-stage scan's
`quotes`/`bars_by_symbol`) -- this module never fetches anything itself.

Reuses, not duplicates:
  - `backend/data_contracts.py` (`ProvenanceEnvelope`, `SymbolMaster`,
    `build_symbol_masters`) for identity/classification/provenance -- this module adds
    no second classification scheme.
  - `backend/indicators.py` (sma/ema/rsi/macd/atr/adx/percent_return/percentile_rank)
    for every indicator computation -- no duplicate RSI/MACD/ADX implementation here.
  - `backend/intraday.py::time_of_day_rvol`/`session_vwap` for intraday-only fields.
  - `backend/filters.py` (`Clause`/`parse_filter`/`evaluate`) for the Scan DSL, compiled
    against this module's field vocabulary instead of the scan-result row vocabulary.

Missing is not zero, unknown is not a fabricated classification -- the same discipline
as `backend/data_contracts.py::SymbolMaster` and this cycle's provider-fabrication
fixes. A feature that cannot be computed for a symbol (insufficient history, provider
doesn't supply the input, timeframe too coarse) is `None`, with the reason visible via
`quality_flags`, never a fabricated number.
"""
from __future__ import annotations

import math
import threading
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Callable, Iterable, Mapping, Sequence

from . import indicators as ind
from .data_contracts import ProvenanceEnvelope, QualityFlag, SymbolMaster, build_symbol_masters, is_derivative_listing, now_iso
from .intraday import time_of_day_rvol
from .schemas import Bar, parse_utc

SCHEMA_VERSION = "1.0.0"

# Tolerance for "near HOD/LOD" style features -- defined once, here, not buried in UI
# code (Section 12's explicit instruction).
NEAR_LEVEL_TOLERANCE_PCT = 0.5  # within 0.5% counts as "near"

INTRADAY_TIMEFRAMES = {"1m", "2m", "3m", "5m", "10m", "15m", "30m"}

# Conventional US market-cap bands, in dollars. Defined once here rather than in UI or
# filter code so every caller bands a symbol the same way. A symbol whose market cap the
# provider does not supply (ETFs, verified live) gets cap_tier None -- not "nano".
CAP_TIERS: tuple[tuple[str, float], ...] = (
    ("mega", 200e9), ("large", 10e9), ("mid", 2e9), ("small", 300e6), ("micro", 50e6),
)


def cap_tier_for(market_cap: float | None) -> str | None:
    if market_cap is None or market_cap <= 0:
        return None
    for name, floor in CAP_TIERS:
        if market_cap >= floor:
            return name
    return "nano"


# ---------------------------------------------------------------------------
# Feature registry -- a canonical metadata table instead of scattered string
# literals (Section 4). Every field this module can actually compute is registered
# here; nothing is computed that isn't registered, and nothing is registered that
# isn't computed (see tests/test_feature_snapshot.py::test_registry_matches_builder_output).
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class FeatureDescriptor:
    feature_id: str
    family: str
    dtype: str  # "float" | "bool" | "str" | "int"
    source: str  # "quote" | "bars" | "derived" | "rs" | "classification"
    required_inputs: tuple[str, ...]
    provider_requirements: tuple[str, ...]
    timeframe: str  # the bar timeframe the feature is computed from, or "any"
    bar_type: str
    nullable: bool
    incremental_capable: bool
    feature_version: str = "1.0.0"


def _fd(feature_id, family, dtype, source, required_inputs=(), provider_requirements=(),
        timeframe="1d", bar_type="ohlc", nullable=True, incremental_capable=False) -> FeatureDescriptor:
    return FeatureDescriptor(feature_id, family, dtype, source, tuple(required_inputs),
                              tuple(provider_requirements), timeframe, bar_type, nullable, incremental_capable)


_REGISTRY_ENTRIES = [
    # identity
    _fd("asset_id", "identity", "str", "classification", nullable=False),
    _fd("symbol", "identity", "str", "classification", nullable=False),
    _fd("name", "identity", "str", "classification"),
    _fd("exchange", "identity", "str", "classification"),
    _fd("primary_exchange", "identity", "str", "classification"),
    _fd("security_type", "identity", "str", "classification"),
    _fd("sector", "identity", "str", "classification"),
    _fd("industry", "identity", "str", "classification"),
    # price
    _fd("last", "price", "float", "quote", nullable=False, incremental_capable=True),
    # bars_or_quote: computed from bars when this symbol was detail-scanned, otherwise
    # taken from the provider's own quote fields (see `feature_tier` on every row).
    _fd("previous_close", "price", "float", "bars_or_quote"),
    _fd("session_open", "price", "float", "bars_or_quote"),
    _fd("session_high", "price", "float", "bars_or_quote", incremental_capable=True),
    _fd("session_low", "price", "float", "bars_or_quote", incremental_capable=True),
    _fd("change_pct", "price", "float", "derived", ("last", "previous_close")),
    _fd("change_dollar", "price", "float", "derived", ("last", "previous_close")),
    _fd("from_open_pct", "price", "float", "derived", ("last", "session_open")),
    _fd("from_open_dollar", "price", "float", "derived", ("last", "session_open")),
    _fd("gap_pct", "price", "float", "derived", ("session_open", "previous_close")),
    _fd("is_derivative", "identity", "bool", "classification"),
    # activity
    _fd("volume", "activity", "float", "quote", incremental_capable=True),
    _fd("avg_volume", "activity", "float", "quote"),
    _fd("rel_volume", "activity", "float", "derived", ("volume", "avg_volume")),
    _fd("dollar_volume", "activity", "float", "derived", ("last", "volume")),
    _fd("market_cap", "identity", "float", "quote"),
    _fd("cap_tier", "identity", "str", "derived", ("market_cap",)),
    _fd("tod_rvol", "activity", "float", "derived", ("volume",), timeframe="intraday"),
    # Session-time aware volume: today's volume vs the volume an average day has traded BY
    # THIS TIME, from a generic U-shaped US-equity intraday profile (an assumption, not this
    # symbol's own profile -- tod_rvol is that, but only for detail-scanned intraday rows).
    _fd("session_elapsed_pct", "activity", "float", "derived"),
    _fd("rvol_pace", "activity", "float", "derived", ("volume", "avg_volume", "session_elapsed_pct")),
    _fd("bar_rvol_1m", "activity", "float", "bars", provider_requirements=("1m_bars",), timeframe="1m"),
    _fd("bar_rvol_5m", "activity", "float", "bars", provider_requirements=("5m_bars",), timeframe="5m"),
    _fd("dollar_rvol", "activity", "float", "derived", provider_requirements=("trade_stream",)),
    _fd("trade_count", "activity", "float", "bars", provider_requirements=("trade_stream",)),
    _fd("trade_rate", "activity", "float", "derived", provider_requirements=("trade_stream",)),
    _fd("quote_rate", "activity", "float", "derived", provider_requirements=("quote_stream",)),
    # volatility
    _fd("atr14", "volatility", "float", "bars"),
    _fd("atr_pct", "volatility", "float", "derived", ("atr14", "last")),
    _fd("session_range_pct", "volatility", "float", "derived", ("session_high", "session_low", "last")),
    _fd("realized_volatility", "volatility", "float", "bars"),
    # trend
    _fd("sma20", "trend", "float", "bars"), _fd("sma50", "trend", "float", "bars_or_quote"),
    _fd("sma100", "trend", "float", "bars"), _fd("sma200", "trend", "float", "bars_or_quote"),
    _fd("ema20", "trend", "float", "bars"), _fd("ema50", "trend", "float", "bars"),
    _fd("dist_sma20_pct", "trend", "float", "derived", ("sma20", "last")),
    _fd("dist_sma50_pct", "trend", "float", "derived", ("sma50", "last")),
    _fd("dist_sma100_pct", "trend", "float", "derived", ("sma100", "last")),
    _fd("dist_sma200_pct", "trend", "float", "derived", ("sma200", "last")),
    _fd("dist_ema20_pct", "trend", "float", "derived", ("ema20", "last")),
    _fd("dist_ema50_pct", "trend", "float", "derived", ("ema50", "last")),
    _fd("trend_state", "trend", "str", "derived", ("last", "sma50", "sma200")),
    _fd("high_52w", "trend", "float", "bars_or_quote"), _fd("low_52w", "trend", "float", "bars_or_quote"),
    _fd("dist_52w_high_pct", "trend", "float", "derived", ("high_52w", "last")),
    _fd("dist_52w_low_pct", "trend", "float", "derived", ("low_52w", "last")),
    # momentum
    _fd("rsi14", "momentum", "float", "bars"),
    _fd("adx14", "momentum", "float", "bars"),
    _fd("macd_hist", "momentum", "float", "bars"),
    _fd("vwap", "momentum", "float", "bars", timeframe="intraday", provider_requirements=("intraday_bars",)),
    _fd("dist_vwap_pct", "momentum", "float", "derived", ("vwap", "last"), timeframe="intraday"),
    # velocity (intraday only; capability-gated, never fabricated on daily-only data)
    _fd("return_1m", "velocity", "float", "bars", timeframe="1m", provider_requirements=("1m_bars",)),
    _fd("return_5m", "velocity", "float", "bars", timeframe="5m", provider_requirements=("5m_bars",)),
    _fd("return_15m", "velocity", "float", "bars", timeframe="15m", provider_requirements=("15m_bars",)),
    _fd("return_30m", "velocity", "float", "bars", timeframe="30m", provider_requirements=("30m_bars",)),
    _fd("return_60m", "velocity", "float", "bars", timeframe="60m", provider_requirements=("60m_bars",)),
    # levels
    _fd("distance_hod_pct", "levels", "float", "derived", ("session_high", "last")),
    _fd("distance_lod_pct", "levels", "float", "derived", ("session_low", "last")),
    _fd("is_new_hod", "levels", "bool", "derived", ("last", "session_high")),
    _fd("is_new_lod", "levels", "bool", "derived", ("last", "session_low")),
    _fd("is_new_20d_high", "levels", "bool", "bars"), _fd("is_new_20d_low", "levels", "bool", "bars"),
    _fd("is_new_52w_high", "levels", "bool", "bars_or_quote"), _fd("is_new_52w_low", "levels", "bool", "bars_or_quote"),
    # where the last price sits in today's range: 0 = at the low, 1 = at the high
    _fd("range_position", "levels", "float", "derived", ("last", "session_high", "session_low")),
    # share of today's opening gap still held: 100 = all of it, 0 = gap filled, <0 = reversed
    _fd("gap_held_pct", "levels", "float", "derived", ("last", "session_open", "previous_close")),
    # 0-100 descriptive trend-day score (see trend_day_scores); not a forecast
    _fd("trend_up_score", "score", "float", "derived", ("from_open_pct", "range_position")),
    _fd("trend_down_score", "score", "float", "derived", ("from_open_pct", "range_position")),
    # leadership / RS
    _fd("rs_market", "leadership", "float", "rs"),
    _fd("rs_sector", "leadership", "float", "rs"),
    _fd("rs_industry", "leadership", "float", "rs"),
    _fd("rs_percentile", "leadership", "float", "rs"),
    # Multi-horizon RS rating, 1-99, over the whole market from the cached daily-close
    # history tier (backend/close_history.py). Balanced-horizon method adapted from
    # xang1234/stock-screener (Apache-2.0): per-horizon percentile ratings over
    # 21/63/126/189/252 completed sessions, weighted 0.20/0.30/0.20/0.15/0.15, then the
    # weighted sum ranked again. An independent construction, NOT the official IBD rating.
    _fd("rs_rating_market", "leadership", "float", "history", provider_requirements=("daily_close_history",)),
    # 12-month leadership for the WHOLE market, from the quote sweep. Deliberately separate
    # fields from rs_market/rs_percentile above, which are a 20-bar excess return that only
    # the detail-scanned tier has: two different horizons must never share one field.
    _fd("return_52w_pct", "leadership", "float", "quote"),
    _fd("rs_52w_rank", "leadership", "float", "derived", ("return_52w_pct",)),
    _fd("rs_52w_sector_rank", "leadership", "float", "derived", ("return_52w_pct", "sector")),
    _fd("rs_52w_industry_rank", "leadership", "float", "derived", ("return_52w_pct", "industry")),
    # quality
    _fd("freshness", "quality", "str", "derived", nullable=False),
    _fd("stale", "quality", "bool", "derived", nullable=False),
    _fd("feature_tier", "quality", "str", "derived", nullable=False),
]
FEATURE_REGISTRY: Mapping[str, FeatureDescriptor] = MappingProxyType({d.feature_id: d for d in _REGISTRY_ENTRIES})


# ---------------------------------------------------------------------------
# Immutable row / snapshot metadata types
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class CoverageMetric:
    valid: int
    eligible: int

    @property
    def ratio(self) -> float | None:
        return round(self.valid / self.eligible, 4) if self.eligible else None

    def to_dict(self) -> dict[str, Any]:
        return {"valid": self.valid, "eligible": self.eligible, "ratio": self.ratio}


@dataclass(frozen=True, slots=True)
class SnapshotMetadata:
    snapshot_id: str
    schema_version: str
    feature_version: str
    created_at: str
    market_as_of: str | None
    provider_set: tuple[str, ...]
    symbol_count: int
    coverage: Mapping[str, CoverageMetric]

    def to_dict(self) -> dict[str, Any]:
        return {
            "snapshot_id": self.snapshot_id, "schema_version": self.schema_version,
            "feature_version": self.feature_version, "created_at": self.created_at,
            "market_as_of": self.market_as_of, "provider_set": list(self.provider_set),
            "symbol_count": self.symbol_count,
            "coverage": {key: metric.to_dict() for key, metric in self.coverage.items()},
        }


@dataclass(frozen=True, slots=True)
class FeatureRow:
    """One symbol's row. `features` is a `MappingProxyType` over a plain dict built
    once and never mutated after construction -- publishing a snapshot never risks a
    caller holding a reference to a dict that changes underneath them later."""
    symbol: str
    asset_id: str
    envelope: ProvenanceEnvelope
    features: Mapping[str, Any]

    def get(self, feature_id: str) -> Any:
        return self.features.get(feature_id)

    def to_dict(self, fields: Sequence[str] | None = None) -> dict[str, Any]:
        if fields is None:
            return {"symbol": self.symbol, "asset_id": self.asset_id, **dict(self.features)}
        return {"symbol": self.symbol, "asset_id": self.asset_id, **{f: self.features.get(f) for f in fields}}


@dataclass(frozen=True, slots=True)
class Snapshot:
    metadata: SnapshotMetadata
    rows: tuple[FeatureRow, ...]
    _index: Mapping[str, int]
    # Sector/industry RS ranking (backend/group_rank.py); None without the history tier.
    groups: Mapping[str, Any] | None = None
    # Whole-market breadth with history (backend/market_breadth.py); None without the tier.
    breadth: Mapping[str, Any] | None = None

    def row_for(self, symbol: str) -> FeatureRow | None:
        position = self._index.get(symbol)
        return self.rows[position] if position is not None else None

    def __len__(self) -> int:
        return len(self.rows)

    def field_coverage(self) -> dict[str, dict[str, Any]]:
        """How many rows actually carry a real value for each registered field.

        This is the honest answer to "does this snapshot know X?" -- a field at 0.0
        coverage is absent data, not zero-valued data, and the distinction is what stops
        a ranking being built on nothing. Used by /api/feature-snapshot and by
        tools/live_diagnostics.py."""
        total = len(self.rows)
        coverage: dict[str, dict[str, Any]] = {}
        for feature_id in FEATURE_REGISTRY:
            present = sum(1 for row in self.rows if row.get(feature_id) is not None)
            coverage[feature_id] = {
                "present": present,
                "total": total,
                "ratio": round(present / total, 6) if total else 0.0,
            }
        return coverage


# A percentage change is only meaningful against a denominator that is a real price.
# US listed securities quote to $0.0001 at the finest; anything below that is provider
# junk, not a price. Observed live: Yahoo reported previousClose ~1.7e-14 for BSMA,
# which turned into a "+1.5e17%" gain that ranked #1 in two hot lists. Guarding only
# `== 0` does not catch it -- the result is a finite float, so an is-finite check
# passes it through. An unmeasurable change is unknown (None), never a huge number.
MIN_PRICE_DENOMINATOR = 1e-4


def _safe_ratio(numerator: float | None, denominator: float | None) -> float | None:
    """`change_pct`-style ratio: never emits inf/nan, never divides by a zero, missing,
    or non-price denominator -- see canonical formulas in the module docstring."""
    return _pct_diff(numerator, denominator)


def _pct_diff(a: float | None, b: float | None) -> float | None:
    if a is None or b is None or abs(b) < MIN_PRICE_DENOMINATOR:
        return None
    return 100.0 * (a / b - 1.0)


MIN_RANK_SAMPLE = 5  # fewer values than this and a percentile is noise, not a rank


def mid_rank_percentiles(values_by_symbol: Mapping[str, float]) -> dict[str, float]:
    """0-100 percentile of each value within the given set, using the same mid-rank
    definition as `indicators.percentile_rank` -- (below + 0.5 * equal) / n -- so ties
    share a rank and results match it exactly.

    Sorted once, then two binary searches per value: O(n log n). Calling
    `percentile_rank` once per row is O(n^2), which is fine over the ~25 detail-scanned
    rows but ~160 million comparisons over a 12,700-row full-market snapshot."""
    ordered = sorted(values_by_symbol.values())
    n = len(ordered)
    if not n:
        return {}
    ranks: dict[str, float] = {}
    for symbol, value in values_by_symbol.items():
        below = bisect_left(ordered, value)
        equal = bisect_right(ordered, value) - below
        ranks[symbol] = round((below + 0.5 * equal) / n * 100.0, 2)
    return ranks


# Balanced-horizon RS rating (adapted from xang1234/stock-screener, Apache-2.0,
# domain/relative_strength/calculator.py "balanced-horizon-percentile-v2").
RS_RATING_HORIZONS = ((21, 0.20), (63, 0.30), (126, 0.20), (189, 0.15), (252, 0.15))


def percentile_ratings_1_99(values_by_symbol: Mapping[str, float]) -> dict[str, int]:
    """1..99 rating from the average (tie-shared) 1-based ascending rank:
    1 + floor(98 * (rank - 1) / (n - 1) + 0.5). Needs at least MIN_RANK_SAMPLE values."""
    n = len(values_by_symbol)
    if n < MIN_RANK_SAMPLE:
        return {}
    ordered = sorted(values_by_symbol.values())
    out: dict[str, int] = {}
    for symbol, value in values_by_symbol.items():
        below = bisect_left(ordered, value)
        equal = bisect_right(ordered, value) - below
        average_rank = below + (equal + 1) / 2.0  # 1-based, ties share the mean rank
        out[symbol] = int(1 + math.floor(98.0 * (average_rank - 1.0) / (n - 1) + 0.5))
    return out


def balanced_rs_ratings(daily_closes: Mapping[str, Sequence[float]], symbols: Iterable[str]) -> dict[str, float]:
    """Whole-market RS rating. Only symbols with every horizon available take part; a
    younger listing gets no rating (unknown), never a low one. Ranking raw returns is
    identical to ranking excess returns over one benchmark, which is a constant shift."""
    per_horizon: dict[int, dict[str, float]] = {h: {} for h, _ in RS_RATING_HORIZONS}
    longest = max(h for h, _ in RS_RATING_HORIZONS)
    for symbol in symbols:
        closes = daily_closes.get(symbol)
        if not closes or len(closes) <= longest:
            continue
        for horizon, _ in RS_RATING_HORIZONS:
            base = closes[-1 - horizon]
            if base <= 0:
                break
            per_horizon[horizon][symbol] = closes[-1] / base - 1.0
    eligible = set.intersection(*(set(v) for v in per_horizon.values())) if per_horizon else set()
    if len(eligible) < MIN_RANK_SAMPLE:
        return {}
    composite: dict[str, float] = {s: 0.0 for s in eligible}
    for horizon, weight in RS_RATING_HORIZONS:
        ratings = percentile_ratings_1_99({s: per_horizon[horizon][s] for s in eligible})
        for symbol, rating in ratings.items():
            composite[symbol] += weight * rating
    return {s: float(r) for s, r in percentile_ratings_1_99(composite).items()}


def _quote_float(quote: dict[str, Any] | None, key: str) -> float | None:
    """Reads one numeric field off a quote row. Absent/None stays None -- missing is
    never coerced to 0.0 here (the providers themselves already stopped doing that)."""
    if not quote:
        return None
    value = quote.get(key)
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


# Cumulative share of a regular session's volume traded after N minutes, for a generic
# US-equity day (heavy open, quiet midday, heavy close). A published-shape ASSUMPTION used
# only to put a partial day's volume on a full-day scale; per-symbol profiles need
# intraday history (tod_rvol). Points are (minute, cumulative fraction), linear between.
INTRADAY_VOLUME_PROFILE: tuple[tuple[int, float], ...] = (
    (0, 0.0), (15, 0.08), (30, 0.13), (60, 0.21), (90, 0.28), (120, 0.34), (150, 0.40), (180, 0.45),
    (210, 0.50), (240, 0.55), (270, 0.61), (300, 0.67), (330, 0.74), (360, 0.83), (375, 0.89), (390, 1.0),
)
MIN_PACE_MINUTES = 15  # before this the opening auction dominates; pace is left unknown


def cumulative_volume_share(minutes: float, session_minutes: float = 390.0) -> float:
    scaled = max(0.0, min(390.0, minutes * 390.0 / session_minutes)) if session_minutes > 0 else 390.0
    for (m0, f0), (m1, f1) in zip(INTRADAY_VOLUME_PROFILE, INTRADAY_VOLUME_PROFILE[1:]):
        if scaled <= m1:
            return f0 + (f1 - f0) * (scaled - m0) / (m1 - m0)
    return 1.0


_PROGRESS_CACHE: dict[str, dict[str, Any]] = {}


def session_progress(market_as_of: str) -> dict[str, Any]:
    """How far through the regular session the snapshot's quotes are. Outside regular hours
    the quotes describe the last COMPLETED session, so it counts as 100% elapsed."""
    cached = _PROGRESS_CACHE.get(market_as_of)
    if cached is not None:
        return cached
    from .market_calendar import market_session, session_bounds, NY
    out: dict[str, Any] = {"session": "unknown", "elapsed_pct": None, "minutes": None, "session_minutes": None}
    try:
        now = parse_utc(market_as_of)
    except (TypeError, ValueError):
        return out
    state = market_session(now)
    bounds = session_bounds(now.astimezone(NY).date())
    session_minutes = (bounds[1] - bounds[0]).total_seconds() / 60.0 if bounds else 390.0
    if state == "regular" and bounds:
        minutes = (now - bounds[0]).total_seconds() / 60.0
        out = {"session": state, "elapsed_pct": round(100.0 * minutes / session_minutes, 2), "minutes": round(minutes, 1), "session_minutes": session_minutes}
    else:
        out = {"session": state, "elapsed_pct": 100.0, "minutes": session_minutes, "session_minutes": session_minutes}
    if len(_PROGRESS_CACHE) > 256:
        _PROGRESS_CACHE.clear()
    _PROGRESS_CACHE[market_as_of] = out
    return out


def _rvol_pace(volume: float | None, avg_volume: float | None, progress: Mapping[str, Any]) -> float | None:
    minutes, session_minutes = progress.get("minutes"), progress.get("session_minutes")
    if volume is None or not avg_volume or minutes is None or minutes < MIN_PACE_MINUTES:
        return None
    share = cumulative_volume_share(minutes, session_minutes or 390.0)
    return round(volume / (avg_volume * share), 3) if share > 0 else None


def _range_position(last: float | None, high: float | None, low: float | None) -> float | None:
    if last is None or high is None or low is None or high <= low:
        return None
    return round(max(0.0, min(1.0, (last - low) / (high - low))), 4)


GAP_HELD_MIN_GAP_PCT = 1.0  # smaller gaps are noise; "held" is undefined for them


def _gap_held_pct(last: float | None, session_open: float | None, previous_close: float | None) -> float | None:
    if last is None or session_open is None or not previous_close:
        return None
    gap = session_open - previous_close
    if abs(gap) / previous_close * 100.0 < GAP_HELD_MIN_GAP_PCT:
        return None
    return round(100.0 * (last - previous_close) / gap, 2)


def _clip01(value: float) -> float:
    return max(0.0, min(1.0, value))


# (weight, component) -- a trend day in the classic intraday sense: away from the open in
# one direction, pinned to that end of the range, on above-normal volume for the time of
# day, in a stock that is already a multi-month leader (laggard, for the short side) and
# on the right side of its 50/200-day averages. Fixed a priori; NOT fitted to outcomes and
# not tested as a forecast -- a ranking aid for what to look at.
TREND_SCORE_WEIGHTS = {"from_open": 25, "range_position": 25, "volume_pace": 20, "change": 10, "rs_rating": 10, "daily_trend": 10}
TREND_SCORE_MIN_WEIGHT = 60  # less than this much of the score known -> score unknown


def trend_score_components(features: Mapping[str, Any], direction: int) -> dict[str, float | None]:
    """Each component's 0..1 credit for one direction (+1 up, -1 down); None = unknown."""
    from_open, position = features.get("from_open_pct"), features.get("range_position")
    pace = features.get("rvol_pace") if features.get("rvol_pace") is not None else features.get("tod_rvol")
    change, rating, state = features.get("change_pct"), features.get("rs_rating_market"), features.get("trend_state")
    return {
        "from_open": None if from_open is None else _clip01(direction * from_open / 3.0),
        "range_position": None if position is None else _clip01(((position if direction > 0 else 1.0 - position) - 0.5) / 0.45),
        "volume_pace": None if pace is None else _clip01((pace - 1.0) / 2.0),
        "change": None if change is None else _clip01(direction * change / 5.0),
        "rs_rating": None if rating is None else _clip01((rating - 50.0) / 40.0 if direction > 0 else (50.0 - rating) / 40.0),
        "daily_trend": None if state in (None, "UNKNOWN") else 1.0 if state == ("UP" if direction > 0 else "DOWN") else 0.5 if state == "MIXED" else 0.0,
    }


def trend_day_scores(features: Mapping[str, Any]) -> tuple[float | None, float | None]:
    out = []
    for direction in (1, -1):
        parts = trend_score_components(features, direction)
        if parts["from_open"] is None or parts["range_position"] is None:
            out.append(None)
            continue
        known = {k: v for k, v in parts.items() if v is not None}
        weight = sum(TREND_SCORE_WEIGHTS[k] for k in known)
        out.append(None if weight < TREND_SCORE_MIN_WEIGHT else round(100.0 * sum(TREND_SCORE_WEIGHTS[k] * v for k, v in known.items()) / weight, 1))
    return out[0], out[1]


def _today_session(bars: list[Bar]) -> list[Bar]:
    from .intraday import session_bars
    try:
        return session_bars(bars)
    except (ValueError, IndexError):
        return []


def _prior_session_close(bars: list[Bar]) -> float | None:
    """Close of the last regular-session bar before today's session (sub-daily bars)."""
    from .intraday import SESSION_CLOSE, SESSION_OPEN
    from .market_calendar import NY
    try:
        today = parse_utc(bars[-1].timestamp).astimezone(NY).date()
        for bar in reversed(bars):
            local = parse_utc(bar.timestamp).astimezone(NY)
            if local.date() < today and SESSION_OPEN <= local.time() < SESSION_CLOSE:
                return bar.close
    except (ValueError, IndexError):
        return None
    return None


def _compute_row_features(symbol: str, master: SymbolMaster, quote: dict[str, Any] | None,
                           bars: list[Bar] | None, timeframe: str, spy_bars: list[Bar] | None,
                           group_returns: Mapping[str, list[float]], market_as_of: str,
                           rs_closes: Sequence[float] | None = None,
                           spy_rs_closes: Sequence[float] | None = None) -> tuple[dict[str, Any], list[str]]:
    features: dict[str, Any] = {}
    quality_flags: list[str] = []
    closes = [b.close for b in bars] if bars else []
    highs = [b.high for b in bars] if bars else []
    lows = [b.low for b in bars] if bars else []
    # Sub-daily bars (5m/15m/1h) describe minutes, not days. Day-level fields (previous
    # close, today's open/high/low, 20-day/52-week levels, 50/100/200-day averages) must
    # never be read off the last 5-minute bar: before this they were, so after an intraday
    # scan a detail-scanned row's change_pct was a 5-minute return and its "52-week high"
    # the max of a few days of 5m bars. Those fields now come from the quote, or from the
    # bars of today's regular session; the per-bar indicators keep the bar timeframe.
    daily_bars = bool(bars) and timeframe == "1d"
    session = _today_session(bars) if bars and not daily_bars else []
    day_closes = closes if daily_bars else []
    day_highs = highs if daily_bars else []
    day_lows = lows if daily_bars else []

    # identity
    features["asset_id"] = master.asset_id
    features["symbol"] = master.symbol
    features["name"] = master.name
    features["exchange"] = master.exchange
    features["primary_exchange"] = master.primary_exchange
    features["security_type"] = master.security_type or None
    features["is_derivative"] = is_derivative_listing(master.symbol, master.name)
    features["sector"] = master.sector_name
    features["industry"] = master.industry_name

    # price
    last = float(quote["price"]) if quote and quote.get("price") is not None else (closes[-1] if closes else None)
    previous_close = closes[-2] if daily_bars and len(closes) >= 2 else None
    if previous_close is None:
        # No bars for this symbol -- the quote-sweep-only tier, which is ~99% of a
        # full-market snapshot (only `max_candidates` symbols ever get a detail bar
        # fetch). Prefer the provider's own reported previous close; fall back to
        # reconstructing it from its reported change. Both are the provider's own
        # numbers, not fabricated ones.
        previous_close = _quote_float(quote, "previous_close")
    if previous_close is None and quote and quote.get("price") is not None and quote.get("change_percent") is not None:
        quote_change_fraction = float(quote["change_percent"])
        if quote_change_fraction > -1.0:
            previous_close = float(quote["price"]) / (1.0 + quote_change_fraction)
    if previous_close is None and bars and not daily_bars:
        previous_close = _prior_session_close(bars)
    if daily_bars:
        session_open, session_high, session_low = bars[-1].open, bars[-1].high, bars[-1].low
    else:
        session_open = _quote_float(quote, "open")
        session_high = _quote_float(quote, "day_high")
        session_low = _quote_float(quote, "day_low")
        if session:
            session_open = session_open if session_open else session[0].open
            session_high = max([session_high or 0.0] + [b.high for b in session])
            session_low = min([v for v in [session_low] if v] + [b.low for b in session])
    # Yahoo reports open/high/low as 0 before a symbol's first trade of the day. A zero
    # price is unknown, not a price: it produced "Gap Down -100%" rows (live, 2026-12-03).
    session_open, session_high, session_low = (v if v is not None and v > 0 else None for v in (session_open, session_high, session_low))
    features.update(last=last, previous_close=previous_close, session_open=session_open,
                     session_high=session_high, session_low=session_low)
    features["change_pct"] = _pct_diff(last, previous_close)
    features["change_dollar"] = None if last is None or previous_close is None else last - previous_close
    features["from_open_pct"] = _pct_diff(last, session_open)
    features["from_open_dollar"] = None if last is None or session_open is None else last - session_open
    features["gap_pct"] = _pct_diff(session_open, previous_close)

    # activity
    if quote and quote.get("volume") is not None:
        volume = float(quote.get("volume"))
    elif daily_bars:
        volume = bars[-1].volume
    else:
        volume = float(sum(b.volume for b in session)) if session else None
    avg_volume = float(quote["avg_volume"]) if quote and quote.get("avg_volume") is not None else None
    features["volume"] = volume
    features["avg_volume"] = avg_volume
    market_cap = _quote_float(quote, "market_cap")
    features["market_cap"] = market_cap
    features["cap_tier"] = cap_tier_for(market_cap)
    features["dollar_volume"] = None if last is None or volume is None else last * volume
    # Today's volume vs the provider's average daily volume. While the session is open this
    # compares a PARTIAL day with full days, so it understates; it never overstates.
    features["rel_volume"] = round(volume / avg_volume, 4) if volume is not None and avg_volume else None
    progress = session_progress(market_as_of)
    features["session_elapsed_pct"] = progress["elapsed_pct"]
    features["rvol_pace"] = _rvol_pace(volume, avg_volume, progress)
    if timeframe in INTRADAY_TIMEFRAMES and bars:
        tod = time_of_day_rvol(bars)
        features["tod_rvol"] = tod["tod_rvol"] if tod else None
    else:
        features["tod_rvol"] = None
    for unsupported in ("bar_rvol_1m", "bar_rvol_5m", "dollar_rvol", "trade_count", "trade_rate", "quote_rate"):
        features[unsupported] = None  # capability-gated: no provider here supplies these across the whole universe

    # volatility
    atr14 = ind.average_true_range(highs, lows, closes) if len(closes) >= 15 else None
    features["atr14"] = atr14
    features["atr_pct"] = _safe_ratio(None, None) if atr14 is None or not last else round(100.0 * atr14 / last, 6)
    features["session_range_pct"] = None if not (session_high and session_low and last) else round(100.0 * (session_high - session_low) / last, 6)
    features["realized_volatility"] = ind.standard_deviation(closes, 20) if len(closes) >= 20 else None

    # trend
    sma20 = ind.sma(closes, 20)
    sma50, sma100, sma200 = (ind.sma(day_closes, p) for p in (50, 100, 200))
    # Locally-computed values always win. Only when this symbol has no bars at all
    # (quote-only tier) do the provider's own trailing averages stand in, so a
    # full-market snapshot can still answer "above/below the 50- and 200-day" for
    # every symbol instead of only for the detail-scanned handful. `feature_tier`
    # below records which of the two a row came from -- the two are computed
    # differently and must never be silently indistinguishable.
    if sma50 is None:
        sma50 = _quote_float(quote, "fifty_day_average")
    if sma200 is None:
        sma200 = _quote_float(quote, "two_hundred_day_average")
    ema20 = ind.ema_series(closes, 20)[-1] if len(closes) >= 20 else None
    ema50 = ind.ema_series(closes, 50)[-1] if len(closes) >= 50 else None
    features.update(sma20=sma20, sma50=sma50, sma100=sma100, sma200=sma200, ema20=ema20, ema50=ema50)
    features["dist_sma20_pct"] = _pct_diff(last, sma20)
    features["dist_sma50_pct"] = _pct_diff(last, sma50)
    features["dist_sma100_pct"] = _pct_diff(last, sma100)
    features["dist_sma200_pct"] = _pct_diff(last, sma200)
    features["dist_ema20_pct"] = _pct_diff(last, ema20)
    features["dist_ema50_pct"] = _pct_diff(last, ema50)
    if last is None or sma50 is None or sma200 is None:
        features["trend_state"] = "UNKNOWN"
    elif last > sma50 and last > sma200:
        features["trend_state"] = "UP"
    elif last < sma50 and last < sma200:
        features["trend_state"] = "DOWN"
    else:
        features["trend_state"] = "MIXED"
    high_52w = max(day_highs[-252:]) if len(day_highs) >= 5 else _quote_float(quote, "fifty_two_week_high")
    low_52w = min(day_lows[-252:]) if len(day_lows) >= 5 else _quote_float(quote, "fifty_two_week_low")
    features["high_52w"], features["low_52w"] = high_52w, low_52w
    features["dist_52w_high_pct"] = _pct_diff(last, high_52w)
    features["dist_52w_low_pct"] = _pct_diff(last, low_52w)

    # momentum
    features["rsi14"] = ind.rsi_series(closes)[-1] if len(closes) > 14 else None
    features["adx14"] = ind.average_directional_index(highs, lows, closes) if len(closes) >= 29 else None
    features["macd_hist"] = ind.macd_histogram(closes)[-1] if len(closes) >= 35 else None
    vwap_value = None
    if timeframe in INTRADAY_TIMEFRAMES and bars:
        from .intraday import session_vwap
        series = session_vwap(session)
        vwap_value = series[-1] if series else None
    features["vwap"] = vwap_value
    features["dist_vwap_pct"] = _pct_diff(last, vwap_value)

    # velocity -- only meaningful on intraday bars; None (capability-gated) otherwise
    for minutes, feature_id in ((1, "return_1m"), (5, "return_5m"), (15, "return_15m"), (30, "return_30m"), (60, "return_60m")):
        features[feature_id] = None
    if timeframe in INTRADAY_TIMEFRAMES and closes:
        step = {"1m": 1, "5m": 1, "15m": 1, "30m": 1}.get(timeframe)
        # Only compute the return whose horizon exactly matches this timeframe's own bar
        # spacing (e.g. a 5m-bar return_5m from 1 bar back) -- never interpolate across
        # timeframes that were never fetched.
        matching = {"1m": "return_1m", "5m": "return_5m", "15m": "return_15m", "30m": "return_30m"}.get(timeframe)
        if matching:
            features[matching] = ind.percent_return(closes, 1)
            if features[matching] is not None:
                features[matching] = round(features[matching] * 100.0, 6)

    # levels
    features["distance_hod_pct"] = _pct_diff(last, session_high)
    features["distance_lod_pct"] = _pct_diff(last, session_low)
    features["is_new_hod"] = None if last is None or session_high is None else bool(last >= session_high)
    features["is_new_lod"] = None if last is None or session_low is None else bool(last <= session_low)
    high_20d = max(day_highs[-20:]) if len(day_highs) >= 20 else None
    low_20d = min(day_lows[-20:]) if len(day_lows) >= 20 else None
    features["is_new_20d_high"] = None if last is None or high_20d is None else bool(last >= high_20d)
    features["is_new_20d_low"] = None if last is None or low_20d is None else bool(last <= low_20d)
    features["is_new_52w_high"] = None if last is None or high_52w is None else bool(last >= high_52w)
    features["is_new_52w_low"] = None if last is None or low_52w is None else bool(last <= low_52w)

    # leadership / RS -- transparent, vs SPY and vs an in-snapshot synthetic group.
    # With the daily-close history tier active, every row uses 20 completed DAILY
    # sessions (rs_closes/spy_rs_closes), whatever the scan timeframe, so one field never
    # mixes horizons; otherwise the legacy bar-tier definition applies unchanged.
    if rs_closes is not None or spy_rs_closes is not None:
        closes_for_rs = list(rs_closes or [])
        spy_closes = list(spy_rs_closes or [])
    else:
        closes_for_rs = closes
        spy_closes = [b.close for b in spy_bars] if spy_bars else []
    own_return = ind.percent_return(closes_for_rs, 20) if len(closes_for_rs) > 20 else None
    spy_return = ind.percent_return(spy_closes, 20) if len(spy_closes) > 20 else None
    features["rs_market"] = None if own_return is None or spy_return is None else round(own_return - spy_return, 6)
    for dimension, feature_id in (("sector", "rs_sector"), ("industry", "rs_industry")):
        group_key = features.get(dimension)
        group_series = group_returns.get(f"{dimension}:{group_key}") if group_key else None
        if own_return is not None and group_series and len(group_series) >= 3:
            from statistics import fmean
            group_mean = fmean(group_series)
            features[feature_id] = round(own_return - group_mean, 6)
        else:
            features[feature_id] = None
    features["rs_percentile"] = None  # filled in by build_snapshot() once every row's own_return is known
    features["rs_rating_market"] = None  # cross-sectional, history tier only: filled in by build_snapshot()
    features["return_52w_pct"] = _quote_float(quote, "fifty_two_week_change_pct")
    for rank_field in ("rs_52w_rank", "rs_52w_sector_rank", "rs_52w_industry_rank"):
        features[rank_field] = None  # cross-sectional: filled in by build_snapshot()

    # intraday structure (quote tier: today's open/high/low/last, so every row has it)
    features["range_position"] = _range_position(last, session_high, session_low)
    features["gap_held_pct"] = _gap_held_pct(last, session_open, previous_close)
    up, down = trend_day_scores(features)
    features["trend_up_score"], features["trend_down_score"] = up, down

    # quality
    quote_fetched_at = quote.get("quote_fetched_at") if quote else None
    if quote_fetched_at:
        try:
            age_seconds = (parse_utc(market_as_of) - parse_utc(quote_fetched_at)).total_seconds()
            stale = age_seconds > 900
        except ValueError:
            stale = False
    else:
        stale = bars is None
    features["freshness"] = "live" if quote_fetched_at and not stale else "stale" if quote_fetched_at else "unknown"
    features["stale"] = stale
    # Which tier this row's features came from. A full-market scan fetches bars only for
    # the selected candidates, so most rows are "quote" -- their session/level/trend
    # fields come from the provider's own reported values rather than from bars computed
    # here. Downstream code that needs locally-computed indicators must filter on this
    # rather than assume every row was built the same way.
    # "history": quote fields plus the cached daily-close series (RS only; no OHLV).
    features["feature_tier"] = "bars" if bars else "history" if rs_closes else "quote"
    if last is None:
        quality_flags.append(QualityFlag.MISSING)
    if stale:
        quality_flags.append(QualityFlag.STALE)
    return features, quality_flags


def build_snapshot(
    quotes: list[dict[str, Any]],
    bars_by_symbol: Mapping[str, list[Bar]],
    provider_set: tuple[str, ...],
    market_as_of: str,
    timeframe: str = "1d",
    spy_symbol: str = "SPY",
    snapshot_id: str | None = None,
    feature_version: str = "1.0.0",
    daily_closes: Mapping[str, Sequence[float]] | None = None,
    rs_ratings_by_lag: Mapping[int, Mapping[str, float]] | None = None,
    history_session: str | None = None,
    market_breadth: Mapping[str, Any] | None = None,
) -> Snapshot:
    """Builds one immutable Snapshot from data the caller already fetched. Never
    fetches anything itself -- see module docstring. `quotes` need not cover every
    symbol in `bars_by_symbol` or vice versa; a symbol with only one of the two still
    gets a row, with the fields that source can't supply left None."""
    quote_by_symbol = {row["symbol"]: row for row in quotes}
    all_symbols = sorted(set(quote_by_symbol) | set(bars_by_symbol))
    masters = {m.symbol: m for m in build_symbol_masters([quote_by_symbol.get(s, {"symbol": s}) for s in all_symbols], provider_set[0] if provider_set else "unknown")}
    spy_bars = bars_by_symbol.get(spy_symbol)
    # History tier: when the caller supplies whole-market daily closes, RS uses them for
    # every row (see _compute_row_features); a symbol absent from the mapping has no RS.
    history_active = daily_closes is not None
    discontinuous: set[str] = set()
    if history_active:
        from .close_history import has_price_discontinuity
        discontinuous = {s for s, v in daily_closes.items() if has_price_discontinuity(v)}
        if discontinuous:
            # Unknown, never a fake +1,000% leader: drop these series from every RS input.
            daily_closes = {s: v for s, v in daily_closes.items() if s not in discontinuous}
    spy_rs_closes = (daily_closes or {}).get(spy_symbol) if history_active else None

    # First pass: each symbol's own return, needed before group RS can be computed.
    group_returns: dict[str, list[float]] = {}
    for symbol in all_symbols:
        if history_active:
            closes = list(daily_closes.get(symbol) or [])
        else:
            bars = bars_by_symbol.get(symbol)
            closes = [b.close for b in bars] if bars else []
        own_return = ind.percent_return(closes, 20) if len(closes) > 20 else None
        master = masters[symbol]
        if own_return is not None:
            if master.sector_name:
                group_returns.setdefault(f"sector:{master.sector_name}", []).append(own_return)
            if master.industry_name:
                group_returns.setdefault(f"industry:{master.industry_name}", []).append(own_return)

    rows: list[FeatureRow] = []
    coverage_counts: dict[str, int] = {}
    dimensions = ("quote", "history", "exchange", "security_type", "sector", "industry",
                  "atr", "sma200", "rsi", "adx", "macd", "vwap", "market_rs", "sector_rs", "industry_rs", "close_history",
                  "close_history_discontinuity")
    for dimension in dimensions:
        coverage_counts[dimension] = 0

    received = now_iso()
    for symbol in all_symbols:
        quote = quote_by_symbol.get(symbol)
        bars = bars_by_symbol.get(symbol)
        master = masters[symbol]
        rs_closes = (daily_closes.get(symbol) or []) if history_active else None
        features, quality_flags = _compute_row_features(symbol, master, quote, bars, timeframe, spy_bars, group_returns, market_as_of,
                                                        rs_closes=rs_closes, spy_rs_closes=(spy_rs_closes or []) if history_active else None)
        if quote is not None:
            coverage_counts["quote"] += 1
        if bars:
            coverage_counts["history"] += 1
        if history_active and daily_closes.get(symbol):
            coverage_counts["close_history"] += 1
        if symbol in discontinuous:
            coverage_counts["close_history_discontinuity"] += 1
        if master.exchange:
            coverage_counts["exchange"] += 1
        if master.security_type:
            coverage_counts["security_type"] += 1
        if master.sector_name:
            coverage_counts["sector"] += 1
        if master.industry_name:
            coverage_counts["industry"] += 1
        for key, dimension in (("atr14", "atr"), ("sma200", "sma200"), ("rsi14", "rsi"), ("macd_hist", "macd"), ("vwap", "vwap"), ("rs_market", "market_rs"), ("rs_sector", "sector_rs"), ("rs_industry", "industry_rs")):
            if features.get(key) is not None:
                coverage_counts[dimension] += 1
        envelope = ProvenanceEnvelope(
            market_timestamp=market_as_of, received_at=received, normalized_at=received,
            provider=provider_set[0] if provider_set else "unknown", feed=quote.get("quote_source") if quote else None,
            freshness=features["freshness"], provenance={"timeframe": timeframe}, quality=tuple(quality_flags),
        )
        rows.append(FeatureRow(symbol=symbol, asset_id=master.asset_id, envelope=envelope, features=MappingProxyType(features)))

    # Cross-sectional fields, computed once over this snapshot's own rows, then merged into
    # the rows in a single rebuild.
    cross: dict[str, dict[str, float]] = {}

    def assign(field: str, ranks: dict[str, float]) -> None:
        for symbol, value in ranks.items():
            cross.setdefault(symbol, {})[field] = value

    rs_values = {row.symbol: row.get("rs_market") for row in rows if row.get("rs_market") is not None}
    if len(rs_values) >= MIN_RANK_SAMPLE:
        assign("rs_percentile", mid_rank_percentiles(rs_values))

    returns_52w = {row.symbol: row.get("return_52w_pct") for row in rows if row.get("return_52w_pct") is not None}
    if len(returns_52w) >= MIN_RANK_SAMPLE:
        assign("rs_52w_rank", mid_rank_percentiles(returns_52w))
    for field, group_of in (("rs_52w_sector_rank", lambda row: row.get("sector")),
                            ("rs_52w_industry_rank", lambda row: row.get("industry"))):
        groups: dict[str, dict[str, float]] = {}
        for row in rows:
            group = group_of(row)
            if group and row.symbol in returns_52w:
                groups.setdefault(group, {})[row.symbol] = returns_52w[row.symbol]
        for members in groups.values():
            # A percentile within a group of two says almost nothing; unknown beats noise.
            if len(members) >= MIN_RANK_SAMPLE:
                assign(field, mid_rank_percentiles(members))

    ratings_by_lag: Mapping[int, Mapping[str, float]] | None = None
    if history_active:
        # One source of truth: the caller passes CloseHistory.market_ratings() so scan rows
        # and the snapshot carry identical ratings; computed here only when not supplied.
        ratings_by_lag = rs_ratings_by_lag
        if ratings_by_lag is None:
            ratings_by_lag = {lag: balanced_rs_ratings({s: (list(v)[:-lag] if lag else v) for s, v in daily_closes.items()}, daily_closes)
                              for lag in (0, 5, 20)}
        row_symbols = {row.symbol for row in rows}
        assign("rs_rating_market", {s: r for s, r in (ratings_by_lag.get(0) or {}).items() if s in row_symbols})

    if cross:
        def merged(row: FeatureRow) -> FeatureRow:
            features = {**row.features, **cross[row.symbol]}
            # the trend-day score reads rs_rating_market, which only exists from here on
            features["trend_up_score"], features["trend_down_score"] = trend_day_scores(features)
            return FeatureRow(row.symbol, row.asset_id, row.envelope, MappingProxyType(features))

        rows = [merged(row) if row.symbol in cross else row for row in rows]

    coverage = {dim: CoverageMetric(valid=count, eligible=len(all_symbols)) for dim, count in coverage_counts.items()}
    metadata = SnapshotMetadata(
        snapshot_id=snapshot_id or f"snap_{received.replace(':', '').replace('-', '')}",
        schema_version=SCHEMA_VERSION, feature_version=feature_version, created_at=received,
        market_as_of=market_as_of, provider_set=tuple(provider_set), symbol_count=len(rows),
        coverage=MappingProxyType(coverage),
    )
    index = MappingProxyType({row.symbol: i for i, row in enumerate(rows)})
    groups = None
    if ratings_by_lag is not None:
        from .group_rank import snapshot_groups
        groups = MappingProxyType(snapshot_groups(rows, ratings_by_lag, history_session))
    return Snapshot(metadata=metadata, rows=tuple(rows), _index=index, groups=groups,
                    breadth=MappingProxyType(dict(market_breadth)) if market_breadth else None)


# ---------------------------------------------------------------------------
# Atomic publication store (Section 3)
# ---------------------------------------------------------------------------
class FeatureSnapshotStore:
    """A reader sees snapshot N or snapshot N+1, never a partially-updated snapshot.
    Build the next snapshot entirely off to the side (expensive feature computation
    happens with NO lock held), then swap one reference under a short lock."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._current: Snapshot | None = None
        self._version = 0

    def current(self) -> Snapshot | None:
        with self._lock:
            return self._current  # the Snapshot itself is immutable; safe to hand out directly

    def version(self) -> int:
        with self._lock:
            return self._version

    def publish(self, snapshot: Snapshot) -> int:
        if not isinstance(snapshot, Snapshot):
            raise TypeError("publish() requires a fully-built Snapshot")
        with self._lock:
            self._current = snapshot
            self._version += 1
            return self._version


# ---------------------------------------------------------------------------
# Query layer (Section 15) -- filter / sort / multi-sort / groupby / projection.
# Every function here takes an already-published Snapshot and performs ZERO
# network calls, ZERO history fetches, ZERO rolling recomputation -- see
# tests/test_feature_snapshot_query.py::NetworkGuardTests for the enforcement test.
# ---------------------------------------------------------------------------
def query_filter(snapshot: Snapshot, predicate: Callable[[FeatureRow], bool]) -> tuple[FeatureRow, ...]:
    return tuple(row for row in snapshot.rows if predicate(row))


def query_sort(rows: Sequence[FeatureRow], field: str, descending: bool = True) -> tuple[FeatureRow, ...]:
    """Missing values always sort last regardless of direction; `symbol` ascending is
    the final deterministic tie-break, matching the rest of this app's sort convention."""
    def key(row: FeatureRow) -> tuple:
        value = row.get(field)
        missing = value is None
        if missing:
            return (True, 0.0, row.symbol)
        ordered_value = -value if descending and isinstance(value, (int, float)) and not isinstance(value, bool) else value
        return (False, ordered_value, row.symbol)
    return tuple(sorted(rows, key=key))


def query_multi_sort(rows: Sequence[FeatureRow], keys: Sequence[tuple[str, bool]]) -> tuple[FeatureRow, ...]:
    """`keys` is an ordered list of (field, descending). Symbol ascending is always
    appended as the final tie-break, even if the caller didn't ask for it."""
    def sort_key(row: FeatureRow) -> tuple:
        parts: list[Any] = []
        for field, descending in keys:
            value = row.get(field)
            missing = value is None
            if missing:
                parts.append((True, 0.0))
                continue
            ordered = -value if descending and isinstance(value, (int, float)) and not isinstance(value, bool) else value
            parts.append((False, ordered))
        parts.append(row.symbol)
        return tuple(parts)
    return tuple(sorted(rows, key=sort_key))


def query_groupby(rows: Sequence[FeatureRow], field: str, value_field: str) -> dict[str, dict[str, Any]]:
    """Sector/industry-style aggregation: count, mean, breadth (share with a positive
    value_field) per distinct group value. Rows with a missing group key are excluded
    from every group (not silently folded into a `None` bucket)."""
    groups: dict[str, list[float]] = {}
    for row in rows:
        group_key = row.get(field)
        value = row.get(value_field)
        if group_key is None or value is None:
            continue
        groups.setdefault(str(group_key), []).append(float(value))
    from statistics import fmean
    return {
        key: {"count": len(values), "mean": round(fmean(values), 6), "breadth": round(sum(v > 0 for v in values) / len(values), 4)}
        for key, values in groups.items()
    }


def query_project(rows: Sequence[FeatureRow], fields: Sequence[str] | None, limit: int | None = None) -> list[dict[str, Any]]:
    """Converts ONLY the rows actually being returned to dicts (Section 16) -- never
    all N snapshot rows just because a query happened to touch the snapshot."""
    limited = rows[:limit] if limit is not None else rows
    return [row.to_dict(fields) for row in limited]


def compile_scan_dsl(expression: str | None):
    """Compiles the existing safe Scan DSL (backend/filters.py) against this module's
    field vocabulary instead of the scan-result row vocabulary -- same grammar, same
    `Clause`/`evaluate`, no eval/exec/arbitrary SQL, just a different allowed-field set."""
    from .filters import parse_filter

    return parse_filter(expression, allowed_fields=frozenset(FEATURE_REGISTRY))


def apply_scan_dsl(rows: Sequence[FeatureRow], clauses) -> tuple[FeatureRow, ...]:
    from .filters import evaluate

    if not clauses:
        return tuple(rows)
    return tuple(row for row in rows if not evaluate(clauses, row.to_dict()))
