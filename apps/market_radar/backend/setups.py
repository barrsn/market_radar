from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from statistics import fmean
from typing import Callable, Sequence

from .indicators import (
    average_true_range,
    bollinger_width,
    rolling_bollinger_width,
    clamp,
    close_location,
    commodity_channel_index,
    ema_series,
    linear_slope,
    macd_histogram,
    percent_return,
    relative_volume,
    rsi_series,
    sma,
    standard_deviation,
    swing_high_indices,
)
from .schemas import Bar, SetupResult, parse_utc
from .setup_common import common_evidence, insufficient, rules_quality, rules_result, threshold_quality, vectors
from .intraday import INTRADAY_DEFINITIONS
from .patterns import PATTERN_DEFINITIONS
from .vsa import VSA_DEFINITIONS


@dataclass(frozen=True)
class SetupDefinition:
    setup_id: str
    setup_version: str
    display_name: str
    category: str
    description: str
    supported_timeframes: tuple[str, ...]
    required_history_bars: int
    decision_window_bars: int
    directional: str
    features: tuple[str, ...]
    thresholds: dict[str, float]
    exclusion_rules: tuple[str, ...]
    quality_score_definition: str
    evaluator: Callable[[list[Bar], dict[str, float]], SetupResult]
    tags: tuple[str, ...] = ()
    prefilter_hint: str = "liquidity"
    pack_members: tuple[str, ...] = ()

    def public_dict(self) -> dict:
        return {
            "setup_id": self.setup_id,
            "setup_version": self.setup_version,
            "display_name": self.display_name,
            "category": self.category,
            "description": self.description,
            "supported_timeframes": list(self.supported_timeframes),
            "required_history_bars": self.required_history_bars,
            "decision_window_bars": self.decision_window_bars,
            "directional": self.directional,
            "features": list(self.features),
            "thresholds": self.thresholds,
            "exclusion_rules": list(self.exclusion_rules),
            "quality_score_definition": self.quality_score_definition,
            "tags": list(self.tags),
            "prefilter_hint": self.prefilter_hint,
            "pack_members": list(self.pack_members),
        }


_vectors = vectors
_common_evidence = common_evidence
_insufficient = insufficient


def momentum_acceleration(bars: list[Bar], t: dict[str, float]) -> SetupResult:
    _, highs, lows, closes, volumes = _vectors(bars)
    ret5 = percent_return(closes, 5)
    ret10 = percent_return(closes, 10)
    rvol = relative_volume(volumes, 20)
    atr = average_true_range(highs, lows, closes, 14)
    acceleration = None if ret5 is None or ret10 is None else ret5 - ret10 / 2.0
    if None in (ret5, rvol, acceleration, atr):
        return _insufficient("long", "Momentum acceleration requires 21 complete bars")
    matched = ret5 >= t["return_5_min"] and rvol >= t["relative_volume_min"] and acceleration >= t["acceleration_min"]
    quality = threshold_quality([(ret5 / t["return_5_min"], 0.3), (rvol / t["relative_volume_min"], 0.35), (acceleration / t["acceleration_min"], 0.35)])
    evidence = {**_common_evidence(bars), "return_5": round(ret5, 6), "return_10": round(ret10, 6), "acceleration": round(acceleration, 6)}
    return SetupResult(matched, "long", round(quality, 2), evidence, None if matched else "threshold_not_met", "Momentum acceleration with relative-volume confirmation")


def breakout_20(bars: list[Bar], t: dict[str, float]) -> SetupResult:
    _, highs, _, closes, volumes = _vectors(bars)
    if len(bars) < 22:
        return _insufficient("long", "20-bar breakout requires at least 22 complete bars")
    prior_high = max(highs[-21:-1])
    rvol = relative_volume(volumes, 20)
    breakout = closes[-1] / prior_high - 1.0 if prior_high else 0.0
    matched = closes[-1] >= prior_high * (1.0 + t["breakout_buffer"]) and (rvol or 0.0) >= t["relative_volume_min"]
    # A 3% clearance of the prior high counts as a full-strength breakout.
    breakout_ratio = 1.0 + max(0.0, breakout) / 0.015 if closes[-1] >= prior_high * (1.0 + t["breakout_buffer"]) else (closes[-1] / prior_high if prior_high else 0.0)
    quality = threshold_quality([(breakout_ratio, 0.55), ((rvol or 0.0) / t["relative_volume_min"], 0.45)])
    evidence = {**_common_evidence(bars), "prior_high_20": round(prior_high, 4), "breakout_pct": round(breakout, 6)}
    return SetupResult(matched, "long", round(quality, 2), evidence, None if matched else "breakout_not_confirmed", "Close above the prior 20-bar high with volume confirmation")


def near_52_week_high(bars: list[Bar], t: dict[str, float]) -> SetupResult:
    _, highs, lows, closes, volumes = _vectors(bars)
    if len(bars) < 200:
        return _insufficient("long", "Near 52-week high requires long daily history")
    lookback = min(252, len(bars))
    high52 = max(highs[-lookback:])
    low52 = min(lows[-lookback:])
    distance = 1.0 - closes[-1] / high52 if high52 else 1.0
    range_position = (closes[-1] - low52) / (high52 - low52) if high52 > low52 else 0.0
    rvol = relative_volume(volumes, 20) or 0.0
    matched = distance <= t["max_distance"] and range_position >= t["min_range_position"]
    quality = clamp(55 + (1 - distance / t["max_distance"]) * 30 + min(rvol, 2.0) * 7.5) if matched else clamp(range_position * 60)
    evidence = {**_common_evidence(bars), "high_52w": round(high52, 4), "low_52w": round(low52, 4), "distance_from_high": round(distance, 6), "range_position": round(range_position, 4)}
    return SetupResult(matched, "long", round(quality, 2), evidence, None if matched else "not_near_52_week_high", "Price is near its 52-week high and in the upper part of its annual range")


