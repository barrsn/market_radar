"""Canonical, immutable universe-selection spec (Phase 1, 2.9).

`ScanRequest` (backend/schemas.py) grew universe-selection fields one at a time over
several sessions (sectors, industries, exchanges, liquidity_tier, ...). `UniverseSpec`
consolidates that into one object instead of continuing to add independent request
fields. It is additive: `ScanRequest` keeps every existing scalar field working exactly
as before (see `ScanRequest.universe` conflict handling in schemas.py), and
`UniverseSpec.from_request` derives a spec from a legacy request so old callers, saved
scans and tests never have to change.

Every field here is either genuinely implementable with this app's current providers,
or explicitly unsupported and capability-reported (see `SpecCapability`) -- never
silently accepted and ignored. See the field-by-field rationale in each dataclass
docstring below; this module does not invent data no provider actually supplies (no
spread/NBBO on a catalog sweep row, no ADR/preferred/warrant/unit tagging, no
point-in-time catalog reconstruction, no extended-hours per-symbol data).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

SPEC_VERSION = "1.0.0"
SUPPORTED_SESSIONS = ("regular",)

# Fields that exist on the spec but that no provider this app talks to can implement
# correctly today. Requesting a non-default value for one of these is a hard error
# (see UniverseSpec.from_dict) -- never a silent no-op.
UNSUPPORTED_FIELDS = {
    "max_spread_bps": "bid/ask exists only on the Alpaca broker path for already-subscribed "
                       "symbols, never on a catalog-wide sweep row; a spread filter cannot be "
                       "evaluated correctly across the universe with current providers.",
    "sessions": "no provider path here returns per-symbol pre-market/after-hours bars or quotes; "
                "market_state is a market-wide label, not per-symbol session data.",
    "minimum_quality": "no ordinal data-quality scale exists in this app (data_quality/quality_flags "
                        "are categorical, not ranked); use require_classified for a concrete substitute.",
}

# Fields dropped from the user's original suggested list because they duplicate an
# existing, more expressive mechanism rather than adding real capability:
#   watchlist_id  -> universe_id="watchlist:<name>" already does this (backend/watch.py).
#   include_etf / include_common_stock / include_adr / include_preferred / include_warrant /
#   include_unit / include_otc -> `security_types` (a set) is strictly more expressive than
#     seven booleans, and the booleans imply type resolution (ADR/preferred/warrant/unit) that
#     no provider here can tag. include_otc is additionally vacuous: the catalog is built from
#     nasdaqlisted.txt + otherlisted.txt, which contain no OTC/pink-sheet names at all.
#   as_of -> belongs to the scan (ScanRequest.as_of), not the universe: honoring it here would
#     imply a point-in-time catalog reconstruction this app cannot do (universe.py already
#     reports point_in_time=False for the live NASDAQ Trader source).


@dataclass(frozen=True)
class UniverseSpec:
    """One canonical, immutable universe selection. See module docstring for what was
    included/excluded and why."""
    universe_id: str
    symbols: tuple[str, ...] = ()  # an intersection filter against the resolved catalog, never an expansion
    security_types: tuple[str, ...] = ()  # empty => fall back to configs/app.json's allowed_quote_types
    exchanges: tuple[str, ...] = ()
    sectors: tuple[str, ...] = ()
    industries: tuple[str, ...] = ()
    min_price: float = 1.0
    max_price: float = 1_000_000.0
    min_avg_volume: float = 0.0  # trailing average SHARE volume (provider-supplied)
    min_dollar_volume: float = 0.0  # session price * volume -- NOT an average; no average-$-volume series exists here
    liquidity_limit: int | None = None  # deterministic Top-N by feature_store.apply_liquidity_tier
    exclude_stale: bool = True
    require_classified: tuple[str, ...] = ()  # subset of {"sector","industry","exchange","security_type"}
    # Declared but unsupported today (see UNSUPPORTED_FIELDS) -- present so a caller gets a
    # clear rejection instead of silence, never so it can be quietly accepted and ignored.
    max_spread_bps: float | None = None
    sessions: tuple[str, ...] = SUPPORTED_SESSIONS
    minimum_quality: str | None = None

    @property
    def allowed_sectors(self) -> frozenset[str]:
        return frozenset(self.sectors)

    @property
    def allowed_industries(self) -> frozenset[str]:
        return frozenset(self.industries)

    @property
    def allowed_exchanges(self) -> frozenset[str]:
        return frozenset(self.exchanges)

    def allowed_quote_types(self, config_default: list[str]) -> set[str]:
        return {str(v).upper() for v in (self.security_types or config_default)}

    def _requested_unsupported_fields(self) -> list[str]:
        out = []
        if self.max_spread_bps is not None:
            out.append("max_spread_bps")
        if tuple(self.sessions) != SUPPORTED_SESSIONS:
            out.append("sessions")
        if self.minimum_quality is not None:
            out.append("minimum_quality")
        return out

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "UniverseSpec":
        if not isinstance(value, dict):
            raise ValueError("universe spec must be an object")
        allowed = {
            "universe_id", "symbols", "security_types", "exchanges", "sectors", "industries",
            "min_price", "max_price", "min_avg_volume", "min_dollar_volume", "liquidity_limit",
            "exclude_stale", "require_classified", "max_spread_bps", "sessions", "minimum_quality",
        }
        # to_dict() stamps spec_version, and ScanRequest stores that dict back on the request,
        # which the scanner parses again: the spec must round-trip. Before this it did not, so
        # EVERY scan with an explicit `universe` object (a symbol list) failed at start
        # (found live 2026-12-03). A different version is still refused, never guessed at.
        version = value.get("spec_version")
        if version is not None and version != SPEC_VERSION:
            raise ValueError(f"unsupported universe spec_version {version!r}; this backend speaks {SPEC_VERSION!r}")
        unknown = set(value) - allowed - {"spec_version"}
        if unknown:
            raise ValueError(f"unknown universe spec fields: {sorted(unknown)}")
        universe_id = value.get("universe_id")
        if not isinstance(universe_id, str) or not universe_id.strip():
            raise ValueError("universe_id is required")

        def _string_tuple(name: str, upper: bool = False) -> tuple[str, ...]:
            raw = value.get(name, ())
            if not isinstance(raw, (list, tuple)) or any(not isinstance(item, str) or not item.strip() for item in raw):
                raise ValueError(f"{name} must be a list of non-empty strings")
            items = [item.strip().upper() if upper else item.strip() for item in raw]
            return tuple(sorted(set(items)))

        symbols = _string_tuple("symbols", upper=True)
        security_types = _string_tuple("security_types", upper=True)
        exchanges = _string_tuple("exchanges")
        sectors = _string_tuple("sectors")
        industries = _string_tuple("industries")
        require_classified = _string_tuple("require_classified")
        allowed_dimensions = {"sector", "industry", "exchange", "security_type"}
        bad_dimensions = {d for d in require_classified if d.lower() not in allowed_dimensions}
        if bad_dimensions:
            raise ValueError(f"require_classified must be a subset of {sorted(allowed_dimensions)}, got {sorted(bad_dimensions)}")
        require_classified = tuple(sorted({d.lower() for d in require_classified}))

        def _non_negative_float(name: str, default: float) -> float:
            raw = value.get(name, default)
            if isinstance(raw, bool) or not isinstance(raw, (int, float)) or raw < 0:
                raise ValueError(f"{name} must be a non-negative number")
            return float(raw)

        min_price = _non_negative_float("min_price", 1.0)
        max_price = _non_negative_float("max_price", 1_000_000.0)
        if min_price > max_price:
            raise ValueError("min_price must not exceed max_price")
        min_avg_volume = _non_negative_float("min_avg_volume", 0.0)
        min_dollar_volume = _non_negative_float("min_dollar_volume", 0.0)

        liquidity_limit = value.get("liquidity_limit")
        if liquidity_limit is not None:
            if isinstance(liquidity_limit, bool) or not isinstance(liquidity_limit, int) or liquidity_limit <= 0:
                raise ValueError("liquidity_limit must be a positive integer or null")

        exclude_stale = value.get("exclude_stale", True)
        if not isinstance(exclude_stale, bool):
            raise ValueError("exclude_stale must be a boolean")

        max_spread_bps = value.get("max_spread_bps")
        if max_spread_bps is not None and (isinstance(max_spread_bps, bool) or not isinstance(max_spread_bps, (int, float))):
            raise ValueError("max_spread_bps must be a number or null")
        sessions_raw = value.get("sessions", list(SUPPORTED_SESSIONS))
        if not isinstance(sessions_raw, (list, tuple)) or any(not isinstance(s, str) for s in sessions_raw):
            raise ValueError("sessions must be a list of strings")
        sessions = tuple(sessions_raw)
        minimum_quality = value.get("minimum_quality")
        if minimum_quality is not None and not isinstance(minimum_quality, str):
            raise ValueError("minimum_quality must be a string or null")

        spec = cls(
            universe_id=universe_id.strip(), symbols=symbols, security_types=security_types,
            exchanges=exchanges, sectors=sectors, industries=industries,
            min_price=min_price, max_price=max_price, min_avg_volume=min_avg_volume,
            min_dollar_volume=min_dollar_volume, liquidity_limit=liquidity_limit,
            exclude_stale=exclude_stale, require_classified=require_classified,
            max_spread_bps=max_spread_bps, sessions=sessions, minimum_quality=minimum_quality,
        )
        unsupported = spec._requested_unsupported_fields()
        if unsupported:
            raise ValueError(f"unsupported universe spec fields requested: {sorted(unsupported)}")
        return spec

    @classmethod
    def from_request(cls, request: Any) -> "UniverseSpec":
        """Pure (no I/O) derivation from a legacy `ScanRequest` -- so every existing caller
        (frontend, saved scans, tests) keeps working unchanged while the engine internally
        always operates on one canonical spec."""
        return cls(
            universe_id=request.universe_id,
            sectors=tuple(sorted(set(request.sectors))),
            industries=tuple(sorted(set(request.industries))),
            exchanges=tuple(sorted(set(request.exchanges))),
            min_price=request.min_price, max_price=request.max_price,
            min_avg_volume=request.min_avg_volume, min_dollar_volume=request.min_dollar_volume,
            liquidity_limit=request.liquidity_tier,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "universe_id": self.universe_id, "symbols": list(self.symbols),
            "security_types": list(self.security_types), "exchanges": list(self.exchanges),
            "sectors": list(self.sectors), "industries": list(self.industries),
            "min_price": self.min_price, "max_price": self.max_price,
            "min_avg_volume": self.min_avg_volume, "min_dollar_volume": self.min_dollar_volume,
            "liquidity_limit": self.liquidity_limit, "exclude_stale": self.exclude_stale,
            "require_classified": list(self.require_classified),
            "max_spread_bps": self.max_spread_bps, "sessions": list(self.sessions),
            "minimum_quality": self.minimum_quality, "spec_version": SPEC_VERSION,
        }


@dataclass(frozen=True)
class SpecCapability:
    """One field's fate on one concrete scan. `status`:
    - "applied": the field was evaluated with real data on this scan path.
    - "default": the field was left at its default value (nothing to report).
    - "not_applicable": the field was requested at a non-default value but this scan's
      path/provider has no per-row data to evaluate it against (e.g. sectors on a
      direct-detail scan with no quote sweep) -- structural, not a bug, but the run
      must not silently claim to have honored it.
    - "unsupported": the field can never be evaluated by any provider this app has
      (see UNSUPPORTED_FIELDS) -- rejected before a scan even starts.
    """
    field: str
    status: str
    reason: str
    detail: str


@dataclass(frozen=True)
class ResolvedUniverse:
    spec: UniverseSpec
    spec_version: str
    symbols: tuple[str, ...]  # catalog symbols after intersecting with spec.symbols, if given
    catalog_count: int
    unmatched_symbols: tuple[str, ...]  # spec.symbols entries absent from the catalog (bounded)
    source_status: str
    catalog_quality: str
    point_in_time: bool
    capabilities: tuple[SpecCapability, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "spec": self.spec.to_dict(), "spec_version": self.spec_version,
            "catalog_count": self.catalog_count,
            "unmatched_symbols": list(self.unmatched_symbols[:50]),
            "unmatched_symbols_truncated": len(self.unmatched_symbols) > 50,
            "source_status": self.source_status, "catalog_quality": self.catalog_quality,
            "point_in_time": self.point_in_time,
            "capabilities": [{"field": c.field, "status": c.status, "reason": c.reason, "detail": c.detail} for c in self.capabilities],
        }


def resolve_universe(spec: UniverseSpec, universe_payload: dict, scan_scope_supports_sweep: bool, quote_sources: set[str]) -> ResolvedUniverse:
    """Intersects `spec.symbols` with the resolved catalog and classifies every
    universe-selection field's capability status for THIS scan.

    `scan_scope_supports_sweep`: whether this scan actually performed a full-market quote
    sweep (only the two-stage path does) -- sector/industry/exchange/security_type/
    liquidity filters have nothing to evaluate against without one.
    `quote_sources`: the distinct `quote_source` values actually seen in the sweep (e.g.
    {"yahoo_quote"} or {"nasdaq_screener_delayed"}) -- the Nasdaq screener fallback path
    fabricates quote_type="EQUITY" and avg_volume=0.0 for every row (see
    backend/live_data.py::NasdaqSnapshot.rows), so security_types/min_avg_volume cannot be
    honestly reported as "applied" when that source was used.
    """
    catalog_symbols = list(universe_payload.get("symbols") or [])
    catalog_set = set(catalog_symbols)
    if spec.symbols:
        resolved_symbols = [s for s in catalog_symbols if s in set(spec.symbols)]
        unmatched = tuple(sorted(set(spec.symbols) - catalog_set))
    else:
        resolved_symbols = catalog_symbols
        unmatched = ()

    capabilities: list[SpecCapability] = []

    def _classification_status(field_name: str, requested: bool) -> SpecCapability:
        if not requested:
            return SpecCapability(field_name, "default", "not_requested", "left at its default; nothing to report")
        if not scan_scope_supports_sweep:
            return SpecCapability(field_name, "not_applicable", "no_quote_sweep_on_this_scan_path",
                                   "this scan path has no full-market quote snapshot to filter against")
        if field_name in ("security_types", "min_avg_volume") and "nasdaq_screener_delayed" in quote_sources:
            return SpecCapability(field_name, "not_applicable", "fallback_source_lacks_this_field",
                                   "the Nasdaq screener fallback snapshot does not carry a real value for this field")
        return SpecCapability(field_name, "applied", "ok", "evaluated against the full-market quote sweep")

    capabilities.append(_classification_status("sectors", bool(spec.sectors)))
    capabilities.append(_classification_status("industries", bool(spec.industries)))
    capabilities.append(_classification_status("exchanges", bool(spec.exchanges)))
    capabilities.append(_classification_status("security_types", bool(spec.security_types)))
    capabilities.append(_classification_status("min_avg_volume", spec.min_avg_volume > 0))
    capabilities.append(_classification_status("min_dollar_volume", spec.min_dollar_volume > 0))
    capabilities.append(_classification_status("liquidity_limit", spec.liquidity_limit is not None))
    capabilities.append(SpecCapability("min_price", "applied" if spec.min_price > 0 else "default", "ok", "evaluated per symbol"))
    capabilities.append(SpecCapability("max_price", "applied" if spec.max_price < 1_000_000.0 else "default", "ok", "evaluated per symbol"))
    capabilities.append(SpecCapability("exclude_stale", "applied" if spec.exclude_stale else "default", "ok",
                                        "bar-lag staleness against the market calendar" if spec.exclude_stale else "staleness exclusion disabled for this scan"))
    capabilities.append(_classification_status("require_classified", bool(spec.require_classified)) if scan_scope_supports_sweep or not spec.require_classified
                         else SpecCapability("require_classified", "not_applicable", "no_quote_sweep_on_this_scan_path", "no classification data to check on this scan path"))
    for name in ("max_spread_bps", "sessions", "minimum_quality"):
        capabilities.append(SpecCapability(name, "unsupported", "no_provider_capability", UNSUPPORTED_FIELDS[name]))

    return ResolvedUniverse(
        spec=spec, spec_version=SPEC_VERSION, symbols=tuple(resolved_symbols),
        catalog_count=len(catalog_symbols), unmatched_symbols=unmatched,
        source_status=str(universe_payload.get("source_status") or ""),
        catalog_quality=str(universe_payload.get("catalog_quality") or ""),
        point_in_time=bool(universe_payload.get("point_in_time", False)),
        capabilities=tuple(capabilities),
    )
