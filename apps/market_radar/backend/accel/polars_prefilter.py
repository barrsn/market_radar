"""Polars Lazy implementation of the two-stage scan's cross-sectional prefilter.

This replaces a plain Python `for row in quotes: ...` loop (previously inline
in `backend/scanner.py`) that scores, filters and ranks every symbol in the
requested universe — up to the full ~13,000-symbol US catalog — against the
quote snapshot. That loop is exactly the "cross-sectional operation looped in
Python" the 2.8 rebuild asked to remove. `backend/feature_store.py` calls
this module when Polars is available and falls back to an equivalent
pure-Python implementation otherwise; both must produce the same selection
and the same order (see `tests/test_feature_store_parity.py`).

Only the scoring/filtering/ranking is vectorized here. The ORIGINAL quote
dict for every row that survives is returned untouched plus a
`prefilter_score` key, exactly like the row shape the stdlib path and the
rest of the scanner already expect — this module never becomes the source of
truth for a row's fields, only for which rows are kept and in what order.
"""
from __future__ import annotations

from collections import Counter
from typing import Any

import polars as pl

NUMERIC_COLUMNS = ("price", "volume", "avg_volume", "dollar_volume", "change_percent",
                    "fifty_two_week_high", "fifty_two_week_low", "fifty_day_average", "two_hundred_day_average")


def _score_expr(hint: str) -> pl.Expr:
    price, volume, average, dollar_volume, change = pl.col("price"), pl.col("volume"), pl.col("average"), pl.col("dollar_volume"), pl.col("change")
    high52, low52, fifty, two_hundred = pl.col("high52"), pl.col("low52"), pl.col("fifty"), pl.col("two_hundred")
    rvol = pl.when(average > 0).then(volume / average).otherwise(0.0)
    liquidity = (dollar_volume / 100_000_000.0).clip(upper_bound=20.0)
    if hint == "momentum":
        return change.clip(lower_bound=0.0) * 500 + rvol.clip(upper_bound=6.0) * 12 + liquidity
    if hint == "leadership":
        near_high = pl.when(high52 > 0).then(price / high52).otherwise(0.0)
        trend = (fifty.is_not_null() & (price > fifty)).cast(pl.Int32) + (two_hundred.is_not_null() & (price > two_hundred)).cast(pl.Int32)
        return near_high * 60 + trend * 15 + change.clip(lower_bound=0.0) * 250 + liquidity
    if hint == "reversal":
        range_position = pl.when((high52 > low52)).then((price - low52) / (high52 - low52)).otherwise(0.5)
        extreme = pl.max_horizontal((change.abs() * 500), ((range_position - 0.5).abs() * 30))
        return extreme + rvol.clip(upper_bound=6.0) * 10 + liquidity
    if hint == "contraction":
        return liquidity + (average / 1_000_000.0).clip(upper_bound=10.0)
    if hint == "trend":
        trend = (fifty.is_not_null() & (price > fifty)).cast(pl.Int32) + (two_hundred.is_not_null() & (price > two_hundred)).cast(pl.Int32)
        return trend * 20 + change.clip(lower_bound=0.0) * 300 + liquidity
    return rvol.clip(upper_bound=8.0) * 12 + change.abs() * 350 + liquidity