def minervini_trend_template(bars: list[Bar], t: dict[str, float]) -> SetupResult:
    _, highs, lows, closes, _ = _vectors(bars)
    if len(bars) < 210:
        return _insufficient("long", "Trend template requires at least 210 daily bars")
    s50, s150, s200 = sma(closes, 50), sma(closes, 150), sma(closes, 200)
    s200_20 = fmean(closes[-220:-20]) if len(closes) >= 220 else fmean(closes[-210:-10])
    high52, low52 = max(highs[-min(252, len(bars)):]), min(lows[-min(252, len(bars)):])
    price = closes[-1]
    rules = {
        "price_above_50": price > s50,
        "price_above_150_200": price > s150 and price > s200,
        "ma_order": s50 > s150 > s200,
        "ma200_rising": s200 > s200_20,
        "above_low": price >= low52 * (1 + t["min_above_low"]),
        "near_high": price >= high52 * (1 - t["max_below_high"]),
    }
    matched = all(rules.values())
    quality = clamp(sum(1 for value in rules.values() if value) / len(rules) * 82 + max(0.0, price / s50 - 1) * 100)
    evidence = {**_common_evidence(bars), "sma50": round(s50, 4), "sma150": round(s150, 4), "sma200": round(s200, 4), "high_52w": round(high52, 4), "low_52w": round(low52, 4), **rules}
    return SetupResult(matched, "long", round(quality, 2), evidence, None if matched else "trend_template_incomplete", "Minervini-style trend template without performance claims")


def pullback_ema20(bars: list[Bar], t: dict[str, float]) -> SetupResult:
    _, highs, lows, closes, volumes = _vectors(bars)
    ema20 = ema_series(closes, 20)
    ema50 = ema_series(closes, 50)
    atr = average_true_range(highs, lows, closes, 14)
    rvol = relative_volume(volumes, 20)
    if len(ema50) < 50 or atr is None or rvol is None:
        return _insufficient("long", "EMA pullback requires 50 complete bars")
    distance = abs(closes[-1] - ema20[-1]) / atr if atr > 0 else 999.0
    uptrend = closes[-1] > ema50[-1] and ema20[-1] > ema50[-1]
    constructive = closes[-1] >= bars[-1].open and close_location(bars[-1].open, bars[-1].high, bars[-1].low, bars[-1].close) >= 0.55
    matched = uptrend and distance <= t["max_distance_atr"] and constructive and rvol <= t["max_relative_volume"]
    quality = clamp(42 + 25 * (1 - min(distance / t["max_distance_atr"], 1)) + 18 * (1 - min(rvol / t["max_relative_volume"], 1)) + (15 if constructive else 0)) if uptrend else 0.0
    evidence = {**_common_evidence(bars), "ema20": round(ema20[-1], 4), "ema50": round(ema50[-1], 4), "distance_atr": round(distance, 4), "constructive_close": constructive}
    return SetupResult(matched, "long", round(quality, 2), evidence, None if matched else "pullback_conditions_not_met", "Uptrend pullback near EMA20 on controlled volume")


def nr4(bars: list[Bar], t: dict[str, float]) -> SetupResult:
    _, highs, lows, closes, volumes = _vectors(bars)
    ranges = [h - l for h, l in zip(highs, lows)]
    atr = average_true_range(highs, lows, closes, 14)
    rvol = relative_volume(volumes, 20)
    if len(ranges) < 4 or atr is None:
        return _insufficient("neutral", "NR4 requires four complete bars and ATR warm-up")
    is_nr4 = ranges[-1] <= min(ranges[-4:])
    contraction = 1.0 - ranges[-1] / atr if atr > 0 else 0.0
    matched = is_nr4 and contraction >= t["atr_contraction_min"]
    quality = clamp(55 + contraction * 45) if is_nr4 else clamp(contraction * 40)
    evidence = {**_common_evidence(bars), "range": round(ranges[-1], 6), "atr_contraction": round(contraction, 6), "is_nr4": is_nr4, "relative_volume": None if rvol is None else round(rvol, 4)}
    return SetupResult(matched, "neutral", round(quality, 2), evidence, None if matched else "not_nr4", "Narrowest range among the last four complete bars")


def nr7(bars: list[Bar], t: dict[str, float]) -> SetupResult:
    _, highs, lows, closes, _ = _vectors(bars)
    ranges = [h - l for h, l in zip(highs, lows)]
    atr = average_true_range(highs, lows, closes, 14)
    if len(ranges) < 7 or atr is None:
        return _insufficient("neutral", "NR7 requires seven complete bars and ATR warm-up")
    is_nr7 = ranges[-1] <= min(ranges[-7:])
    contraction = 1.0 - ranges[-1] / atr if atr > 0 else 0.0
    matched = is_nr7 and contraction >= t["atr_contraction_min"]
    quality = clamp(62 + contraction * 38) if is_nr7 else clamp(contraction * 35)
    evidence = {**_common_evidence(bars), "range": round(ranges[-1], 6), "atr_contraction": round(contraction, 6), "is_nr7": is_nr7}
    return SetupResult(matched, "neutral", round(quality, 2), evidence, None if matched else "not_nr7", "Narrowest range among the last seven complete bars")


def inside_bar(bars: list[Bar], t: dict[str, float]) -> SetupResult:
    if len(bars) < 2:
        return _insufficient("neutral", "Inside bar requires two complete bars")
    current, prior = bars[-1], bars[-2]
    inside = current.high <= prior.high and current.low >= prior.low
    prior_range = prior.high - prior.low
    ratio = (current.high - current.low) / prior_range if prior_range > 0 else 1.0
    matched = inside and ratio <= t["max_range_ratio"]
    quality = clamp(55 + (1 - ratio) * 45) if inside else 0.0
    evidence = {**_common_evidence(bars), "mother_high": round(prior.high, 4), "mother_low": round(prior.low, 4), "range_ratio": round(ratio, 4), "inside": inside}
    return SetupResult(matched, "neutral", round(quality, 2), evidence, None if matched else "not_inside_bar", "Completed inside bar with meaningful range contraction")


