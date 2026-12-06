"""Cross-sectional feature/prefilter engine with an accelerated and a stdlib path.

`rank_and_filter_quotes` replaces the Python `for row in quotes: ...` loop
that used to live inline in `ScanEngine._prepare_symbols` (scanner.py). That
loop scores, liquidity-filters and ranks every symbol in the requested
universe against a quote snapshot — up to the full ~13,000-symbol US catalog
in a full-market two-stage scan — which is exactly the kind of cross-
sectional, embarrassingly-parallel operation that should never be a Python
per-row loop at that scale.

Two implementations exist and must agree bit-for-bit on which rows survive
and in what order (`tests/test_feature_store_parity.py` proves it on
realistic synthetic data, including every `prefilter_hint` and edge cases:
missing fields, zero average volume, quote-type rejection, price boundaries,
and score ties):

- `backend.accel.polars_prefilter` (Polars Lazy/eager expressions), used
  automatically when Polars is importable in this interpreter.
- `_stdlib_rank_and_filter` below (plain Python), always available, and the
  fallback in standalone/zero-install mode.

Neither path performs network I/O — the quote snapshot must already be in
memory (spec: "quick filters and sorting must never perform network calls").
No calculation here estimates a missing value; a missing input either fails
its filter clause or is excluded from a trend/near-high term, never guessed.
"""
from __future__ import annotations

from collections import Counter
from typing import Any, Literal

from . import accel
from .data_contracts import is_derivative_listing

Backend = Literal["auto", "polars", "stdlib"]


def _prefilter_score(quote: dict, hint: str) -> float:
    """The stdlib scoring formula. `backend.accel.polars_prefilter._score_expr`
    is the vectorized mirror of exactly this function — keep them in sync."""
    price = max(float(quote.get("price") or 0.0), 0.0)
    volume = max(float(quote.get("volume") or 0.0), 0.0)
    average = max(float(quote.get("avg_volume") or 0.0), 0.0)
    dollar_volume = max(float(quote.get("dollar_volume") or 0.0), 0.0)
    change = float(quote.get("change_percent") or 0.0)
    rvol = volume / average if average > 0 else 0.0
    high52 = quote.get("fifty_two_week_high")
    low52 = quote.get("fifty_two_week_low")
    fifty = quote.get("fifty_day_average")
    two_hundred = quote.get("two_hundred_day_average")
    liquidity = min(dollar_volume / 100_000_000.0, 20.0)
    if hint == "momentum":
        score = max(change, 0.0) * 500 + min(rvol, 6.0) * 12 + liquidity
    elif hint == "leadership":
        near_high = price / float(high52) if high52 and float(high52) > 0 else 0.0
        trend = (1 if fifty and price > float(fifty) else 0) + (1 if two_hundred and price > float(two_hundred) else 0)
        score = near_high * 60 + trend * 15 + max(change, 0.0) * 250 + liquidity
    elif hint == "reversal":
        range_position = (price - float(low52)) / (float(high52) - float(low52)) if high52 and low52 and float(high52) > float(low52) else 0.5
        extreme = max(abs(change) * 500, abs(range_position - 0.5) * 30)
        score = extreme + min(rvol, 6.0) * 10 + liquidity
    elif hint == "contraction":
        score = liquidity + min(average / 1_000_000.0, 10.0)
    elif hint == "trend":
        trend = (1 if fifty and price > float(fifty) else 0) + (1 if two_hundred and price > float(two_hundred) else 0)
        score = trend * 20 + max(change, 0.0) * 300 + liquidity
    else:
        score = min(rvol, 8.0) * 12 + abs(change) * 350 + liquidity
    return round(score, 6)  # rounded in both paths so float-order noise can never flip a near-tied sort


