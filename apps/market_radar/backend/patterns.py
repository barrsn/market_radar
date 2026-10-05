"""Additional structure and trend setups (2.6).

Rules are independent implementations of public definitions (Weinstein stage
analysis, O'Neil cup with handle, Hosoda Ichimoku, Chande Aroon, Wilder
parabolic SAR) informed by the PKScreener (MIT) and stock-screener (Apache-2.0)
menus. Every evaluator reads completed bars only and publishes its rules.
"""
from __future__ import annotations

from statistics import fmean

from .indicators import average_true_range, percent_return, sma, sma_series
from .schemas import Bar, SetupResult
from .setup_common import common_evidence, insufficient, rules_quality, rules_result, vectors


def weinstein_stage(closes: list[float], slope_weeks: int = 5) -> tuple[int, dict]:
    """Stage 1-4 from the 30-week (150-day) moving average and its slope."""
    ma = sma_series(closes, 150)
    now, past = ma[-1], ma[-1 - slope_weeks * 5]
    if now is None or past is None:
        return 0, {}
    slope = now / past - 1.0
    price = closes[-1]
    rising, falling = slope > 0.005, slope < -0.005
    if price > now and rising:
        stage = 2
    elif price < now and falling:
        stage = 4
    elif rising or (price > now and not falling):
        stage = 3 if max(closes[-60:]) > price * 1.08 else 1
    else:
        stage = 1 if min(closes[-60:]) < price * 0.92 else 3
    return stage, {"ma150": round(now, 4), "ma150_slope_25d": round(slope, 6)}


def stage_two_breakout(bars: list[Bar], t: dict) -> SetupResult:
    _, highs, _, closes, volumes = vectors(bars)
    if len(bars) < 200:
        return insufficient("long", "Stage analysis needs 200 daily bars")
    stage, info = weinstein_stage(closes)
    prior_stage, _ = weinstein_stage(closes[:-int(t["lookback_bars"])])
    base_high = max(highs[-int(t["base_bars"]) - 1:-1])
    rvol = volumes[-1] / fmean(volumes[-51:-1]) if fmean(volumes[-51:-1]) else 0.0
    rules = {
        # At the breakout the 30-week average has usually only stopped falling.
        "above_non_falling_ma150": closes[-1] > info.get("ma150", float("inf")) and info.get("ma150_slope_25d", -1) > -0.005,
        "came_from_base": prior_stage in (0, 1, 3),
        "above_base_high": closes[-1] > base_high,
        "volume_expansion": rvol >= t["min_relative_volume"],
    }
    evidence = {**common_evidence(bars), "stage": stage, "prior_stage": prior_stage, "base_high": round(base_high, 4), "breakout_rvol": round(rvol, 3), **info, "levels": {"base high": round(base_high, 4)}}
    return rules_result("long", rules, rules_quality(rules, min(rvol, 3.0) * 5), evidence, "stage_two_breakout_not_met", "Weinstein stage 1->2 transition: price clears its base above a 30-week average that has stopped falling, on volume")


