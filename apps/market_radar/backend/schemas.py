from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from math import isfinite
from typing import Any

UTC = timezone.utc
TIMEFRAMES = {"5m", "15m", "1h", "1d"}
PROVIDERS = {"auto", "demo", "yahoo", "local", "tvremix", "alpaca"}
SCAN_MODES = {"auto", "direct", "two_stage"}
SORT_FIELDS = {"setup_quality", "symbol", "avg_volume_20", "dollar_volume", "price", "change_1", "relative_volume", "rs_rating", "rs_rating_market"}


def utc_now() -> datetime:
    return datetime.now(UTC)


def iso_utc(value: datetime) -> str:
    if value.tzinfo is None:
        raise ValueError("timestamp must be timezone-aware")
    return value.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_utc(value: str) -> datetime:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ValueError("timestamp must be an ISO-8601 UTC string ending in Z")
    parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    if parsed.utcoffset() != timezone.utc.utcoffset(parsed):
        raise ValueError("timestamp must be UTC")
    return parsed


@dataclass(frozen=True)
class Bar:
    timestamp: str
    open: float
    high: float
    low: float
    close: float
    volume: float
    is_partial_bar: bool = False

    def validate(self) -> None:
        parse_utc(self.timestamp)
        values = (self.open, self.high, self.low, self.close, self.volume)
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and isfinite(float(v)) for v in values):
            raise ValueError("OHLCV must be finite numeric values")
        if self.volume < 0 or self.low > self.high:
            raise ValueError("invalid bar range or volume")
        if not (self.low <= self.open <= self.high and self.low <= self.close <= self.high):
            raise ValueError("open/close outside high-low range")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def validate_bars(bars: list[Bar], as_of: str | None = None) -> None:
    if not bars:
        raise ValueError("bars are empty")
    previous = None
    cutoff = parse_utc(as_of) if as_of else None
    for bar in bars:
        bar.validate()
        current = parse_utc(bar.timestamp)
        if previous is not None and current <= previous:
            raise ValueError("bar timestamps must be strictly increasing and unique")
        if cutoff is not None and current > cutoff:
            raise ValueError("bar timestamp is later than as_of")
        previous = current