def volatility_squeeze(bars: list[Bar], t: dict[str, float]) -> SetupResult:
    _, highs, lows, closes, _ = _vectors(bars)
    if len(bars) < 60:
        return _insufficient("neutral", "Volatility squeeze requires 60 complete bars")
    widths = rolling_bollinger_width(closes[-(40 + 19):], 20)
    current = widths[-1]
    percentile = sum(value <= current for value in widths[-40:]) / min(40, len(widths))
    atr = average_true_range(highs, lows, closes, 14)
    atr_pct = atr / closes[-1] if atr and closes[-1] else None
    matched = percentile <= t["max_width_percentile"] and (atr_pct or 1.0) <= t["max_atr_pct"]
    quality = clamp(65 + (t["max_width_percentile"] - percentile) / t["max_width_percentile"] * 25 + max(0, t["max_atr_pct"] - (atr_pct or t["max_atr_pct"])) * 500)
    evidence = {**_common_evidence(bars), "bollinger_width": round(current, 6), "width_percentile": round(percentile, 4), "atr_pct": None if atr_pct is None else round(atr_pct, 6)}
    return SetupResult(matched, "neutral", round(quality, 2), evidence, None if matched else "volatility_not_compressed", "Low Bollinger width and ATR percentage on completed bars")


def volume_spike(bars: list[Bar], t: dict[str, float]) -> SetupResult:
    _, highs, lows, closes, volumes = _vectors(bars)
    rvol = relative_volume(volumes, 20)
    ret1 = percent_return(closes, 1)
    atr = average_true_range(highs, lows, closes, 14)
    if None in (rvol, ret1, atr):
        return _insufficient("neutral", "Volume spike requires 21 complete bars")
    matched = rvol >= t["relative_volume_min"]
    side = "long" if ret1 > 0 else "short" if ret1 < 0 else "neutral"
    quality = threshold_quality([(rvol / t["relative_volume_min"], 0.7), (abs(ret1) / 0.02, 0.3)])
    evidence = {**_common_evidence(bars), "return_1": round(ret1, 6)}
    return SetupResult(matched, side, round(quality, 2), evidence, None if matched else "relative_volume_below_threshold", "Abnormal completed-bar volume; side derives from observed bar return")


def gap_strength(bars: list[Bar], t: dict[str, float]) -> SetupResult:
    _, _, _, closes, volumes = _vectors(bars)
    if len(bars) < 22 or closes[-2] == 0:
        return _insufficient("neutral", "Gap scan requires prior close and volume history")
    gap = bars[-1].open / closes[-2] - 1.0
    rvol = relative_volume(volumes, 20) or 0.0
    close_loc = close_location(bars[-1].open, bars[-1].high, bars[-1].low, bars[-1].close)
    side = "long" if gap > 0 else "short"
    held = close_loc >= t["min_close_location"] if gap > 0 else close_loc <= 1 - t["min_close_location"]
    matched = abs(gap) >= t["min_gap"] and rvol >= t["relative_volume_min"] and held
    quality = threshold_quality([(abs(gap) / t["min_gap"], 0.45), (rvol / t["relative_volume_min"], 0.35), (1.0 + close_loc if held else 0.0, 0.2)])
    evidence = {**_common_evidence(bars), "gap_pct": round(gap, 6), "close_location": round(close_loc, 4), "gap_held": held}
    return SetupResult(matched, side, round(quality, 2), evidence, None if matched else "gap_not_confirmed", "Gap with relative-volume confirmation and close-location hold")


def trend_strength(bars: list[Bar], t: dict[str, float]) -> SetupResult:
    _, _, _, closes, volumes = _vectors(bars)
    if len(bars) < 60:
        return _insufficient("long", "Trend strength requires 60 complete bars")
    ema20, ema50 = ema_series(closes, 20)[-1], ema_series(closes, 50)[-1]
    slope20 = linear_slope(closes, 20)
    ret20 = percent_return(closes, 20)
    rvol = relative_volume(volumes, 20) or 0.0
    if slope20 is None or ret20 is None:
        return _insufficient("long", "Trend strength indicators unavailable")
    matched = closes[-1] > ema20 > ema50 and slope20 >= t["min_slope"] and ret20 >= t["min_return_20"]
    structure = 1.0 if closes[-1] > ema20 > ema50 else 0.0
    quality = threshold_quality([(structure, 0.2), (slope20 / t["min_slope"], 0.4), (ret20 / t["min_return_20"], 0.4)])
    evidence = {**_common_evidence(bars), "ema20": round(ema20, 4), "ema50": round(ema50, 4), "slope_20": round(slope20, 6), "return_20": round(ret20, 6)}
    return SetupResult(matched, "long", round(quality, 2), evidence, None if matched else "trend_strength_not_met", "Positive EMA structure, normalized slope and 20-bar return")


# --- Pattern and signal setups (since 2.2.0) --------------------------------
# Rules are reimplemented from public definitions (O'Neil, Minervini, Connors)
# and informed by the MIT/Apache-2.0 reference screeners; no code is copied.


_rules_quality = rules_quality
_rules_result = rules_result


def vcp(bars: list[Bar], t: dict[str, float]) -> SetupResult:
    _, highs, lows, closes, volumes = _vectors(bars)
    if len(bars) < 210:
        return _insufficient("long", "VCP requires at least 210 daily bars")
    lookback = int(t["lookback_bars"])
    window = int(t["pivot_window"])
    offset = len(bars) - lookback
    pivots = [offset + index for index in swing_high_indices(highs[offset:], window)]
    depths: list[float] = []
    for position, pivot in enumerate(pivots):
        stop = pivots[position + 1] if position + 1 < len(pivots) else len(bars)
        if stop - pivot < 2:
            continue
        depths.append((highs[pivot] - min(lows[pivot + 1:stop])) / highs[pivot])
    depths = [depth for depth in depths if depth >= t["min_depth"]][-4:]
    pivot_price = highs[pivots[-1]] if pivots else max(highs[-lookback:])
    s50, s200 = sma(closes, 50), sma(closes, 200)
    base_volume = fmean(volumes[-50:])
    volume_ratio = fmean(volumes[-10:]) / base_volume if base_volume > 0 else 9.0
    distance = pivot_price / closes[-1] - 1.0 if closes[-1] else 9.0
    rules = {
        "trend_ok": closes[-1] > s50 > s200,
        "contractions_ok": len(depths) >= int(t["min_contractions"]),
        "depths_shrinking": len(depths) >= 2 and all(later < earlier for earlier, later in zip(depths, depths[1:])),
        "first_depth_ok": bool(depths) and depths[0] <= t["max_first_depth"],
        "last_depth_tight": bool(depths) and depths[-1] <= t["max_last_depth"],
        "volume_dry_up": volume_ratio <= t["max_volume_ratio"],
        "near_pivot": -t["max_extension"] <= distance <= t["max_pivot_distance"],
    }
    tightness = 0.0 if not depths else max(0.0, 1.0 - depths[-1] / t["max_last_depth"]) * 20
    evidence = {**_common_evidence(bars), "contraction_depths": [round(d, 4) for d in depths], "pivot_price": round(pivot_price, 4), "pivot_distance": round(distance, 6), "volume_ratio_10_50": round(volume_ratio, 4), "sma50": round(s50, 4), "sma200": round(s200, 4)}
    return _rules_result("long", rules, _rules_quality(rules, tightness), evidence, "vcp_incomplete", "Successively shallower pullbacks in an uptrend with volume drying up near the pivot")


