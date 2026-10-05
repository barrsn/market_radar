"""Cross-sectional enrichment computed after per-symbol evaluation.

Everything here uses only the completed bars that the providers already cut at
``as_of``. The outputs are universe-relative descriptions of the scanned
sample, not forecasts: a relative-strength rating ranks symbols against the
other symbols in the same scan, and the breadth regime is a heuristic label.
"""
from __future__ import annotations

from statistics import fmean, median
from typing import Sequence

from .indicators import percent_return, sma
from .schemas import Bar

# IBD-style weighting: the most recent quarter counts twice.
RS_WEIGHTS = ((63, 0.4), (126, 0.2), (189, 0.2), (252, 0.2))
RS_MIN_BARS = 64
RS_MIN_SAMPLE = 5
BREADTH_MIN_SAMPLE = 20


def weighted_momentum(closes: Sequence[float]) -> float | None:
    """Weighted multi-horizon return; horizons without history are dropped and the weights renormalized."""
    if len(closes) < RS_MIN_BARS:
        return None
    total = 0.0
    weight_sum = 0.0
    for periods, weight in RS_WEIGHTS:
        value = percent_return(closes, periods)
        if value is None:
            continue
        total += value * weight
        weight_sum += weight
    return None if weight_sum == 0 else total / weight_sum


def rs_ratings(bars_by_symbol: dict[str, list[Bar]]) -> tuple[dict[str, dict], dict]:
    """Return per-symbol ``{"rs_rating", "rs_score"}`` (rating 1-99) and scope metadata."""
    scores: dict[str, float] = {}
    for symbol, bars in bars_by_symbol.items():
        score = weighted_momentum([bar.close for bar in bars])
        if score is not None:
            scores[symbol] = score
    meta = {
        "method": "weighted_return_percentile",
        "weights": [{"bars": periods, "weight": weight} for periods, weight in RS_WEIGHTS],
        "sample_size": len(scores),
        "min_sample": RS_MIN_SAMPLE,
        "scope": "symbols_with_bars_in_this_scan",
        "interpretation": "Rank against the other symbols in this scan only. Not a probability or expected return.",
    }
    if len(scores) < RS_MIN_SAMPLE:
        meta["status"] = "insufficient_sample"
        return {}, meta
    meta["status"] = "ok"
    out = _percentiles(scores)
    # Rank change: the same ranking computed on the bars that were complete 5 and 20 bars ago.
    for shift in (5, 20):
        past = {s: weighted_momentum([bar.close for bar in bars[:-shift]]) for s, bars in bars_by_symbol.items() if s in out}
        past_ratings = _percentiles({s: v for s, v in past.items() if v is not None}) if sum(v is not None for v in past.values()) >= RS_MIN_SAMPLE else {}
        for symbol, item in out.items():
            previous = past_ratings.get(symbol, {}).get("rs_rating")
            item[f"rs_change_{shift}"] = None if previous is None else item["rs_rating"] - previous
    meta["rank_change_bars"] = [5, 20]
    return out, meta


def _percentiles(scores: dict[str, float]) -> dict[str, dict]:
    ordered = sorted(scores.items(), key=lambda item: (item[1], item[0]))
    count = len(ordered)
    out: dict[str, dict] = {}
    index = 0
    while index < count:
        end = index
        while end + 1 < count and ordered[end + 1][1] == ordered[index][1]:
            end += 1
        # Mid-rank for ties keeps the rating independent of symbol order.
        percentile = ((index + end) / 2.0) / (count - 1) if count > 1 else 0.5
        rating = int(round(1 + percentile * 98))
        for position in range(index, end + 1):
            symbol, score = ordered[position]
            out[symbol] = {"rs_rating": rating, "rs_score": round(score, 6)}
        index = end + 1
    return out


def breadth_snapshot(bars_by_symbol: dict[str, list[Bar]]) -> dict:
    """Participation statistics over the scanned sample plus a heuristic regime label."""
    above20 = above50 = above200 = eligible20 = eligible50 = eligible200 = 0
    new_highs = new_lows = eligible52 = 0
    advancers = decliners = unchanged = 0
    returns_20: list[float] = []
    for bars in bars_by_symbol.values():
        if len(bars) < 2:
            continue
        closes = [bar.close for bar in bars]
        change = closes[-1] - closes[-2]
        advancers += change > 0
        decliners += change < 0
        unchanged += change == 0
        s20 = sma(closes, 20)
        if s20 is not None:
            eligible20 += 1
            above20 += closes[-1] > s20
        s50 = sma(closes, 50)
        if s50 is not None:
            eligible50 += 1
            above50 += closes[-1] > s50
        s200 = sma(closes, 200)
        if s200 is not None:
            eligible200 += 1
            above200 += closes[-1] > s200
        if len(bars) >= 252:
            eligible52 += 1
            prior_high = max(bar.high for bar in bars[-252:-1])
            prior_low = min(bar.low for bar in bars[-252:-1])
            new_highs += bars[-1].high > prior_high
            new_lows += bars[-1].low < prior_low
        ret20 = percent_return(closes, 20)
        if ret20 is not None:
            returns_20.append(ret20)

    def ratio(numerator: int, denominator: int) -> float | None:
        return round(numerator / denominator, 6) if denominator else None

    pct50 = ratio(above50, eligible50)
    pct200 = ratio(above200, eligible200)
    sample = eligible50
    if sample < BREADTH_MIN_SAMPLE or pct50 is None:
        regime = "insufficient_sample"
    elif pct50 >= 0.60 and (pct200 is None or pct200 >= 0.55):
        regime = "broad_participation"
    elif pct50 <= 0.40 and (pct200 is None or pct200 <= 0.45):
        regime = "weak_participation"
    else:
        regime = "mixed_participation"
    return {
        "scope": "symbols_with_bars_in_this_scan",
        "sample_size": sample,
        "min_sample": BREADTH_MIN_SAMPLE,
        "advancers": advancers,
        "decliners": decliners,
        "unchanged": unchanged,
        "pct_above_sma20": ratio(above20, eligible20),
        "pct_above_sma50": pct50,
        "pct_above_sma200": pct200,
        "new_52w_highs": new_highs,
        "new_52w_lows": new_lows,
        "high_low_sample": eligible52,
        "median_return_20": round(median(returns_20), 6) if returns_20 else None,
        "mean_return_20": round(fmean(returns_20), 6) if returns_20 else None,
        "regime": regime,
        "regime_type": "heuristic_label",
        "regime_rule": "broad: >=60% above SMA50 and >=55% above SMA200; weak: <=40% and <=45%; otherwise mixed; needs >=20 symbols",
    }
