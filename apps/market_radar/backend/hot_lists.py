"""HotListEngine (2.9, Phase 3): ranked snapshot views, never a repeated ScanEngine call.

Input is `FeatureSnapshot` + `HotListSpec` (+ an optional universe predicate derived
from `UniverseSpec`); output is a `HotListResult`. Every list operates on an already-
published Snapshot via `backend/feature_snapshot.py`'s query layer -- no provider call,
no history fetch, no rolling-indicator recomputation (the same zero-network guarantee
`tests/test_feature_snapshot.py::NetworkGuardTests` already proves for the query layer
itself; `tests/test_hot_lists.py` proves it again for every registered list).

A list whose required fields have zero coverage in the current snapshot (e.g.
`highest_dollar_rvol` when no provider here supplies trade-level dollar RVOL, or any
velocity list on a daily-only snapshot) returns `status="unavailable"` with the exact
missing fields named -- never an empty list that looks like "scanned, no matches".
NO_DATA (unavailable) must never be presented as NO_MATCH (a real, computed result of
zero rows).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Sequence

from .feature_snapshot import FeatureRow, Snapshot, query_multi_sort, query_project

SUPPORTED_LIMITS: tuple[int | str, ...] = (10, 20, 50, 100, 250, "ALL")
MIN_FIELD_COVERAGE = 0.01  # at least 1% of rows must carry a real value, or the list is UNAVAILABLE
# Every list row carries the same context columns, so a list can be shown as a full grid
# (price, change, volume, liquidity, RS, distance to the 52-week high) and not only as
# "symbol + the one ranking number". Fields missing from a row stay null -- unknown.
CONTEXT_FIELDS = ("symbol", "name", "last", "change_pct", "from_open_pct", "volume", "avg_volume", "rel_volume",
                  "rvol_pace", "dollar_volume", "market_cap", "rs_rating_market", "rs_market", "dist_52w_high_pct",
                  "gap_pct", "gap_held_pct", "range_position", "trend_up_score", "trend_down_score", "trend_state",
                  "session_elapsed_pct", "sector", "industry", "security_type", "feature_tier")


@dataclass(frozen=True, slots=True)
class HotListSpec:
    id: str
    display_name: str
    category: str
    description: str
    required_fields: tuple[str, ...]
    ranking_fields: tuple[tuple[str, bool], ...]  # (field, descending), in priority order
    filter_expression: str | None = None
    default_limit: int = 50
    supported_sessions: tuple[str, ...] = ("regular",)
    provider_requirements: tuple[str, ...] = ()
    refresh_policy: str = "per_snapshot"


@dataclass(frozen=True, slots=True)
class HotListResult:
    id: str
    status: str  # "ok" | "unavailable"
    missing_capabilities: tuple[str, ...]
    rows: tuple[dict[str, Any], ...]
    limit_applied: int | str | None
    eligible_count: int
    snapshot_id: str
    generated_at: str
    # Carried from the spec so a client can label and format a list without keeping its
    # own copy of the registry (which would silently drift from it).
    display_name: str = ""
    category: str = ""
    ranking_field: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "status": self.status, "missing_capabilities": list(self.missing_capabilities),
            "rows": list(self.rows), "limit_applied": self.limit_applied, "eligible_count": self.eligible_count,
            "snapshot_id": self.snapshot_id, "generated_at": self.generated_at,
            "display_name": self.display_name, "category": self.category, "ranking_field": self.ranking_field,
        }


def _field_coverage(rows: Sequence[FeatureRow], field: str) -> float:
    if not rows:
        return 0.0
    return sum(row.get(field) is not None for row in rows) / len(rows)


def run_hot_list(snapshot: Snapshot, spec: HotListSpec, limit: int | str | None = None,
                  universe_predicate: Callable[[FeatureRow], bool] | None = None,
                  projection_fields: Sequence[str] | None = None) -> HotListResult:
    """Never touches a provider -- everything here reads `snapshot.rows`, already
    published. `universe_predicate` (from an active UniverseSpec) is applied before
    ranking, so a Hot List always obeys the same universe filters a scan would."""
    limit = limit if limit is not None else spec.default_limit
    if limit != "ALL" and limit not in SUPPORTED_LIMITS:
        raise ValueError(f"unsupported hot list limit: {limit!r}; use one of {SUPPORTED_LIMITS}")

    label = (spec.display_name, spec.category, spec.ranking_fields[0][0] if spec.ranking_fields else "")
    missing = [field for field in spec.required_fields if _field_coverage(snapshot.rows, field) < MIN_FIELD_COVERAGE]
    if missing:
        return HotListResult(spec.id, "unavailable", tuple(missing), (), limit, 0,
                              snapshot.metadata.snapshot_id, snapshot.metadata.created_at, *label)

    eligible = snapshot.rows
    if universe_predicate is not None:
        eligible = tuple(row for row in eligible if universe_predicate(row))
    if spec.filter_expression:
        from .feature_snapshot import apply_scan_dsl, compile_scan_dsl
        eligible = apply_scan_dsl(eligible, compile_scan_dsl(spec.filter_expression))
    # Only rows that actually carry every required field survive ranking -- a row
    # missing e.g. tod_rvol must not be silently ranked as if it were the lowest value.
    eligible = tuple(row for row in eligible if all(row.get(f) is not None for f in spec.required_fields))

    ranked = query_multi_sort(eligible, list(spec.ranking_fields))
    limited = ranked if limit == "ALL" else ranked[:limit]
    fields = projection_fields if projection_fields is not None else tuple(dict.fromkeys(
        list(CONTEXT_FIELDS) + [f for f, _ in spec.ranking_fields]
    ))
    projected = query_project(limited, list(fields), limit=None if limit == "ALL" else limit)
    return HotListResult(spec.id, "ok", (), tuple(projected), limit, len(eligible),
                          snapshot.metadata.snapshot_id, snapshot.metadata.created_at, *label)


def run_all_hot_lists(snapshot: Snapshot, specs: Sequence[HotListSpec] | None = None,
                       universe_predicate: Callable[[FeatureRow], bool] | None = None,
                       limit: int | str | None = None) -> dict[str, HotListResult]:
    registry = specs if specs is not None else HOT_LIST_REGISTRY.values()
    return {spec.id: run_hot_list(snapshot, spec, limit=limit, universe_predicate=universe_predicate)
            for spec in registry}


# ---------------------------------------------------------------------------
# Initial Hot List registry (Section 31) -- only lists whose required fields
# FeatureSnapshot actually computes. Velocity lists (fastest_1m/5m/... ) and
# highest_dollar_rvol are deliberately NOT registered yet: this app's providers do not
# supply per-symbol intraday trade-rate/dollar-RVOL data across a full-market sweep, so
# registering them would either fabricate a ranking or require them to always report
# "unavailable" -- neither is worth shipping until a provider genuinely supports them.
# When a provider gains that capability, register the list rather than fake the field.
# ---------------------------------------------------------------------------
def _spec(id_, name, category, description, required, ranking, **kwargs) -> HotListSpec:
    return HotListSpec(id_, name, category, description, tuple(required), tuple(ranking), **kwargs)


_REGISTRY_ENTRIES = [
    # PRICE
    _spec("top_pct_gainers", "Top % Gainers", "price", "Largest positive change_pct.",
          ["change_pct"], [("change_pct", True)]),
    _spec("top_pct_losers", "Top % Losers", "price", "Largest negative change_pct.",
          ["change_pct"], [("change_pct", False)]),
    _spec("top_dollar_gainers", "Top $ Gainers", "price", "Largest positive change_dollar.",
          ["change_dollar"], [("change_dollar", True)]),
    _spec("top_dollar_losers", "Top $ Losers", "price", "Largest negative change_dollar.",
          ["change_dollar"], [("change_dollar", False)]),
    _spec("from_open_pct_gainers", "From-Open % Gainers", "price", "Largest positive from_open_pct.",
          ["from_open_pct"], [("from_open_pct", True)]),
    _spec("from_open_pct_losers", "From-Open % Losers", "price", "Largest negative from_open_pct.",
          ["from_open_pct"], [("from_open_pct", False)]),
    # ACTIVITY
    _spec("most_active_shares", "Most Active (Shares)", "activity", "Highest volume.",
          ["volume"], [("volume", True)]),
    _spec("most_active_dollar_volume", "Most Active ($ Volume)", "activity", "Highest dollar_volume.",
          ["dollar_volume"], [("dollar_volume", True)]),
    _spec("unusual_volume", "Unusual Volume", "activity",
          "Today's volume vs the average daily volume (partial day while the market is open, so it understates). Average volume >= 100K.",
          ["rel_volume"], [("rel_volume", True), ("dollar_volume", True)], filter_expression="rel_volume >= 2 and avg_volume >= 100000"),
    _spec("unusual_volume_up", "Unusual Volume · Up", "activity",
          "Relative volume >= 2 on an up day. Volume with price, not a forecast.",
          ["rel_volume", "change_pct"], [("rel_volume", True), ("change_pct", True)], filter_expression="rel_volume >= 2 and change_pct > 0 and avg_volume >= 100000"),
    _spec("volume_pace_leaders", "Volume Pace Leaders", "activity",
          "Today's volume vs what an average day has traded BY THIS TIME of the session (generic U-shaped intraday profile; an estimate). Fair from the first 15 minutes, unlike plain relative volume. Average volume >= 100K.",
          ["rvol_pace"], [("rvol_pace", True), ("dollar_volume", True)], filter_expression="rvol_pace >= 2 and avg_volume >= 100000"),
    _spec("highest_tod_rvol", "Highest TOD RVOL", "activity",
          "Highest time-of-day relative volume (cumulative volume through session minute T vs the historical median through the same minute). Intraday snapshots only.",
          ["tod_rvol"], [("tod_rvol", True)]),
    # VOLATILITY
    _spec("largest_atr_pct", "Largest ATR %", "volatility", "Highest atr_pct.",
          ["atr_pct"], [("atr_pct", True)]),
    _spec("largest_session_range_pct", "Largest Session Range %", "volatility", "Highest session_range_pct.",
          ["session_range_pct"], [("session_range_pct", True)]),
    # LEVELS
    _spec("new_hod", "New HOD", "levels", "Currently at a new high of day (is_new_hod == true).",
          ["is_new_hod"], [("distance_hod_pct", False), ("change_pct", True)], filter_expression="is_new_hod == true"),
    _spec("new_lod", "New LOD", "levels", "Currently at a new low of day (is_new_lod == true).",
          ["is_new_lod"], [("distance_lod_pct", True), ("change_pct", False)], filter_expression="is_new_lod == true"),
    _spec("new_20d_high", "New 20D High", "levels", "Currently at a new 20-day high (is_new_20d_high == true).",
          ["is_new_20d_high"], [("change_pct", True)], filter_expression="is_new_20d_high == true"),
    _spec("new_20d_low", "New 20D Low", "levels", "Currently at a new 20-day low (is_new_20d_low == true).",
          ["is_new_20d_low"], [("change_pct", False)], filter_expression="is_new_20d_low == true"),
    _spec("new_52w_high", "New 52W High", "levels", "Currently at a new 52-week high (is_new_52w_high == true).",
          ["is_new_52w_high"], [("change_pct", True)], filter_expression="is_new_52w_high == true"),
    _spec("new_52w_low", "New 52W Low", "levels", "Currently at a new 52-week low (is_new_52w_low == true).",
          ["is_new_52w_low"], [("change_pct", False)], filter_expression="is_new_52w_low == true"),
    _spec("near_52w_high", "Near 52W High", "levels", f"Within {2.0}% of the 52-week high.",
          ["dist_52w_high_pct"], [("dist_52w_high_pct", False)], filter_expression="dist_52w_high_pct >= -2"),
    _spec("rs_leaders_near_high", "RS Leaders Near Highs", "leadership",
          "RS rating >= 80 and within 5% of the 52-week high: strong multi-month leadership still near its highs. Descriptive, not a forecast.",
          ["rs_rating_market", "dist_52w_high_pct"], [("rs_rating_market", True), ("dist_52w_high_pct", False)],
          filter_expression="rs_rating_market >= 80 and dist_52w_high_pct >= -5"),
    # INTRADAY TREND (quote tier: every symbol in the snapshot, no extra provider call)
    _spec("intraday_trend_up", "Intraday Trend · Up", "intraday_trend",
          "Trend-day score >= 60: up on the day and from the open, last price near the high of the day, volume ahead of pace, RS leader, above its 50/200-day. 0-100, a priori weights, descriptive -- not a forecast.",
          ["trend_up_score"], [("trend_up_score", True), ("rvol_pace", True)], filter_expression="trend_up_score >= 60 and from_open_pct > 0 and change_pct > 0 and avg_volume >= 100000"),
    _spec("intraday_trend_down", "Intraday Trend · Down", "intraday_trend",
          "Trend-day score >= 60 on the short side: down on the day and from the open, near the low of the day, volume ahead of pace, RS laggard, below its 50/200-day.",
          ["trend_down_score"], [("trend_down_score", True), ("rvol_pace", True)], filter_expression="trend_down_score >= 60 and from_open_pct < 0 and change_pct < 0 and avg_volume >= 100000"),
    _spec("gap_and_go", "Gap & Go (gap held)", "intraday_trend",
          "Gapped up >= 2%, still holding >= 75% of the gap, above the open and in the upper half of the day's range.",
          ["gap_held_pct", "range_position"], [("gap_held_pct", True), ("rvol_pace", True)],
          filter_expression="gap_pct >= 2 and gap_held_pct >= 75 and from_open_pct > 0 and range_position >= 0.5 and avg_volume >= 100000"),
    _spec("gap_fade", "Gap Fade (gap filled)", "intraday_trend",
          "Gapped up >= 2% and has given back more than 75% of the gap (gap_held_pct < 25): failed gap.",
          ["gap_held_pct"], [("gap_held_pct", False), ("gap_pct", True)], filter_expression="gap_pct >= 2 and gap_held_pct < 25 and avg_volume >= 100000"),
    _spec("gap_down_reclaim", "Gap Down Reclaim", "intraday_trend",
          "Gapped down >= 2% and now trades above the open in the upper half of the range: buyers absorbed the gap.",
          ["gap_pct", "range_position"], [("from_open_pct", True), ("range_position", True)],
          filter_expression="gap_pct <= -2 and from_open_pct > 0 and range_position >= 0.5 and avg_volume >= 100000"),
    _spec("closing_at_highs", "Holding Highs on Volume", "intraday_trend",
          "Up >= 2% with the last price in the top 10% of the day's range and volume ahead of pace (rvol_pace >= 1.5).",
          ["range_position", "rvol_pace"], [("rvol_pace", True), ("change_pct", True)],
          filter_expression="range_position >= 0.9 and change_pct >= 2 and rvol_pace >= 1.5 and avg_volume >= 100000"),
    # GAP
    _spec("gap_up", "Gap Up", "gap", "Positive gap_pct.", ["gap_pct"], [("gap_pct", True)], filter_expression="gap_pct > 0"),
    _spec("gap_down", "Gap Down", "gap", "Negative gap_pct.", ["gap_pct"], [("gap_pct", False)], filter_expression="gap_pct < 0"),
    # LEADERSHIP
    _spec("market_rs_leaders", "Market RS Leaders", "leadership", "Highest rs_market (vs SPY, 20D).",
          ["rs_market"], [("rs_market", True)]),
    _spec("sector_rs_leaders", "Sector RS Leaders", "leadership", "Highest rs_sector (vs in-snapshot sector group, synthetic equal-weight, min. 3 constituents).",
          ["rs_sector"], [("rs_sector", True)]),
    _spec("industry_rs_leaders", "Industry RS Leaders", "leadership", "Highest rs_industry (vs in-snapshot industry group, synthetic equal-weight, min. 3 constituents).",
          ["rs_industry"], [("rs_industry", True)]),
    # 12-month leadership across the WHOLE market, from the quote sweep rather than bars.
    # A different horizon from the 20D lists above, so a different list -- never merged.
    _spec("rs_52w_leaders", "RS Leaders (52W)", "leadership",
          "Highest 12-month return percentile across every quoted symbol in the snapshot.",
          ["rs_52w_rank"], [("rs_52w_rank", True), ("return_52w_pct", True)]),
    _spec("sector_rs_52w_leaders", "Sector Leaders (52W)", "leadership",
          "Highest 12-month return percentile within the symbol's own sector (min. 5 constituents).",
          ["rs_52w_sector_rank"], [("rs_52w_sector_rank", True), ("return_52w_pct", True)]),
    _spec("industry_rs_52w_leaders", "Industry Leaders (52W)", "leadership",
          "Highest 12-month return percentile within the symbol's own industry (min. 5 constituents).",
          ["rs_52w_industry_rank"], [("rs_52w_industry_rank", True), ("return_52w_pct", True)]),
    # Multi-horizon (1-12 month) rating from the cached daily-close history tier.
    _spec("rs_rating_leaders", "RS Rating Leaders", "leadership",
          "Highest balanced RS rating (1-99; 21/63/126/189/252-session percentiles, weighted 0.20/0.30/0.20/0.15/0.15). Not the official IBD rating.",
          ["rs_rating_market"], [("rs_rating_market", True), ("rs_market", True)]),
]
HOT_LIST_REGISTRY: dict[str, HotListSpec] = {spec.id: spec for spec in _REGISTRY_ENTRIES}