def _weekly_closes(bars: list[Bar]) -> list[float]:
    closes: list[float] = []
    last_week = None
    for bar in bars:
        week = parse_utc(bar.timestamp).isocalendar()[:2]
        if week != last_week:
            closes.append(bar.close)
            last_week = week
        else:
            closes[-1] = bar.close
    return closes


def three_weeks_tight(bars: list[Bar], t: dict[str, float]) -> SetupResult:
    _, _, _, closes, _ = _vectors(bars)
    if len(bars) < 120:
        return _insufficient("long", "Weeks-tight requires at least 120 daily bars")
    weekly = _weekly_closes(bars)
    tight = 1
    for index in range(len(weekly) - 1, 0, -1):
        if abs(weekly[index] / weekly[index - 1] - 1.0) > t["max_weekly_change"]:
            break
        tight += 1
    band = weekly[-tight:]
    band_pct = (max(band) - min(band)) / min(band)
    advance = percent_return(closes, int(t["advance_bars"]))
    s50 = sma(closes, 50)
    rules = {
        "weeks_tight_ok": tight >= int(t["min_weeks"]),
        "prior_advance_ok": advance is not None and advance >= t["min_prior_advance"],
        "above_sma50": closes[-1] > s50,
    }
    bonus = min(tight, 8) * 1.5 + max(0.0, 1.0 - band_pct / 0.03) * 8
    evidence = {**_common_evidence(bars), "weeks_tight": tight, "tight_band_pct": round(band_pct, 6), "prior_advance": None if advance is None else round(advance, 6), "sma50": round(s50, 4), "weekly_close_basis": "last completed daily close per ISO week"}
    return _rules_result("long", rules, _rules_quality(rules, bonus), evidence, "weeks_tight_not_met", "Consecutive weekly closes within a tight band after an advance")


def high_tight_flag(bars: list[Bar], t: dict[str, float]) -> SetupResult:
    _, highs, lows, closes, volumes = _vectors(bars)
    max_flag = int(t["max_flag_bars"])
    pole_bars = int(t["pole_bars"])
    if len(bars) < pole_bars + max_flag + 2:
        return _insufficient("long", "High tight flag requires pole and flag history")
    window = highs[-(max_flag + 1):]
    peak_offset = max(range(len(window)), key=lambda index: (window[index], index))
    peak = len(bars) - len(window) + peak_offset
    flag_bars = len(bars) - 1 - peak
    pole_low = min(lows[peak - pole_bars:peak])
    pole_return = highs[peak] / pole_low - 1.0 if pole_low > 0 else 0.0
    flag_low = min(lows[peak + 1:]) if flag_bars else highs[peak]
    flag_depth = 1.0 - flag_low / highs[peak]
    pole_volume = fmean(volumes[peak - pole_bars:peak + 1])
    flag_volume = fmean(volumes[peak + 1:]) if flag_bars else pole_volume
    rules = {
        "pole_ok": pole_return >= t["min_pole_return"],
        "flag_length_ok": int(t["min_flag_bars"]) <= flag_bars <= max_flag,
        "flag_depth_ok": flag_depth <= t["max_flag_depth"],
        "flag_volume_quiet": flag_volume <= pole_volume * t["max_flag_volume_ratio"],
    }
    bonus = min(pole_return, 2.0) * 5 + max(0.0, 1 - flag_depth / t["max_flag_depth"]) * 10
    evidence = {**_common_evidence(bars), "pole_return": round(pole_return, 6), "flag_bars": flag_bars, "flag_depth": round(flag_depth, 6), "flag_high": round(highs[peak], 4), "flag_volume_ratio": round(flag_volume / pole_volume, 4) if pole_volume else None}
    return _rules_result("long", rules, _rules_quality(rules, bonus), evidence, "high_tight_flag_not_met", "Sharp advance followed by a shallow, quiet flag")


def pocket_pivot(bars: list[Bar], t: dict[str, float]) -> SetupResult:
    _, _, _, closes, volumes = _vectors(bars)
    lookback = int(t["down_volume_bars"])
    if len(bars) < 60:
        return _insufficient("long", "Pocket pivot requires at least 60 bars")
    down_volumes = [volumes[i] for i in range(len(bars) - 1 - lookback, len(bars) - 1) if closes[i] < closes[i - 1]]
    max_down = max(down_volumes) if down_volumes else None
    s50 = sma(closes, 50)
    ema10 = ema_series(closes, 10)[-1]
    location = close_location(bars[-1].open, bars[-1].high, bars[-1].low, bars[-1].close)
    rules = {
        "up_bar": closes[-1] > closes[-2],
        "volume_exceeds_down_bars": max_down is not None and volumes[-1] > max_down,
        "above_sma50": closes[-1] > s50,
        "near_ema10": abs(closes[-1] / ema10 - 1.0) <= t["max_ema10_distance"],
        "strong_close": location >= t["min_close_location"],
    }
    ratio = volumes[-1] / max_down if max_down else 0.0
    evidence = {**_common_evidence(bars), "max_down_volume": None if max_down is None else round(max_down, 2), "volume_vs_down_max": round(ratio, 4), "ema10": round(ema10, 4), "sma50": round(s50, 4), "close_location": round(location, 4)}
    return _rules_result("long", rules, _rules_quality(rules, min(ratio, 3.0) * 6), evidence, "pocket_pivot_not_met", "Up bar whose volume exceeds every down-bar volume of the prior window")