def cup_with_handle(bars: list[Bar], t: dict) -> SetupResult:
    _, highs, lows, closes, volumes = vectors(bars)
    if len(bars) < 200:
        return insufficient("long", "Cup with handle needs 200 daily bars")
    span = int(t["max_cup_bars"])
    window = highs[-span:]
    left_idx = max(range(len(window) - int(t["min_cup_bars"])), key=lambda i: (window[i], -i))
    # The window is shorter than `span` whenever history is (200-249 bars is accepted
    # above), so offset by its real length: `len(bars) - span` went negative and turned
    # every later range() into a scrambled walk over the wrong bars.
    left = len(bars) - len(window) + left_idx
    left_high = highs[left]
    after = range(left + 1, len(bars))
    bottom = min(after, key=lambda i: lows[i])
    depth = 1.0 - lows[bottom] / left_high
    right_candidates = [i for i in range(bottom + 1, len(bars)) if highs[i] >= left_high * (1 - t["max_rim_gap"])]
    right = right_candidates[0] if right_candidates else None
    handle_low = min(lows[right + 1:]) if right is not None and right + 1 < len(bars) else None
    handle_bars = len(bars) - 1 - right if right is not None else 0
    handle_depth = 1.0 - handle_low / highs[right] if handle_low else 0.0
    # `right` is an index and can legitimately be 0; test it against None, not truthiness.
    cup_volume = fmean(volumes[left:right + 1]) if right is not None else None
    handle_volume = fmean(volumes[right + 1:]) if handle_bars else cup_volume
    s50 = sma(closes, 50)
    rules = {
        "prior_uptrend": (percent_return(closes[:left + 1], 60) or 0) >= t["min_prior_advance"],
        "cup_depth_ok": t["min_depth"] <= depth <= t["max_depth"],
        "cup_length_ok": right is not None and right - left >= t["min_cup_bars"],
        "rounded_bottom": right is not None and (bottom - left) >= 0.25 * (right - left) and (right - bottom) >= 0.25 * (right - left),
        "handle_forming": int(t["min_handle_bars"]) <= handle_bars <= int(t["max_handle_bars"]),
        "handle_shallow": handle_low is not None and handle_depth <= t["max_handle_depth"] and handle_low > lows[bottom] + (left_high - lows[bottom]) / 2,
        "handle_volume_dry": cup_volume is not None and handle_volume is not None and handle_volume <= cup_volume,
        "above_sma50": closes[-1] > s50,
    }
    pivot = highs[right] if right is not None else left_high
    evidence = {**common_evidence(bars), "cup_depth": round(depth, 4), "cup_bars": (right - left) if right is not None else None, "handle_bars": handle_bars,
                "handle_depth": round(handle_depth, 4), "pivot_price": round(pivot, 4), "pivot_distance": round(pivot / closes[-1] - 1.0, 6),
                "levels": {"pivot": round(pivot, 4), "cup low": round(lows[bottom], 4)}}
    return rules_result("long", rules, rules_quality(rules), evidence, "cup_with_handle_not_met", "Cup with handle: rounded 12-65% base, rim near the prior high, a shallow quiet handle in the upper half")