@dataclass
class ScanRequest:
    setup_id: str
    timeframe: str
    universe_id: str
    provider: str = "auto"
    result_limit: int = 100
    min_avg_volume: float = 0.0
    sort_by: str = "setup_quality"
    as_of: str | None = None
    scan_mode: str = "auto"
    max_candidates: int = 80
    min_price: float = 1.0
    max_price: float = 1_000_000.0
    min_dollar_volume: float = 0.0
    filter_expression: str | None = None
    sectors: list[str] = field(default_factory=list)
    industries: list[str] = field(default_factory=list)
    exchanges: list[str] = field(default_factory=list)
    liquidity_tier: int | None = None
    universe: dict[str, Any] | None = None
    # When given, the scan evaluates exactly these setups as one ad-hoc pack and
    # `setup_id` becomes the synthetic pack id. Empty/None keeps the single-setup path.
    setup_ids: list[str] | None = None
    # When given, the scan runs once per timeframe and merges the rankings; `timeframe`
    # stays the first leg so every single-timeframe code path keeps working unchanged.
    timeframes: list[str] | None = None

    # The single list of accepted request fields, also published by /api/config so a
    # client can tell what the RUNNING backend supports rather than guessing from a
    # version number.
    ACCEPTED_FIELDS = frozenset({
        "setup_id", "timeframe", "universe_id", "provider", "result_limit", "min_avg_volume",
        "sort_by", "as_of", "scan_mode", "max_candidates", "min_price", "max_price", "min_dollar_volume",
        "filter_expression", "sectors", "industries", "exchanges", "liquidity_tier", "universe",
        "setup_ids", "timeframes",
    })

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "ScanRequest":
        if not isinstance(value, dict):
            raise ValueError("scan request must be an object")
        allowed = cls.ACCEPTED_FIELDS
        unknown = set(value) - allowed
        if unknown:
            raise ValueError(f"unknown request fields: {sorted(unknown)}")
        if value.get("setup_ids") is not None and "setup_id" not in value:
            from .setups import CUSTOM_PACK_ID

            value = {**value, "setup_id": CUSTOM_PACK_ID}
        requested_timeframes = value.get("timeframes")
        if requested_timeframes is not None and "timeframe" not in value:
            if not isinstance(requested_timeframes, list) or not requested_timeframes:
                raise ValueError("timeframes must be a non-empty list")
            # `timeframe` stays meaningful as the first leg, so every code path that reads
            # a single timeframe keeps working whether or not this is a multi-leg scan.
            value = {**value, "timeframe": requested_timeframes[0]}
        obj = cls(**value)
        if not isinstance(obj.setup_id, str) or not obj.setup_id.strip():
            raise ValueError("setup_id is required")
        if not isinstance(obj.universe_id, str) or not obj.universe_id.strip():
            raise ValueError("universe_id is required")
        if obj.timeframe not in TIMEFRAMES:
            raise ValueError("unsupported timeframe")
        if obj.provider not in PROVIDERS:
            raise ValueError("unsupported provider")
        if obj.scan_mode not in SCAN_MODES:
            raise ValueError("unsupported scan_mode")
        if obj.sort_by not in SORT_FIELDS:
            raise ValueError("unsupported sort_by")
        if isinstance(obj.result_limit, bool) or not isinstance(obj.result_limit, int) or not 1 <= obj.result_limit <= 1000:
            raise ValueError("result_limit must be an integer in [1, 1000]")
        if isinstance(obj.max_candidates, bool) or not isinstance(obj.max_candidates, int) or not 1 <= obj.max_candidates <= 1000:
            raise ValueError("max_candidates must be an integer in [1, 1000]")
        for field_name in ("min_avg_volume", "min_price", "max_price", "min_dollar_volume"):
            raw = getattr(obj, field_name)
            if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not isfinite(float(raw)) or float(raw) < 0:
                raise ValueError(f"{field_name} must be a non-negative finite number")
            setattr(obj, field_name, float(raw))
        if obj.min_price > obj.max_price:
            raise ValueError("min_price must not exceed max_price")
        if obj.as_of is not None:
            if not isinstance(obj.as_of, str):
                raise ValueError("as_of must be a UTC string")
            parse_utc(obj.as_of)
        if obj.filter_expression is not None:
            if not isinstance(obj.filter_expression, str):
                raise ValueError("filter_expression must be a string")
            from .filters import parse_filter

            parse_filter(obj.filter_expression)
            obj.filter_expression = obj.filter_expression.strip() or None
        for field_name in ("sectors", "industries", "exchanges"):
            raw = getattr(obj, field_name)
            if not isinstance(raw, list) or any(not isinstance(item, str) or not item.strip() for item in raw):
                raise ValueError(f"{field_name} must be a list of non-empty strings")
            setattr(obj, field_name, [item.strip() for item in raw])
        if obj.liquidity_tier is not None:
            if isinstance(obj.liquidity_tier, bool) or not isinstance(obj.liquidity_tier, int) or obj.liquidity_tier <= 0:
                raise ValueError("liquidity_tier must be a positive integer or null")
        obj.setup_id = obj.setup_id.strip()
        obj.universe_id = obj.universe_id.strip()
        if obj.timeframes is not None:
            if not isinstance(obj.timeframes, list) or not obj.timeframes:
                raise ValueError("timeframes must be a non-empty list")
            deduped = list(dict.fromkeys(obj.timeframes))
            unsupported = [tf for tf in deduped if tf not in TIMEFRAMES]
            if unsupported:
                raise ValueError(f"unsupported timeframe(s): {sorted(unsupported)}")
            if obj.timeframe not in deduped:
                raise ValueError("timeframe must be one of timeframes")
            obj.timeframes = deduped
        if obj.setup_ids is not None:
            if not isinstance(obj.setup_ids, list):
                raise ValueError("setup_ids must be a list of setup ids")
            # Same discipline as `universe` above: when an explicit multi-setup selection
            # is given it is authoritative, and a conflicting non-default `setup_id` is a
            # hard error rather than a silent precedence rule.
            from .setups import CUSTOM_PACK_ID, build_custom_pack

            requested_setup = value.get("setup_id")
            if requested_setup is not None and str(requested_setup).strip() not in ("", CUSTOM_PACK_ID):
                raise ValueError(f"conflicting setup selection: both 'setup_ids' and setup_id={requested_setup!r} were supplied")
            obj.setup_ids = [item.strip() for item in obj.setup_ids if isinstance(item, str)]
            build_custom_pack(obj.setup_ids)  # validate now, so a bad selection fails at request time
            obj.setup_id = CUSTOM_PACK_ID
        if obj.universe is not None:
            # One canonical UniverseSpec, not independent request fields: `universe` is
            # authoritative when given. Requiring the legacy scalar fields to stay at their
            # defaults (rather than silently picking a precedence) means a caller never
            # wonders whether `sectors` or `universe.sectors` actually applied.
            legacy_defaults = {"sectors": [], "industries": [], "exchanges": [], "liquidity_tier": None,
                                "min_price": 1.0, "max_price": 1_000_000.0, "min_avg_volume": 0.0, "min_dollar_volume": 0.0}
            conflicting = [name for name, default in legacy_defaults.items() if value.get(name, default) != default]
            if conflicting:
                raise ValueError(f"conflicting universe selection: both 'universe' and {sorted(conflicting)} were supplied")
            from .universe_spec import UniverseSpec

            spec_payload = dict(obj.universe)
            spec_payload.setdefault("universe_id", obj.universe_id)
            spec = UniverseSpec.from_dict(spec_payload)
            # Materialize the spec back onto the legacy scalar fields so the rest of the
            # engine (ScanEngine._prepare_symbols et al.) has exactly one source to read,
            # regardless of whether the caller sent scalars or a `universe` object.
            obj.universe_id = spec.universe_id
            obj.sectors = list(spec.sectors)
            obj.industries = list(spec.industries)
            obj.exchanges = list(spec.exchanges)
            obj.min_price = spec.min_price
            obj.max_price = spec.max_price
            obj.min_avg_volume = spec.min_avg_volume
            obj.min_dollar_volume = spec.min_dollar_volume
            obj.liquidity_tier = spec.liquidity_limit
            obj.universe = spec.to_dict()
        return obj