def rsi2_pullback(bars: list[Bar], t: dict[str, float]) -> SetupResult:
    _, _, _, closes, _ = _vectors(bars)
    if len(bars) < 210:
        return _insufficient("long", "RSI(2) pullback requires 210 bars for the SMA200 filter")
    rsi2 = rsi_series(closes, 2)[-1]
    s200 = sma(closes, 200)
    rules = {"above_sma200": closes[-1] > s200, "rsi2_oversold": rsi2 is not None and rsi2 <= t["max_rsi2"]}
    bonus = 0.0 if rsi2 is None else max(0.0, t["max_rsi2"] - rsi2) * 2
    evidence = {**_common_evidence(bars), "rsi_2": None if rsi2 is None else round(rsi2, 4), "sma200": round(s200, 4)}
    return _rules_result("long", rules, _rules_quality(rules, bonus), evidence, "rsi2_pullback_not_met", "Short-term oversold RSI(2) inside a long-term uptrend")


def macd_bull_cross(bars: list[Bar], t: dict[str, float]) -> SetupResult:
    _, _, _, closes, _ = _vectors(bars)
    if len(bars) < 80:
        return _insufficient("long", "MACD cross requires 80 bars")
    hist = macd_histogram(closes)
    ema50 = ema_series(closes, 50)[-1]
    lookback = int(t["max_bars_since_cross"])
    cross_age = next((age for age in range(lookback) if hist[-2 - age] <= 0 < hist[-1 - age]), None)
    rules = {"histogram_turned_positive": cross_age is not None and hist[-1] > 0, "above_ema50": closes[-1] > ema50}
    bonus = 0.0 if cross_age is None else (lookback - cross_age) / lookback * 15
    evidence = {**_common_evidence(bars), "macd_hist": round(hist[-1], 6), "bars_since_cross": cross_age, "ema50": round(ema50, 4)}
    return _rules_result("long", rules, _rules_quality(rules, bonus), evidence, "macd_cross_not_met", "MACD histogram crossed above zero while price holds above EMA50")


def ema_cross_20_50(bars: list[Bar], t: dict[str, float]) -> SetupResult:
    _, _, _, closes, _ = _vectors(bars)
    if len(bars) < 80:
        return _insufficient("long", "EMA 20/50 cross requires 80 bars")
    ema20, ema50 = ema_series(closes, 20), ema_series(closes, 50)
    lookback = int(t["max_bars_since_cross"])
    cross_age = next((age for age in range(lookback) if ema20[-2 - age] <= ema50[-2 - age] and ema20[-1 - age] > ema50[-1 - age]), None)
    rules = {"recent_cross": cross_age is not None, "still_above": ema20[-1] > ema50[-1], "price_above_ema20": closes[-1] > ema20[-1]}
    bonus = 0.0 if cross_age is None else (lookback - cross_age) / lookback * 15
    evidence = {**_common_evidence(bars), "ema20": round(ema20[-1], 4), "ema50": round(ema50[-1], 4), "bars_since_cross": cross_age}
    return _rules_result("long", rules, _rules_quality(rules, bonus), evidence, "ema_cross_not_met", "EMA20 crossed above EMA50 recently with price above EMA20")


def _technical_components(bars: list[Bar]) -> dict[str, float]:
    _, highs, lows, closes, volumes = _vectors(bars)
    components: dict[str, float] = {}
    rsi14 = rsi_series(closes, 14)[-1]
    components["rsi"] = 0.8 if rsi14 < 30 else 0.65 if rsi14 < 40 else 0.5 if rsi14 <= 60 else 0.3 if rsi14 <= 70 else 0.1
    hist = macd_histogram(closes)
    if hist[-2] <= 0 < hist[-1]:
        components["macd"] = 0.85
    elif hist[-2] >= 0 > hist[-1]:
        components["macd"] = 0.15
    else:
        components["macd"] = 0.7 if hist[-1] > hist[-2] else 0.2
    atr = average_true_range(highs, lows, closes, 14)
    stop = closes[-2] - 2 * atr
    components["atr_trail"] = 0.75 if closes[-1] > stop * 1.02 else 0.25 if closes[-1] < stop * 0.98 else 0.5
    rvol = relative_volume(volumes, 20) or 0.0
    # A zero prior close is schema-legal (Bar.validate accepts it) and crashed the whole
    # rating with ZeroDivisionError. The change is then unknown, so this component stays
    # neutral instead of taking a direction it cannot measure.
    change = closes[-1] / closes[-2] - 1.0 if closes[-2] else None
    if change is None:
        components["volume"] = 0.5
    elif rvol >= 2 and change > 0.01:
        components["volume"] = 0.85
    elif rvol >= 2 and change < -0.02:
        components["volume"] = 0.1
    elif rvol >= 1.5:
        components["volume"] = 0.7 if change > 0 else 0.3
    else:
        components["volume"] = 0.5
    ema20, ema50 = ema_series(closes, 20), ema_series(closes, 50)
    s200 = sma(closes, 200)
    if ema20[-2] <= ema50[-2] and ema20[-1] > ema50[-1]:
        components["ma"] = 0.9
    elif ema20[-2] >= ema50[-2] and ema20[-1] < ema50[-1]:
        components["ma"] = 0.1
    elif closes[-1] > ema20[-1] > ema50[-1] > s200:
        components["ma"] = 0.75
    elif closes[-1] < ema20[-1] < ema50[-1] < s200:
        components["ma"] = 0.25
    else:
        components["ma"] = 0.5
    higher_highs = highs[-1] > max(highs[-6:-1])
    higher_lows = min(lows[-3:]) > min(lows[-6:-3])
    lower_highs = max(highs[-3:]) < max(highs[-6:-3])
    lower_lows = lows[-1] < min(lows[-6:-1])
    components["price_action"] = 0.8 if higher_highs and higher_lows else 0.2 if lower_highs and lower_lows else 0.65 if higher_lows else 0.35 if lower_highs else 0.5
    cci = commodity_channel_index(highs, lows, closes, 20)
    components["cci"] = 0.75 if cci < -100 else 0.25 if cci > 100 else 0.5
    return components


TECHNICAL_WEIGHTS = {"rsi": 0.15, "macd": 0.15, "atr_trail": 0.20, "volume": 0.15, "ma": 0.15, "price_action": 0.10, "cci": 0.10}