def double_bottom(bars: list[Bar], t: dict) -> SetupResult:
    _, highs, lows, closes, _ = vectors(bars)
    span = int(t["lookback_bars"])
    if len(bars) < span + 10:
        return insufficient("long", "Double bottom needs its lookback window")
    window = lows[-span:]
    first = min(range(len(window) // 2), key=lambda i: window[i])
    gap = int(t["min_separation"])
    second_range = range(first + gap, len(window) - 1)
    second = min(second_range, key=lambda i: window[i]) if second_range else None
    offset = len(bars) - span
    middle_high = max(highs[offset + first:offset + second]) if second is not None else 0.0
    low1 = window[first]
    low2 = window[second] if second is not None else 0.0
    rules = {
        "two_distinct_lows": second is not None,
        "lows_similar": second is not None and abs(low2 / low1 - 1.0) <= t["max_low_difference"],
        "meaningful_rally": second is not None and middle_high / low1 - 1.0 >= t["min_middle_rally"],
        "second_low_held": second is not None and low2 >= low1 * (1 - t["max_undercut"]),
        "breaks_middle_high": closes[-1] > middle_high > 0,
    }
    evidence = {**common_evidence(bars), "first_low": round(low1, 4), "second_low": round(low2, 4), "middle_high": round(middle_high, 4),
                "levels": {"neckline": round(middle_high, 4), "double bottom": round(min(low1, low2 or low1), 4)}}
    return rules_result("long", rules, rules_quality(rules), evidence, "double_bottom_not_met", "Double bottom: two similar lows separated by a rally, confirmed by a close above the middle high")


def ichimoku_bull(bars: list[Bar], t: dict) -> SetupResult:
    _, highs, lows, closes, _ = vectors(bars)
    if len(bars) < 80:
        return insufficient("long", "Ichimoku needs 80 bars")

    def mid(period: int, end: int) -> float:
        return (max(highs[end - period:end]) + min(lows[end - period:end])) / 2

    n = len(bars)
    tenkan, kijun = mid(9, n), mid(26, n)
    # The cloud drawn at today was computed 26 bars ago.
    span_a = (mid(9, n - 26) + mid(26, n - 26)) / 2
    span_b = mid(52, n - 26)
    prev_tenkan, prev_kijun = mid(9, n - 1), mid(26, n - 1)
    rules = {
        "above_cloud": closes[-1] > max(span_a, span_b),
        "tenkan_above_kijun": tenkan > kijun,
        "fresh_cross_or_break": prev_tenkan <= prev_kijun or closes[-2] <= max(span_a, span_b),
        "lagging_line_clear": closes[-1] > highs[-27],
    }
    evidence = {**common_evidence(bars), "tenkan": round(tenkan, 4), "kijun": round(kijun, 4), "cloud_top": round(max(span_a, span_b), 4), "cloud_bottom": round(min(span_a, span_b), 4),
                "levels": {"kijun": round(kijun, 4), "cloud top": round(max(span_a, span_b), 4)}}
    return rules_result("long", rules, rules_quality(rules), evidence, "ichimoku_not_met", "Ichimoku (9/26/52): price above the cloud with a fresh tenkan/kijun cross or cloud break")


def aroon_cross(bars: list[Bar], t: dict) -> SetupResult:
    _, highs, lows, _, _ = vectors(bars)
    period = int(t["period"])
    if len(bars) < period + 3:
        return insufficient("long", "Aroon needs its period plus two bars")

    def aroon(end: int) -> tuple[float, float]:
        hi = highs[end - period - 1:end]
        lo = lows[end - period - 1:end]
        since_high = period - max(range(len(hi)), key=lambda i: (hi[i], i))
        since_low = period - max(range(len(lo)), key=lambda i: (-lo[i], i))
        return 100 * (period - since_high) / period, 100 * (period - since_low) / period

    up, down = aroon(len(bars))
    prev_up, prev_down = aroon(len(bars) - 1)
    rules = {"crossed_up": prev_up <= prev_down and up > down, "strong_up": up >= t["min_up"], "weak_down": down <= t["max_down"]}
    evidence = {**common_evidence(bars), "aroon_up": round(up, 1), "aroon_down": round(down, 1)}
    return rules_result("long", rules, rules_quality(rules), evidence, "aroon_cross_not_met", "Aroon up crossed above Aroon down with a recent period high")


def psar_flip(bars: list[Bar], t: dict) -> SetupResult:
    _, highs, lows, closes, _ = vectors(bars)
    if len(bars) < 30:
        return insufficient("neutral", "Parabolic SAR needs 30 bars")
    step, cap = t["acceleration"], t["max_acceleration"]
    trend = 1 if closes[1] >= closes[0] else -1
    sar = lows[0] if trend == 1 else highs[0]
    extreme = highs[0] if trend == 1 else lows[0]
    af = step
    trends = [trend]
    sars = [sar]
    for i in range(1, len(bars)):
        sar = sar + af * (extreme - sar)
        if trend == 1:
            sar = min(sar, lows[i - 1], lows[max(0, i - 2)])
            if lows[i] < sar:
                trend, sar, extreme, af = -1, extreme, lows[i], step
            elif highs[i] > extreme:
                extreme, af = highs[i], min(af + step, cap)
        else:
            sar = max(sar, highs[i - 1], highs[max(0, i - 2)])
            if highs[i] > sar:
                trend, sar, extreme, af = 1, extreme, highs[i], step
            elif lows[i] < extreme:
                extreme, af = lows[i], min(af + step, cap)
        trends.append(trend)
        sars.append(sar)
    flipped = trends[-1] != trends[-2]
    side = "long" if trends[-1] == 1 else "short"
    atr = average_true_range(highs, lows, closes, 14) or 1.0
    rules = {"flipped_this_bar": flipped, "clear_of_sar": abs(closes[-1] - sars[-1]) >= t["min_distance_atr"] * atr}
    evidence = {**common_evidence(bars), "sar": round(sars[-1], 4), "trend": side, "levels": {"SAR": round(sars[-1], 4)}}
    return rules_result(side, rules, rules_quality(rules), evidence, "psar_flip_not_met", f"Parabolic SAR ({step}/{cap}) flipped {'up' if side == 'long' else 'down'} on this bar")


def volume_dry_up(bars: list[Bar], t: dict) -> SetupResult:
    _, highs, lows, closes, volumes = vectors(bars)
    lookback = int(t["lookback_bars"])
    if len(bars) < max(lookback, 60) + 1:
        return insufficient("neutral", "Volume dry-up needs its lookback")
    s50 = sma(closes, 50)
    range_pct = (max(highs[-5:]) - min(lows[-5:])) / closes[-1]
    rules = {
        "lowest_volume": volumes[-1] <= min(volumes[-lookback:-1]),
        "above_sma50": closes[-1] > s50,
        "tight_5_bar_range": range_pct <= t["max_range_pct"],
    }
    evidence = {**common_evidence(bars), "volume_vs_lookback_min": round(volumes[-1] / max(min(volumes[-lookback:-1]), 1), 3), "range_5_pct": round(range_pct, 5)}
    return rules_result("long", rules, rules_quality(rules), evidence, "volume_dry_up_not_met", f"Lowest volume in {lookback} bars inside a tight range above SMA50 (quiet before a move)")


PATTERN_DEFINITIONS = {
    "stage_two_breakout": ("1.0.0", "Stage 2 Breakout", "Structure", "Weinstein stage 1->2: close above the 20-bar base, above a 150-day average that is no longer falling, on 1.5x volume.", ("1d",), 230, 25, "directional", ("stage", "prior_stage", "base_high", "breakout_rvol"), {"base_bars": 20, "lookback_bars": 20, "min_relative_volume": 1.5}, stage_two_breakout, ("weinstein", "stage", "breakout"), "leadership"),
    "cup_with_handle": ("1.0.0", "Cup with Handle", "Base Patterns", "Prior 25% advance, 12-65% rounded cup over 30-250 bars, 5-30 bar handle no deeper than 15% in the upper half, lighter handle volume.", ("1d",), 260, 250, "directional", ("cup_depth", "cup_bars", "handle_bars", "handle_depth", "pivot_distance"), {"max_cup_bars": 250, "min_cup_bars": 30, "min_depth": 0.12, "max_depth": 0.65, "max_rim_gap": 0.05, "min_handle_bars": 5, "max_handle_bars": 30, "max_handle_depth": 0.15, "min_prior_advance": 0.25}, cup_with_handle, ("oneil", "cup", "base", "daily"), "leadership"),
    "double_bottom": ("1.0.0", "Double Bottom", "Reversal", "Two lows within 3% at least 10 bars apart with a 10% rally between, confirmed by a close above the middle high.", ("1d", "1h"), 90, 60, "directional", ("first_low", "second_low", "middle_high"), {"lookback_bars": 60, "min_separation": 10, "max_low_difference": 0.03, "min_middle_rally": 0.10, "max_undercut": 0.03}, double_bottom, ("double-bottom", "reversal"), "reversal"),
    "ichimoku_bull": ("1.0.0", "Ichimoku Bullish", "Trend", "Price above the cloud and tenkan above kijun, with a fresh cross or cloud break on this bar.", ("5m", "15m", "1h", "1d"), 80, 26, "directional", ("tenkan", "kijun", "cloud_top"), {}, ichimoku_bull, ("ichimoku", "trend"), "trend"),
    "aroon_cross": ("1.0.0", "Aroon Cross", "Trend", "Aroon(14) up crosses above Aroon down, up >= 70 and down <= 30.", ("5m", "15m", "1h", "1d"), 30, 15, "directional", ("aroon_up", "aroon_down"), {"period": 14, "min_up": 70.0, "max_down": 30.0}, aroon_cross, ("aroon", "trend"), "trend"),
    "psar_flip": ("1.0.0", "Parabolic SAR Flip", "Trend", "Wilder parabolic SAR (0.02/0.2) flips direction on this bar, with price at least 0.3 ATR from the new SAR.", ("5m", "15m", "1h", "1d"), 60, 2, "mixed", ("sar", "trend"), {"acceleration": 0.02, "max_acceleration": 0.2, "min_distance_atr": 0.3}, psar_flip, ("psar", "reversal", "trend"), "trend"),
    "volume_dry_up": ("1.0.0", "Volume Dry-Up", "Contraction", "Lowest volume of the last 30 bars inside a 5-bar range under 4%, above SMA50.", ("1d", "1h"), 61, 30, "directional", ("volume_vs_lookback_min", "range_5_pct"), {"lookback_bars": 30, "max_range_pct": 0.04}, volume_dry_up, ("volume", "quiet", "contraction"), "contraction"),
}