def rank_and_filter(quotes: list[dict[str, Any]], hint: str, min_price: float, max_price: float,
                     min_avg_volume: float, min_dollar_volume: float, allowed_quote_types: set[str],
                     allowed_sectors: frozenset[str] = frozenset(), allowed_industries: frozenset[str] = frozenset(),
                     allowed_exchanges: frozenset[str] = frozenset(),
                     ) -> tuple[list[dict], Counter, dict[str, list[str]]]:
    if not quotes:
        return [], Counter(), {}
    frame = pl.DataFrame({
        "_idx": range(len(quotes)),
        "symbol": [str(row.get("symbol") or "") for row in quotes],
        "price": [_num(row.get("price")) for row in quotes],
        "volume": [_num(row.get("volume")) for row in quotes],
        "average": [_num(row.get("avg_volume")) for row in quotes],
        "dollar_volume": [_num(row.get("dollar_volume")) for row in quotes],
        "change": [_num(row.get("change_percent")) or 0.0 for row in quotes],
        "high52": [_num(row.get("fifty_two_week_high")) for row in quotes],
        "low52": [_num(row.get("fifty_two_week_low")) for row in quotes],
        "fifty": [_num(row.get("fifty_day_average")) for row in quotes],
        "two_hundred": [_num(row.get("two_hundred_day_average")) for row in quotes],
        "quote_type": [str(row.get("quote_type") or "").upper() for row in quotes],
        "sector": [row.get("sector") or None for row in quotes],
        "industry": [row.get("industry") or None for row in quotes],
        "exchange": [row.get("exchange") or None for row in quotes],
    }).with_columns([
        pl.col("average").is_null().alias("average_missing"),
        pl.col("dollar_volume").is_null().alias("dollar_volume_missing"),
    ]).with_columns([
        pl.col("price").fill_null(0.0).clip(lower_bound=0.0),
        pl.col("volume").fill_null(0.0).clip(lower_bound=0.0),
        pl.col("average").fill_null(0.0).clip(lower_bound=0.0),
        pl.col("dollar_volume").fill_null(0.0).clip(lower_bound=0.0),
    ])

    sector_ok = pl.col("sector").is_not_null() & pl.col("sector").is_in(list(allowed_sectors))
    industry_ok = pl.col("industry").is_not_null() & pl.col("industry").is_in(list(allowed_industries))
    exchange_ok = pl.col("exchange").is_not_null() & pl.col("exchange").is_in(list(allowed_exchanges))
    reason = (
        pl.when(pl.col("quote_type").is_in(list(allowed_quote_types)).not_() & (pl.col("quote_type") != "") & (len(allowed_quote_types) > 0))
        .then(pl.lit("unsupported_instrument_type"))
        .when((len(allowed_sectors) > 0) & sector_ok.not_()).then(pl.lit("sector_not_allowed"))
        .when((len(allowed_industries) > 0) & industry_ok.not_()).then(pl.lit("industry_not_allowed"))
        .when((len(allowed_exchanges) > 0) & exchange_ok.not_()).then(pl.lit("exchange_not_allowed"))
        .when((pl.col("price") < min_price) | (pl.col("price") > max_price)).then(pl.lit("price_out_of_range"))
        # A missing avg_volume is not a known zero: only reject for it when a real floor
        # was requested -- mirrors backend/feature_store.py::_stdlib_rank_and_filter exactly.
        .when(pl.col("average_missing") & (min_avg_volume > 0)).then(pl.lit("missing_avg_volume"))
        .when(pl.col("average") < min_avg_volume).then(pl.lit("low_average_volume"))
        # Same rule for dollar volume -- unknown is not "too small".
        .when(pl.col("dollar_volume_missing") & (min_dollar_volume > 0)).then(pl.lit("missing_dollar_volume"))
        .when(pl.col("dollar_volume") < min_dollar_volume).then(pl.lit("low_dollar_volume"))
        .otherwise(pl.lit(None))
    )
    frame = frame.with_columns(reason.alias("_reason"))

    rejected = frame.filter(pl.col("_reason").is_not_null())
    rejection_counts = Counter(dict(zip(*_group_counts(rejected))))
    rejection_samples: dict[str, list[str]] = {}
    if rejected.height:
        ordered = rejected.sort("_idx")
        for row in ordered.iter_rows(named=True):
            bucket = rejection_samples.setdefault(row["_reason"], [])
            if len(bucket) < 20:
                bucket.append(row["symbol"])

    kept = frame.filter(pl.col("_reason").is_null()).with_columns(_score_expr(hint).round(6).alias("prefilter_score"))
    kept = kept.sort(["prefilter_score", "symbol"], descending=[True, False])
    order = kept.select(["_idx", "prefilter_score"]).iter_rows()
    filtered = []
    for idx, score in order:
        row = dict(quotes[idx])
        row["prefilter_score"] = score
        filtered.append(row)
    return filtered, rejection_counts, rejection_samples


def _num(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _group_counts(frame: "pl.DataFrame") -> tuple[list[str], list[int]]:
    if not frame.height:
        return [], []
    grouped = frame.group_by("_reason").len().sort("_reason")
    return grouped["_reason"].to_list(), grouped["len"].to_list()