def technical_rating(bars: list[Bar], t: dict[str, float]) -> SetupResult:
    if len(bars) < 210:
        return _insufficient("neutral", "Technical rating requires 210 bars")
    components = _technical_components(bars)
    score = sum(components[key] * weight for key, weight in TECHNICAL_WEIGHTS.items()) / sum(TECHNICAL_WEIGHTS.values()) * 100
    if score >= t["min_long_score"]:
        side, matched = "long", True
    elif score <= t["max_short_score"]:
        side, matched = "short", True
    else:
        side, matched = "neutral", False
    label = "strong_bullish" if score >= 80 else "bullish" if score >= 65 else "mild_bullish" if score >= 55 else "neutral" if score > 45 else "mild_bearish" if score > 35 else "bearish" if score > 20 else "strong_bearish"
    quality = clamp(abs(score - 50) * 2)
    evidence = {**_common_evidence(bars), "technical_score": round(score, 2), "technical_label": label, "components": {key: round(value, 3) for key, value in components.items()}, "weights": TECHNICAL_WEIGHTS}
    return SetupResult(matched, side, round(quality, 2), evidence, None if matched else "technical_score_neutral", "Weighted technical composite (RSI, MACD, ATR trail, volume, MA structure, price action, CCI); quality is distance from neutral, not confidence")


_BASE: dict[str, SetupDefinition] = {}


def opportunity_radar(bars: list[Bar], _: dict[str, float]) -> SetupResult:
    matches: list[tuple[SetupDefinition, SetupResult]] = []
    for setup in _BASE.values():
        if setup.setup_id == "opportunity_radar" or len(bars) < setup.required_history_bars:
            continue
        result = setup.evaluator(bars, setup.thresholds)
        if result.matched:
            matches.append((setup, result))
    if not matches:
        return SetupResult(False, "neutral", 0.0, {}, "no_pack_member_matched", "No setup in the opportunity pack matched")
    matches.sort(key=lambda item: (-item[1].quality, item[0].setup_id))
    setup, result = matches[0]
    secondary = [item[0].setup_id for item in matches[1:4]]
    evidence = {**result.evidence, "matched_setup_id": setup.setup_id, "matched_setup_version": setup.setup_version, "matched_setup_category": setup.category, "secondary_matches": secondary}
    return SetupResult(True, result.side, result.quality, evidence, None, result.explanation, setup.setup_id, setup.setup_version, setup.display_name, setup.category)


COMMON_EXCLUSIONS = ("partial_bar", "stale_data", "low_liquidity", "insufficient_history")
ALL_TF = ("5m", "15m", "1h", "1d")


def _definition(*args, **kwargs) -> SetupDefinition:
    return SetupDefinition(*args, **kwargs)