def _stdlib_rank_and_filter(quotes: list[dict], hint: str, min_price: float, max_price: float,
                             min_avg_volume: float, min_dollar_volume: float, allowed_quote_types: set[str],
                             allowed_sectors: frozenset[str] = frozenset(), allowed_industries: frozenset[str] = frozenset(),
                             allowed_exchanges: frozenset[str] = frozenset(),
                             ) -> tuple[list[dict], Counter, dict[str, list[str]]]:
    filtered: list[dict] = []
    rejection_counts: Counter = Counter()
    rejection_samples: dict[str, list[str]] = {}
    for row in quotes:
        price = float(row.get("price") or 0.0)
        avg_volume_raw = row.get("avg_volume")
        avg_volume_missing = avg_volume_raw is None
        avg_volume = float(avg_volume_raw) if not avg_volume_missing else 0.0
        dollar_volume_raw = row.get("dollar_volume")
        dollar_volume_missing = dollar_volume_raw is None
        dollar_volume = float(dollar_volume_raw) if not dollar_volume_missing else 0.0
        quote_type = str(row.get("quote_type") or "").upper()
        sector = row.get("sector") or None
        industry = row.get("industry") or None
        exchange = row.get("exchange") or None
        reason = None
        if quote_type and allowed_quote_types and quote_type not in allowed_quote_types:
            reason = "unsupported_instrument_type"
        elif allowed_quote_types and "WARRANT" not in allowed_quote_types and is_derivative_listing(row.get("symbol", ""), row.get("name")):
            # Yahoo labels many warrants/units/rights EQUITY; the symbol says what they are.
            reason = "derivative_listing"
        elif allowed_sectors and sector not in allowed_sectors:
            reason = "sector_not_allowed"
        elif allowed_industries and industry not in allowed_industries:
            reason = "industry_not_allowed"
        elif allowed_exchanges and exchange not in allowed_exchanges:
            reason = "exchange_not_allowed"
        elif price < min_price or price > max_price:
            reason = "price_out_of_range"
        # A missing avg_volume is not a known zero: only reject for it when a real floor
        # was requested (min_avg_volume > 0) -- there is nothing to check against a
        # missing value when no floor was asked for, so it must not be excluded either.
        elif avg_volume_missing and min_avg_volume > 0:
            reason = "missing_avg_volume"
        elif avg_volume < min_avg_volume:
            reason = "low_average_volume"
        # Same rule for dollar volume: unknown is not "too small". Only a requested floor
        # makes a missing value a reason to exclude, and it is labelled as missing so the
        # funnel never reports an unmeasured symbol as one that failed a measurement.
        elif dollar_volume_missing and min_dollar_volume > 0:
            reason = "missing_dollar_volume"
        elif dollar_volume < min_dollar_volume:
            reason = "low_dollar_volume"
        if reason:
            rejection_counts[reason] += 1
            sample = rejection_samples.setdefault(reason, [])
            if len(sample) < 20:
                sample.append(str(row.get("symbol") or ""))
            continue
        row = dict(row)
        row["prefilter_score"] = _prefilter_score(row, hint)
        filtered.append(row)
    filtered.sort(key=lambda row: (-float(row["prefilter_score"]), row["symbol"]))
    return filtered, rejection_counts, rejection_samples


def rank_and_filter_quotes(quotes: list[dict], hint: str, min_price: float, max_price: float,
                            min_avg_volume: float, min_dollar_volume: float, allowed_quote_types: set[str],
                            allowed_sectors: frozenset[str] = frozenset(), allowed_industries: frozenset[str] = frozenset(),
                            allowed_exchanges: frozenset[str] = frozenset(),
                            backend: Backend = "auto") -> tuple[list[dict], Counter, dict[str, list[str]], str]:
    """Returns (filtered_rows, rejection_counts, rejection_samples, backend_used).

    `backend="auto"` deliberately stays on stdlib even when Polars is importable.
    `tools/bench_prefilter.py`, run under algotds (real Polars), measured Polars
    ~3-4x SLOWER than the stdlib loop at every tested scale (500 / 3,000 /
    13,000 rows) for this exact call shape: building a DataFrame from a Python
    list-of-dicts and unpacking the survivors back to dicts costs more per call
    than the single scoring column's vectorized win recovers. See the benchmark
    table in docs/RELEASE_2.7_SPEC_COVERAGE_HE.md — this is measured, not
    assumed. Pass backend="polars" explicitly to force it (the parity test
    does, to keep proving the two paths agree). Revisit this default once the
    feature store holds a persistent, already-columnar multi-feature snapshot
    (SMA/RSI/MACD/ATR%/RVOL/rank/...) that many filter calls reuse without
    rebuilding it from scratch each time — that is the shape where a DataFrame
    conversion cost is paid once and Polars should actually win.
    """
    use_polars = backend == "polars"
    if use_polars:
        from .accel import polars_prefilter
        filtered, counts, samples = polars_prefilter.rank_and_filter(quotes, hint, min_price, max_price, min_avg_volume, min_dollar_volume, allowed_quote_types, allowed_sectors, allowed_industries, allowed_exchanges)
        return filtered, counts, samples, "polars"
    filtered, counts, samples = _stdlib_rank_and_filter(quotes, hint, min_price, max_price, min_avg_volume, min_dollar_volume, allowed_quote_types, allowed_sectors, allowed_industries, allowed_exchanges)
    return filtered, counts, samples, "stdlib"


def status() -> dict[str, Any]:
    return {"accelerated_available": accel.has_polars(), "capabilities": accel.capability_report()}


def liquidity_rank_key(row: dict) -> tuple[float, float, str]:
    """(1) average dollar volume, descending -- price times the provider's own trailing
    average *share* volume (`avg_volume`), since no provider this app talks to supplies a
    separate trailing average *dollar*-volume series to rank on; (2) average share volume,
    descending, as a tie-break; (3) symbol, ascending, as the final deterministic tie-break.
    Never a provider/catalog-order truncation -- see apply_liquidity_tier."""
    price = float(row.get("price") or 0.0)
    avg_volume = float(row.get("avg_volume") or 0.0)
    avg_dollar_volume = price * avg_volume
    return (-avg_dollar_volume, -avg_volume, str(row.get("symbol") or ""))


def apply_liquidity_tier(rows: list[dict], limit: int) -> list[dict]:
    """The deterministic "Top N most liquid" universe preset (Top 500/1,000/3,000/5,000/
    Custom N). Ranks the full quote snapshot by `liquidity_rank_key` and keeps the first
    `limit` rows -- a real liquidity ranking, not a truncation of whatever order the
    provider or catalog happened to return rows in."""
    if limit <= 0:
        return []
    return sorted(rows, key=liquidity_rank_key)[:limit]
