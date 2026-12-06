"""Sector and industry relative-strength ranking off the published feature snapshot.

A group's strength is the MEDIAN whole-market RS rating (``rs_rating_market``, 1-99) of its
rated constituents -- the median, so one squeezed micro cap cannot carry a whole industry.
Groups are ranked 1..N on it; the same ranking is recomputed from the ratings as they stood
5 and 20 completed sessions ago (prefix-only closes, see ``CloseHistory.market_ratings``)
to give a rank change. Minimum 3 rated constituents per group, after
xang1234/stock-screener's group ranking (Apache-2.0); there the ranking is a cap-weighted
mean and has no rank change -- both differ here on purpose.

Descriptive only: a strong group is one whose members did well over the last 1-12 months.
It is not a forecast. Classification comes from the provider's sector/industry strings
(Nasdaq screener taxonomy), not GICS.
"""
from __future__ import annotations

from statistics import fmean, median
from typing import Any, Iterable, Mapping

MIN_RATED_MEMBERS = 3
STRONG_RATING = 80
LEADERS_PER_GROUP = 3
# A sector/industry table is a statement about the MARKET. Built from a 68-symbol watchlist
# scan it would rank "Energy" on 3 names and look exactly as authoritative -- measured live
# 2026-12-03 when a narrow scan replaced the full-market snapshot. Below this many snapshot
# symbols the ranking is reported unavailable instead.
MIN_UNIVERSE_SYMBOLS = 1000
# Leaders are what a user clicks through to, so they must be tradeable; the group
# statistics themselves still use every rated member (dropping them would bias the median).
LEADER_MIN_PRICE = 5.0
LEADER_MIN_AVG_DOLLAR_VOLUME = 5_000_000.0
LEADER_RULE = f"leaders: price >= ${LEADER_MIN_PRICE:g} and average daily dollar volume >= ${LEADER_MIN_AVG_DOLLAR_VOLUME / 1e6:g}M"
DIMENSIONS = ("sector", "industry")
METHOD = (
    "rank by median rs_rating_market (balanced 21/63/126/189/252-session RS, 1-99) of rated "
    f"constituents, min {MIN_RATED_MEMBERS}; rank change vs the same ranking 5 and 20 sessions ago"
)


def _rank(groups: Mapping[str, list[float]]) -> dict[str, int]:
    """1 = strongest. Ties broken by mean rating, then by name, so ranks are deterministic."""
    eligible = [(name, values) for name, values in groups.items() if len(values) >= MIN_RATED_MEMBERS]
    ordered = sorted(eligible, key=lambda item: (-median(item[1]), -fmean(item[1]), item[0]))
    return {name: position for position, (name, _) in enumerate(ordered, start=1)}


def _leader_eligible(row: Any) -> bool:
    last, avg_volume = row.get("last"), row.get("avg_volume")
    return last is not None and avg_volume is not None and last >= LEADER_MIN_PRICE and last * avg_volume >= LEADER_MIN_AVG_DOLLAR_VOLUME


def _members(rows: Iterable[Any], dimension: str) -> dict[str, list[Any]]:
    out: dict[str, list[Any]] = {}
    for row in rows:
        name = row.get(dimension)
        if name:
            out.setdefault(str(name), []).append(row)
    return out


def group_rankings(rows: Iterable[Any], ratings_by_lag: Mapping[int, Mapping[str, float]], dimension: str) -> list[dict[str, Any]]:
    """Ranked groups for one dimension. ``rows`` are snapshot FeatureRows (anything with
    ``.symbol`` and ``.get``); ``ratings_by_lag`` maps a session look-back to ratings."""
    if dimension not in DIMENSIONS:
        raise ValueError(f"unsupported dimension {dimension!r}")
    members = _members(rows, dimension)
    now = ratings_by_lag.get(0) or {}
    ranks: dict[int, dict[str, int]] = {}
    for lag, ratings in ratings_by_lag.items():
        ranks[lag] = _rank({name: [ratings[r.symbol] for r in group if r.symbol in ratings] for name, group in members.items()})

    out: list[dict[str, Any]] = []
    for name, rank in ranks.get(0, {}).items():
        group = members[name]
        rated = [r for r in group if r.symbol in now]
        values = [now[r.symbol] for r in rated]
        rs20 = [r.get("rs_market") for r in rated if r.get("rs_market") is not None]
        changes = [r.get("change_pct") for r in group if r.get("change_pct") is not None]
        leaders = sorted([r for r in rated if _leader_eligible(r)], key=lambda r: (-now[r.symbol], -(r.get("rs_market") or float("-inf")), r.symbol))[:LEADERS_PER_GROUP]
        item: dict[str, Any] = {
            "dimension": dimension,
            "name": name,
            "rank": rank,
            "group_count": len(ranks[0]),
            "members": len(group),
            "rated": len(rated),
            "median_rating": round(median(values), 1),
            "mean_rating": round(fmean(values), 1),
            "strong_share": round(sum(v >= STRONG_RATING for v in values) / len(values), 4),
            # median 20-session return in excess of SPY, fraction; None when unknown
            "median_rs_20": round(median(rs20), 6) if rs20 else None,
            # today's participation among members with a known change -- unknown is not down
            "advancers_share": round(sum(c > 0 for c in changes) / len(changes), 4) if changes else None,
            "change_known": len(changes),
            "leaders": [{"symbol": r.symbol, "rating": now[r.symbol], "name": r.get("name")} for r in leaders],
        }
        if dimension == "industry":
            sectors = [r.get("sector") for r in group if r.get("sector")]
            item["sector"] = max(set(sectors), key=sectors.count) if sectors else None
        for lag in sorted(lag for lag in ratings_by_lag if lag):
            previous = ranks.get(lag, {}).get(name)
            item[f"rank_{lag}_ago"] = previous
            # positive = moved UP the table (smaller rank number); None if not ranked then
            item[f"rank_change_{lag}"] = None if previous is None else previous - rank
        out.append(item)
    out.sort(key=lambda item: item["rank"])
    return out


def snapshot_groups(rows: Iterable[Any], ratings_by_lag: Mapping[int, Mapping[str, float]], session: str | None) -> dict[str, Any]:
    rows = list(rows)
    return {
        "session": session,
        "method": METHOD,
        "leader_rule": LEADER_RULE,
        "universe_symbols": len(rows),
        "rated_symbols": sum(1 for row in rows if row.symbol in (ratings_by_lag.get(0) or {})),
        "classification": "provider sector/industry strings (Nasdaq screener taxonomy), not GICS",
        "lags": sorted(lag for lag in ratings_by_lag if lag),
        **{dimension: group_rankings(rows, ratings_by_lag, dimension) for dimension in DIMENSIONS},
    }