_BASE.update({
    "momentum_acceleration": _definition("momentum_acceleration", "1.2.0", "Momentum Acceleration", "Momentum", "Five-bar momentum acceleration confirmed by relative volume.", ALL_TF, 120, 10, "directional", ("return_5", "return_10", "relative_volume", "acceleration", "atr_14"), {"return_5_min": 0.01, "relative_volume_min": 1.5, "acceleration_min": 0.003}, COMMON_EXCLUSIONS, "50 = every threshold just met, 100 = each component at 3x its threshold. Heuristic, not a probability.", momentum_acceleration, ("momentum", "rvol", "intraday"), "momentum"),
    "breakout_20": _definition("breakout_20", "1.1.0", "20-Bar Breakout", "Breakout", "Close above the prior 20-bar high with volume confirmation.", ALL_TF, 80, 21, "directional", ("prior_high_20", "breakout_pct", "relative_volume"), {"breakout_buffer": 0.0, "relative_volume_min": 1.2}, COMMON_EXCLUSIONS, "0-100 heuristic breakout distance and volume score.", breakout_20, ("breakout", "high", "volume"), "momentum"),
    "near_52_week_high": _definition("near_52_week_high", "1.0.0", "Near 52-Week High", "Leadership", "Price near its 52-week high and in the upper annual range.", ("1d",), 252, 20, "directional", ("high_52w", "low_52w", "distance_from_high", "range_position"), {"max_distance": 0.08, "min_range_position": 0.75}, COMMON_EXCLUSIONS, "0-100 heuristic annual-range leadership score.", near_52_week_high, ("leadership", "52-week", "daily"), "leadership"),
    "minervini_trend_template": _definition("minervini_trend_template", "1.0.0", "Trend Template", "Leadership", "Minervini-style moving-average and 52-week range template.", ("1d",), 252, 20, "directional", ("sma50", "sma150", "sma200", "high_52w", "low_52w"), {"min_above_low": 0.30, "max_below_high": 0.25}, COMMON_EXCLUSIONS, "0-100 heuristic rule-completion score. No performance claim.", minervini_trend_template, ("minervini", "trend", "daily"), "leadership"),
    "pullback_ema20": _definition("pullback_ema20", "1.1.0", "EMA20 Pullback", "Pullback", "Trend pullback near EMA20 with controlled volume and constructive close.", ALL_TF, 80, 2, "directional", ("ema20", "ema50", "distance_atr", "relative_volume", "constructive_close"), {"max_distance_atr": 0.7, "max_relative_volume": 1.5}, COMMON_EXCLUSIONS, "0-100 heuristic trend, proximity, volume and close-quality score.", pullback_ema20, ("pullback", "ema", "trend"), "trend"),
    "nr4": _definition("nr4", "1.1.0", "NR4 Contraction", "Contraction", "Narrowest completed-bar range in four bars with ATR contraction.", ALL_TF, 30, 4, "neutral", ("range", "atr_14", "atr_contraction", "relative_volume"), {"atr_contraction_min": 0.15}, COMMON_EXCLUSIONS, "0-100 heuristic contraction score. Not a breakout forecast.", nr4, ("nr4", "contraction", "volatility"), "contraction"),
    "nr7": _definition("nr7", "1.0.0", "NR7 Contraction", "Contraction", "Narrowest completed-bar range in seven bars with ATR contraction.", ALL_TF, 35, 7, "neutral", ("range", "atr_14", "atr_contraction"), {"atr_contraction_min": 0.18}, COMMON_EXCLUSIONS, "0-100 heuristic contraction score. Not a breakout forecast.", nr7, ("nr7", "contraction", "volatility"), "contraction"),
    "inside_bar": _definition("inside_bar", "1.0.0", "Inside Bar", "Contraction", "Completed inside bar with meaningful range contraction.", ALL_TF, 30, 2, "neutral", ("mother_high", "mother_low", "range_ratio"), {"max_range_ratio": 0.75}, COMMON_EXCLUSIONS, "0-100 heuristic inside-range contraction score.", inside_bar, ("inside-bar", "contraction"), "contraction"),
    "volatility_squeeze": _definition("volatility_squeeze", "1.0.0", "Volatility Squeeze", "Contraction", "Low Bollinger width and ATR percentage on completed bars.", ALL_TF, 80, 20, "neutral", ("bollinger_width", "width_percentile", "atr_pct"), {"max_width_percentile": 0.20, "max_atr_pct": 0.035}, COMMON_EXCLUSIONS, "0-100 heuristic volatility compression score.", volatility_squeeze, ("squeeze", "bollinger", "atr"), "contraction"),
    "volume_spike": _definition("volume_spike", "1.2.0", "Relative Volume Spike", "Volume", "Completed-bar volume anomaly relative to the prior 20 bars.", ALL_TF, 30, 21, "directional", ("relative_volume", "return_1", "atr_14"), {"relative_volume_min": 2.0}, COMMON_EXCLUSIONS, "0-100 heuristic volume anomaly and absolute return score.", volume_spike, ("volume", "rvol", "activity"), "activity"),
    "gap_strength": _definition("gap_strength", "1.1.0", "Gap Strength", "Momentum", "Gap with relative-volume confirmation and close-location hold.", ALL_TF, 35, 2, "directional", ("gap_pct", "relative_volume", "close_location", "gap_held"), {"min_gap": 0.02, "relative_volume_min": 1.4, "min_close_location": 0.60}, COMMON_EXCLUSIONS, "0-100 heuristic gap, volume and close-location score.", gap_strength, ("gap", "momentum", "volume"), "activity"),
    "trend_strength": _definition("trend_strength", "1.1.0", "Trend Strength", "Leadership", "Positive EMA structure, normalized slope and 20-bar return.", ALL_TF, 80, 20, "directional", ("ema20", "ema50", "slope_20", "return_20"), {"min_slope": 0.001, "min_return_20": 0.06}, COMMON_EXCLUSIONS, "0-100 heuristic trend structure, slope and return score.", trend_strength, ("trend", "slope", "momentum"), "leadership"),
    "vcp": _definition("vcp", "1.0.0", "Volatility Contraction (VCP)", "Base Patterns", "Successively shallower pullbacks in an uptrend, volume drying up, price near the pivot.", ("1d",), 252, 120, "directional", ("contraction_depths", "pivot_price", "pivot_distance", "volume_ratio_10_50"), {"lookback_bars": 120, "pivot_window": 5, "min_depth": 0.02, "min_contractions": 2, "max_first_depth": 0.35, "max_last_depth": 0.10, "max_volume_ratio": 0.90, "max_pivot_distance": 0.06, "max_extension": 0.03}, COMMON_EXCLUSIONS, "0-100 heuristic rule-completion plus last-contraction tightness. Not a breakout forecast.", vcp, ("vcp", "minervini", "base", "daily"), "leadership"),
    "three_weeks_tight": _definition("three_weeks_tight", "1.0.0", "Weeks Tight", "Base Patterns", "Three or more weekly closes within a tight band after an advance.", ("1d",), 120, 60, "directional", ("weeks_tight", "tight_band_pct", "prior_advance"), {"max_weekly_change": 0.015, "min_weeks": 3, "advance_bars": 60, "min_prior_advance": 0.10}, COMMON_EXCLUSIONS, "0-100 heuristic rule-completion, weeks count and band tightness score.", three_weeks_tight, ("3wt", "oneil", "base", "daily"), "leadership"),
    "high_tight_flag": _definition("high_tight_flag", "1.0.0", "High Tight Flag", "Base Patterns", "Sharp advance over the pole window followed by a shallow, quiet flag.", ("1d",), 80, 65, "directional", ("pole_return", "flag_bars", "flag_depth", "flag_volume_ratio"), {"pole_bars": 40, "min_pole_return": 0.90, "min_flag_bars": 3, "max_flag_bars": 25, "max_flag_depth": 0.25, "max_flag_volume_ratio": 1.0}, COMMON_EXCLUSIONS, "0-100 heuristic rule-completion, pole strength and flag depth score.", high_tight_flag, ("htf", "oneil", "flag", "daily"), "momentum"),
    "pocket_pivot": _definition("pocket_pivot", "1.0.0", "Pocket Pivot", "Volume", "Up bar with volume above every down-bar volume of the prior ten bars, above SMA50 and near EMA10.", ALL_TF, 60, 11, "directional", ("max_down_volume", "volume_vs_down_max", "ema10", "close_location"), {"down_volume_bars": 10, "max_ema10_distance": 0.03, "min_close_location": 0.5}, COMMON_EXCLUSIONS, "0-100 heuristic rule-completion and volume-dominance score.", pocket_pivot, ("pocket-pivot", "volume", "accumulation"), "momentum"),
    "rsi2_pullback": _definition("rsi2_pullback", "1.0.0", "RSI(2) Pullback", "Pullback", "RSI(2) oversold while price is above SMA200.", ("1d",), 210, 3, "directional", ("rsi_2", "sma200"), {"max_rsi2": 10.0}, COMMON_EXCLUSIONS, "0-100 heuristic rule-completion and oversold-depth score.", rsi2_pullback, ("rsi", "connors", "mean-reversion", "daily"), "trend"),
    "macd_bull_cross": _definition("macd_bull_cross", "1.0.0", "MACD Bull Cross", "Momentum", "MACD(12,26,9) histogram turned positive within three bars, price above EMA50.", ALL_TF, 80, 4, "directional", ("macd_hist", "bars_since_cross", "ema50"), {"max_bars_since_cross": 3}, COMMON_EXCLUSIONS, "0-100 heuristic rule-completion and cross-recency score.", macd_bull_cross, ("macd", "momentum", "cross"), "momentum"),
    "ema_cross_20_50": _definition("ema_cross_20_50", "1.0.0", "EMA 20/50 Cross", "Trend", "EMA20 crossed above EMA50 within five bars with price above EMA20.", ALL_TF, 80, 6, "directional", ("ema20", "ema50", "bars_since_cross"), {"max_bars_since_cross": 5}, COMMON_EXCLUSIONS, "0-100 heuristic rule-completion and cross-recency score.", ema_cross_20_50, ("ema", "cross", "trend"), "trend"),
    "technical_rating": _definition("technical_rating", "1.0.0", "Technical Rating", "Composite", "Weighted technical composite; matches strongly bullish or bearish readings.", ALL_TF, 210, 20, "mixed", ("technical_score", "technical_label", "components"), {"min_long_score": 65.0, "max_short_score": 35.0}, COMMON_EXCLUSIONS, "Quality is distance of the composite from neutral (|score-50|*2). Not confidence or probability.", technical_rating, ("composite", "rsi", "macd", "cci"), "activity"),
})