@dataclass
class SetupResult:
    matched: bool
    side: str
    quality: float
    evidence: dict[str, Any]
    exclusion: str | None = None
    explanation: str = ""
    matched_setup_id: str | None = None
    matched_setup_version: str | None = None
    matched_setup_name: str | None = None
    matched_setup_category: str | None = None


@dataclass
class ScanState:
    scan_id: str
    status: str = "queued"
    created_at: str = field(default_factory=lambda: iso_utc(utc_now()))
    result: dict[str, Any] | None = None
    error: str | None = None
    progress: dict[str, Any] = field(default_factory=lambda: {
        "stage": "queued", "completed": 0, "total": 0, "percent": 0.0, "message": "Queued",
    })


def _validate_universe_disposition_funnel(result: dict[str, Any]) -> None:
    from .coverage_funnel import FUNNEL_BINDINGS

    required = {"universe_spec", "disposition_counts", "disposition_samples", "dispositions", "coverage_funnel"}
    missing = required - set(result)
    if missing:
        raise ValueError(f"schema 1.3.0 scan result missing {sorted(missing)}")
    funnel = result["coverage_funnel"]
    if not isinstance(funnel, dict) or not isinstance(funnel.get("stages"), list):
        raise ValueError("invalid coverage_funnel")
    stage_by_name = {stage["stage"]: stage for stage in funnel["stages"]}
    for stage_name, bound_field in FUNNEL_BINDINGS.items():
        stage = stage_by_name.get(stage_name)
        if stage is None:
            raise ValueError(f"coverage_funnel missing stage {stage_name!r}")
        if stage.get("count") is not None and stage.get("bound_to") == bound_field and stage["count"] != result.get(bound_field):
            raise ValueError(f"coverage_funnel stage {stage_name!r} ({stage['count']}) does not match {bound_field} ({result.get(bound_field)})")
    disposition_counts = result["disposition_counts"]
    if not isinstance(disposition_counts, dict):
        raise ValueError("disposition_counts must be an object")
    total = sum(count for reasons in disposition_counts.values() for count in reasons.values())
    if total != result["catalog_count"]:
        raise ValueError(f"disposition_counts total ({total}) does not equal catalog_count ({result['catalog_count']}) -- the partition must be exhaustive")