for _setup_id, (_version, _name, _description, _history, _window, _direction, _features, _thresholds, _quality, _fn, _tags, _hint) in VSA_DEFINITIONS.items():
    _BASE[_setup_id] = _definition(_setup_id, _version, _name, "VSA / Wyckoff", _description, ALL_TF, _history, _window, _direction, _features, _thresholds, COMMON_EXCLUSIONS, _quality, _fn, _tags, _hint)

for _setup_id, (_version, _name, _description, _history, _window, _direction, _features, _thresholds, _quality, _fn, _tags, _hint) in INTRADAY_DEFINITIONS.items():
    _BASE[_setup_id] = _definition(_setup_id, _version, _name, "Intraday", _description, ("5m", "15m"), _history, _window, _direction, _features, _thresholds, COMMON_EXCLUSIONS, _quality, _fn, _tags, _hint)

for _setup_id, (_version, _name, _category, _description, _timeframes, _history, _window, _direction, _features, _thresholds, _fn, _tags, _hint) in PATTERN_DEFINITIONS.items():
    _BASE[_setup_id] = _definition(_setup_id, _version, _name, _category, _description, _timeframes, _history, _window, _direction, _features, _thresholds, COMMON_EXCLUSIONS, "0-100 heuristic rule completion. Not a probability.", _fn, _tags, _hint)

# The composite rating matches too broadly to compete inside the pack.
PACK_MEMBERS = tuple(setup_id for setup_id in _BASE if setup_id != "technical_rating")
SETUPS: dict[str, SetupDefinition] = {
    "opportunity_radar": _definition("opportunity_radar", "2.1.0", "Opportunity Radar", "Setup Packs", "Runs the professional setup catalog and returns the strongest matching setup per symbol.", ALL_TF, 252, 21, "mixed", ("matched_setup_id", "matched_setup_version", "secondary_matches"), {}, COMMON_EXCLUSIONS, "Quality is inherited from the strongest matching heuristic setup. Not a probability.", opportunity_radar, ("pack", "all-setups", "professional"), "activity", PACK_MEMBERS),
    **_BASE,
}


def get_setup(setup_id: str) -> SetupDefinition:
    try:
        return SETUPS[setup_id]
    except KeyError as exc:
        raise ValueError(f"unknown setup_id: {setup_id}") from exc


CUSTOM_PACK_ID = "custom_pack"
MAX_CUSTOM_PACK_MEMBERS = len(PACK_MEMBERS)


def build_custom_pack(setup_ids: Sequence[str]) -> SetupDefinition:
    """An ad-hoc pack over any subset of the catalog, so a scan is not limited to one
    setup or to the single fixed `opportunity_radar` list.

    This deliberately produces a normal pack `SetupDefinition` rather than a second
    evaluation mechanism: `ScanEngine._eligible_pack_members` and `_evaluate_setup`
    already select the members a timeframe supports and return the strongest match per
    symbol, and those paths are covered by the existing pack tests.

    `supported_timeframes` is the UNION of the members' timeframes -- the pack supports a
    timeframe when at least one member does, and per-timeframe member selection happens
    later. Warm-up and decision window take the maximum, so a member never evaluates on
    less history than it declares it needs.
    """
    if not isinstance(setup_ids, Sequence) or isinstance(setup_ids, (str, bytes)):
        raise ValueError("setup_ids must be a list of setup ids")
    ordered: list[str] = []
    for setup_id in setup_ids:
        if not isinstance(setup_id, str) or not setup_id.strip():
            raise ValueError("every setup id must be a non-empty string")
        setup_id = setup_id.strip()
        if setup_id not in SETUPS:
            raise ValueError(f"unknown setup_id: {setup_id}")
        if SETUPS[setup_id].pack_members:
            raise ValueError(f"{setup_id!r} is itself a pack; list its members instead of nesting packs")
        if setup_id not in ordered:
            ordered.append(setup_id)
    if not ordered:
        raise ValueError("setup_ids must name at least one setup")
    if len(ordered) > MAX_CUSTOM_PACK_MEMBERS:
        raise ValueError(f"a custom pack may hold at most {MAX_CUSTOM_PACK_MEMBERS} setups")

    members = [SETUPS[setup_id] for setup_id in ordered]
    timeframes = tuple(tf for tf in ALL_TF if any(tf in member.supported_timeframes for member in members))
    hints = {member.prefilter_hint for member in members}
    # A mixed pack cannot honour one member's prefilter preference over another's;
    # "activity" is what the catalog-wide pack uses for the same reason.
    prefilter_hint = hints.pop() if len(hints) == 1 else "activity"
    # Version encodes the exact membership, so two results from differently-composed
    # custom packs are never mistaken for each other in provenance.
    fingerprint = sha256("|".join(sorted(ordered)).encode("utf-8")).hexdigest()[:12]
    return _definition(
        CUSTOM_PACK_ID, f"1.0.0+{fingerprint}", f"Custom Pack ({len(ordered)} setups)", "Setup Packs",
        "Ad-hoc pack over the setups selected for this scan; returns the strongest matching setup per symbol.",
        timeframes,
        max(member.required_history_bars for member in members),
        max(member.decision_window_bars for member in members),
        "mixed", ("matched_setup_id", "matched_setup_version", "secondary_matches"), {}, COMMON_EXCLUSIONS,
        "Quality is inherited from the strongest matching heuristic setup. Not a probability.",
        opportunity_radar, ("pack", "custom"), prefilter_hint, tuple(ordered),
    )