def validate_scan_result(result: dict[str, Any]) -> None:
    required = {
        "schema_version", "scan_id", "status", "created_at", "as_of", "provider", "timeframe",
        "setup_id", "setup_version", "universe_id", "point_in_time_universe", "partial_bar_policy",
        "catalog_count", "prefiltered_count", "selected_count", "scanned_count", "matched_count",
        "coverage_ratio", "market_coverage_ratio", "failures", "exclusions", "exclusion_details",
        "rows", "provenance", "scan_scope", "duration_ms",
    }
    if not isinstance(result, dict):
        raise ValueError("scan result must be an object")
    missing = required - set(result)
    if missing:
        raise ValueError(f"scan result missing {sorted(missing)}")
    if result["schema_version"] not in {"1.0.0", "1.1.0", "1.2.0", "1.3.0"} or not isinstance(result["scan_id"], str) or not result["scan_id"].startswith("scan_"):
        raise ValueError("invalid scan result identity")
    if result["schema_version"] == "1.3.0":
        _validate_universe_disposition_funnel(result)
    if result["partial_bar_policy"] != "excluded":
        raise ValueError("partial_bar_policy must be excluded")
    if result["status"] not in {"completed", "partial", "cancelled"}:
        raise ValueError("invalid scan status")
    parse_utc(result["created_at"])
    cutoff = parse_utc(result["as_of"])
    if result["timeframe"] not in TIMEFRAMES:
        raise ValueError("invalid result timeframe")
    if not isinstance(result["point_in_time_universe"], bool):
        raise ValueError("point_in_time_universe must be boolean")
    count_keys = ("catalog_count", "prefiltered_count", "selected_count", "scanned_count", "matched_count")
    counts = [result[key] for key in count_keys]
    if any(isinstance(value, bool) or not isinstance(value, int) or value < 0 for value in counts):
        raise ValueError("scan counts must be non-negative integers")
    catalog, prefiltered, selected, scanned, matched = counts
    if prefiltered > catalog or selected > prefiltered or scanned > selected:
        raise ValueError("inconsistent scan counts")
    if not isinstance(result["rows"], list) or matched != len(result["rows"]):
        raise ValueError("matched_count must equal row count")
    expected_coverage = scanned / selected if selected else 0.0
    coverage = result["coverage_ratio"]
    if isinstance(coverage, bool) or not isinstance(coverage, (int, float)) or not 0 <= float(coverage) <= 1 or abs(float(coverage) - expected_coverage) > 1e-6:
        raise ValueError("invalid coverage_ratio")
    market_coverage = result["market_coverage_ratio"]
    if isinstance(market_coverage, bool) or not isinstance(market_coverage, (int, float)) or not 0 <= float(market_coverage) <= 1:
        raise ValueError("invalid market_coverage_ratio")
    if not isinstance(result["failures"], list) or not isinstance(result["exclusions"], dict) or not isinstance(result["exclusion_details"], list) or not isinstance(result["provenance"], dict):
        raise ValueError("invalid diagnostics/provenance")
    if result["provenance"].get("outcome_data_included") is not False or result["provenance"].get("future_data_included") is not False:
        raise ValueError("unsafe scan provenance")
    seen_symbols: set[str] = set()
    row_required = {
        "symbol", "bar_timestamp", "event_start_ts", "decision_ts", "setup_side", "setup_quality",
        "setup_quality_type", "research_eligible", "is_partial_bar", "data_quality", "required_history_bars",
        "evidence", "price", "change_1", "relative_volume", "dollar_volume", "matched_setup_id",
        "matched_setup_version", "matched_setup_name", "matched_setup_category",
    }
    for row in result["rows"]:
        if not isinstance(row, dict) or row_required - set(row):
            raise ValueError("invalid scan row")
        symbol = row["symbol"]
        if not isinstance(symbol, str) or not symbol or symbol in seen_symbols:
            raise ValueError("invalid or duplicate result symbol")
        seen_symbols.add(symbol)
        bar_ts = parse_utc(row["bar_timestamp"])
        event_start = parse_utc(row["event_start_ts"])
        decision = parse_utc(row["decision_ts"])
        if event_start > decision or decision > cutoff or bar_ts > cutoff or bar_ts != decision:
            raise ValueError("invalid row timestamps")
        if row["setup_side"] not in {"long", "short", "neutral"}:
            raise ValueError("invalid setup_side")
        quality = row["setup_quality"]
        if isinstance(quality, bool) or not isinstance(quality, (int, float)) or not 0 <= float(quality) <= 100:
            raise ValueError("setup_quality must be in [0, 100]")
        if row["setup_quality_type"] != "heuristic_score":
            raise ValueError("setup_quality_type must be heuristic_score")
        if not isinstance(row["research_eligible"], bool) or row["is_partial_bar"] is not False:
            raise ValueError("invalid research/partial flags")
        if isinstance(row["required_history_bars"], bool) or not isinstance(row["required_history_bars"], int) or row["required_history_bars"] <= 0:
            raise ValueError("required_history_bars must be positive")
        if not isinstance(row["evidence"], dict):
            raise ValueError("evidence must be an object")
