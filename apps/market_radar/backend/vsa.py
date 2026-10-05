"""VSA / Wyckoff event detection with explicit context.

Each evaluator looks only at completed bars up to the decision bar. Trading-range
levels are measured on bars *before* the event bar, so a level is always known
at event time. Every rule is published as a boolean in the evidence; ``levels``
carries the analytical prices the chart draws; ``event_status`` separates a raw
candidate from a bar that has already been confirmed by later price action.

These are descriptive patterns (heuristic), not trade instructions.
"""
from __future__ import annotations

from dataclasses import dataclass
from statistics import fmean

from .indicators import average_true_range, close_location, percent_return, sma
from .schemas import Bar, SetupResult
from .setup_common import common_evidence, insufficient, rules_quality, rules_result, vectors


@dataclass(frozen=True)
class BarContext:
    atr: float
    avg_spread: float
    spread: float
    spread_atr: float
    spread_rel: float
    rvol: float
    clv: float
    support: float
    resistance: float
    range_atr: float
    support_touches: int
    resistance_touches: int
    trend_return: float | None
    sma50: float | None


def _touches(values: list[float], level: float, tolerance: float, above: bool, min_gap: int = 3) -> int:
    count = 0
    last = -min_gap
    for index, value in enumerate(values):
        near = value >= level - tolerance if above else value <= level + tolerance
        if near and index - last >= min_gap:
            count += 1
            last = index
    return count


def bar_context(bars: list[Bar], range_bars: int, trend_bars: int, touch_atr: float = 0.5) -> BarContext:
    """Context of the last bar; range levels exclude the last bar itself."""
    _, highs, lows, closes, volumes = vectors(bars)
    current = bars[-1]
    atr = average_true_range(highs[:-1], lows[:-1], closes[:-1], 14) or 1e-9
    spreads = [h - l for h, l in zip(highs[-21:-1], lows[-21:-1])]
    avg_spread = fmean(spreads) if spreads else atr
    baseline_volume = fmean(volumes[-21:-1])
    window_highs = highs[-(range_bars + 1):-1]
    window_lows = lows[-(range_bars + 1):-1]
    support, resistance = min(window_lows), max(window_highs)
    spread = current.high - current.low
    start = -(range_bars + 1)
    trend_return = None
    if len(closes) > range_bars + trend_bars + 1:
        trend_return = closes[start] / closes[start - trend_bars] - 1.0
    return BarContext(
        atr=atr,
        avg_spread=avg_spread or atr,
        spread=spread,
        spread_atr=spread / atr,
        spread_rel=spread / (avg_spread or atr),
        rvol=current.volume / baseline_volume if baseline_volume > 0 else 0.0,
        clv=close_location(current.open, current.high, current.low, current.close),
        support=support,
        resistance=resistance,
        range_atr=(resistance - support) / atr,
        support_touches=_touches(window_lows, support, touch_atr * atr, above=False),
        resistance_touches=_touches(window_highs, resistance, touch_atr * atr, above=True),
        trend_return=trend_return,
        sma50=sma(closes[:-1], 50),
    )


def _volume_character(rvol: float, clv: float, bullish: bool) -> tuple[str, float]:
    strong_close = clv >= 0.6 if bullish else clv <= 0.4
    if rvol < 0.8:
        return "low_volume", 12.0
    if rvol >= 1.5 and strong_close:
        return "high_volume_absorbed", 8.0
    if rvol >= 1.5:
        return "high_volume_weak_close", -10.0
    return "average_volume", 0.0


def _range_needed(t: dict) -> int:
    return int(t["range_bars"]) + int(t["trend_bars"]) + int(t.get("max_bars_since_event", 0)) + 20


def _false_break(bars: list[Bar], t: dict, bullish: bool) -> SetupResult:
    """Spring (bullish) or upthrust (bearish): a probe beyond a tested range edge that fails."""
    side = "long" if bullish else "short"
    name = "spring" if bullish else "upthrust"
    if len(bars) < _range_needed(t):
        return insufficient(side, f"{name.title()} needs a trading range plus trend history")
    range_bars, trend_bars = int(t["range_bars"]), int(t["trend_bars"])
    event_offset = None
    ctx = bar_context(bars, range_bars, trend_bars)
    for offset in range(int(t["max_bars_since_event"]) + 1):
        candidate_ctx = bar_context(bars[: len(bars) - offset], range_bars, trend_bars)
        event_bar = bars[len(bars) - 1 - offset]
        probed = event_bar.low < candidate_ctx.support if bullish else event_bar.high > candidate_ctx.resistance
        if probed:
            event_offset, ctx = offset, candidate_ctx
            break
    offset = event_offset or 0
    event_bar = bars[len(bars) - 1 - offset]
    after = bars[len(bars) - offset:] if offset else []
    current = bars[-1]
    level = ctx.support if bullish else ctx.resistance
    extreme = event_bar.low if bullish else event_bar.high
    penetration = (level - extreme if bullish else extreme - level) / ctx.atr
    if bullish:
        rules = {
            "trading_range": t["min_range_atr"] <= ctx.range_atr <= t["max_range_atr"],
            "support_tested": ctx.support_touches >= t["min_touches"],
            "undercut_support": event_offset is not None,
            "shallow_penetration": event_offset is not None and penetration <= t["max_penetration_atr"],
            "closed_back_above_support": current.close > level,
            "no_new_low_since": all(bar.low >= extreme for bar in after),
            "constructive_close": ctx.clv >= t["min_close_location"] or (offset > 0 and current.close > event_bar.high),
        }
        confirmed = offset > 0 and current.close > event_bar.high
    else:
        rules = {
            "trading_range": t["min_range_atr"] <= ctx.range_atr <= t["max_range_atr"],
            "resistance_tested": ctx.resistance_touches >= t["min_touches"],
            "overshot_resistance": event_offset is not None,
            "shallow_penetration": event_offset is not None and penetration <= t["max_penetration_atr"],
            "closed_back_below_resistance": current.close < level,
            "no_new_high_since": all(bar.high <= extreme for bar in after),
            "weak_close": ctx.clv <= 1 - t["min_close_location"] or (offset > 0 and current.close < event_bar.low),
        }
        confirmed = offset > 0 and current.close < event_bar.low
    character, bonus = _volume_character(ctx.rvol, ctx.clv, bullish)
    if confirmed:
        bonus += 8
    evidence = {
        **common_evidence(bars),
        "event_ts": event_bar.timestamp,
        "bars_since_event": offset,
        "event_status": "confirmed" if confirmed else "candidate",
        "range_support": round(ctx.support, 4),
        "range_resistance": round(ctx.resistance, 4),
        "range_width_atr": round(ctx.range_atr, 3),
        "touches": ctx.support_touches if bullish else ctx.resistance_touches,
        "penetration_atr": round(max(penetration, 0.0), 4) if event_offset is not None else 0.0,
        "event_close_location": round(ctx.clv, 4),
        "event_relative_volume": round(ctx.rvol, 4),
        "volume_character": character,
        "prior_trend_return": None if ctx.trend_return is None else round(ctx.trend_return, 6),
        "levels": {("support" if bullish else "resistance"): round(level, 4), (f"{name}_{'low' if bullish else 'high'}"): round(extreme, 4)},
    }
    explanation = (
        f"Wyckoff {name}: {'undercut of tested support' if bullish else 'overshoot of tested resistance'} "
        f"that closed back inside the range ({character.replace('_', ' ')}, {evidence['event_status']})"
    )
    return rules_result(side, rules, rules_quality(rules, bonus), evidence, f"{name}_context_not_met", explanation)


def vsa_spring(bars: list[Bar], t: dict) -> SetupResult:
    return _false_break(bars, t, bullish=True)


def vsa_upthrust(bars: list[Bar], t: dict) -> SetupResult:
    return _false_break(bars, t, bullish=False)


def vsa_test(bars: list[Bar], t: dict) -> SetupResult:
    """Low-volume retest of a recent spring low that holds above it."""
    if len(bars) < _range_needed(t):
        return insufficient("long", "Test needs a recent spring and range history")
    range_bars, trend_bars = int(t["range_bars"]), int(t["trend_bars"])
    current = bars[-1]
    spring_index = None
    spring_ctx = None
    for offset in range(int(t["min_bars_since_event"]), int(t["max_bars_since_event"]) + 1):
        index = len(bars) - 1 - offset
        ctx = bar_context(bars[: index + 1], range_bars, trend_bars)
        if bars[index].low < ctx.support:
            spring_index, spring_ctx = index, ctx
            break
    ctx = bar_context(bars, range_bars, trend_bars)
    if spring_index is None:
        rules = {"recent_spring": False, "holds_spring_low": False, "approaches_spring_low": False, "low_volume": ctx.rvol <= t["max_relative_volume"], "narrow_spread": ctx.spread_rel <= t["max_spread_rel"], "close_off_low": ctx.clv >= t["min_close_location"]}
        evidence = {**common_evidence(bars), "spring_ts": None}
        return rules_result("long", rules, rules_quality(rules), evidence, "test_context_not_met", "No recent spring to test")
    spring = bars[spring_index]
    between = bars[spring_index + 1:-1]
    rules = {
        "recent_spring": True,
        "spring_low_held": all(bar.low >= spring.low for bar in between),
        "holds_spring_low": current.low >= spring.low,
        "approaches_spring_low": current.low <= spring.low + t["max_test_distance_atr"] * ctx.atr,
        "low_volume": ctx.rvol <= t["max_relative_volume"] and current.volume < spring.volume,
        "narrow_spread": ctx.spread_rel <= t["max_spread_rel"],
        "close_off_low": ctx.clv >= t["min_close_location"],
    }
    bonus = max(0.0, 1 - ctx.rvol) * 20
    evidence = {
        **common_evidence(bars),
        "spring_ts": spring.timestamp,
        "bars_since_spring": len(bars) - 1 - spring_index,
        "spring_low": round(spring.low, 4),
        "spring_relative_volume": round(spring_ctx.rvol, 4),
        "test_relative_volume": round(ctx.rvol, 4),
        "spread_rel": round(ctx.spread_rel, 4),
        "close_location": round(ctx.clv, 4),
        "levels": {"support": round(spring_ctx.support, 4), "spring_low": round(spring.low, 4)},
    }
    return rules_result("long", rules, rules_quality(rules, bonus), evidence, "test_context_not_met", "Wyckoff test: quiet retest that holds above the spring low")


def vsa_shakeout(bars: list[Bar], t: dict) -> SetupResult:
    """Wide, high-volume flush below a short-term low inside an uptrend that recovers on the same bar."""
    if len(bars) < 70:
        return insufficient("long", "Shakeout needs 70 bars of trend context")
    ctx = bar_context(bars, int(t["low_bars"]), 20)
    current = bars[-1]
    rules = {
        "uptrend": ctx.sma50 is not None and bars[-2].close > ctx.sma50,
        "wide_spread": ctx.spread_atr >= t["min_spread_atr"],
        "high_volume": ctx.rvol >= t["min_relative_volume"],
        "undercut_recent_low": current.low < ctx.support,
        "recovered": ctx.clv >= t["min_close_location"] and current.close >= ctx.support,
    }
    evidence = {**common_evidence(bars), "recent_low": round(ctx.support, 4), "spread_atr": round(ctx.spread_atr, 4), "close_location": round(ctx.clv, 4), "sma50": None if ctx.sma50 is None else round(ctx.sma50, 4), "levels": {"support": round(ctx.support, 4), "shakeout_low": round(current.low, 4)}}
    bonus = min(ctx.rvol, 4.0) * 3
    return rules_result("long", rules, rules_quality(rules, bonus), evidence, "shakeout_context_not_met", "Shakeout: wide high-volume flush in an uptrend that closes back in the upper half")


def vsa_climax(bars: list[Bar], t: dict) -> SetupResult:
    """Selling climax after a decline (potential low) or buying climax after an advance (potential high)."""
    lookback = int(t["move_bars"])
    if len(bars) < max(60, lookback + 25):
        return insufficient("neutral", "Climax needs trend and volume history")
    _, highs, lows, closes, volumes = vectors(bars)
    ctx = bar_context(bars, 20, 20)
    move = percent_return(closes, lookback) or 0.0
    current = bars[-1]
    selling = move <= -t["min_move"]
    buying = move >= t["min_move"]
    side = "long" if selling else "short" if buying else "neutral"
    rules = {
        "extended_move": selling or buying,
        "ultra_volume": ctx.rvol >= t["min_relative_volume"] and current.volume >= max(volumes[-51:-1]) * t["min_volume_vs_50_max"],
        "wide_spread": ctx.spread_atr >= t["min_spread_atr"],
        "new_extreme": (current.low < ctx.support) if selling else (current.high > ctx.resistance) if buying else False,
        "close_off_extreme": (ctx.clv >= t["min_close_off"]) if selling else (ctx.clv <= 1 - t["min_close_off"]) if buying else False,
    }
    kind = "selling_climax" if selling else "buying_climax" if buying else "none"
    evidence = {**common_evidence(bars), "climax_type": kind, "move_return": round(move, 6), "spread_atr": round(ctx.spread_atr, 4), "close_location": round(ctx.clv, 4), "levels": {"climax_low" if selling else "climax_high": round(current.low if selling else current.high, 4)} if kind != "none" else {}}
    bonus = min(ctx.rvol, 5.0) * 3
    return rules_result(side, rules, rules_quality(rules, bonus), evidence, "climax_context_not_met", f"Climactic action ({kind.replace('_', ' ')}): extreme volume and spread at the end of an extended move")


def vsa_effort_vs_result(bars: list[Bar], t: dict) -> SetupResult:
    """High effort (volume) with little result (narrow spread, small change): absorption."""
    if len(bars) < 40:
        return insufficient("neutral", "Effort vs result needs 40 bars")
    _, _, _, closes, _ = vectors(bars)
    ctx = bar_context(bars, 20, 10)
    move = percent_return(closes[:-1], int(t["context_bars"])) or 0.0
    change_atr = abs(closes[-1] - closes[-2]) / ctx.atr
    side = "long" if move < 0 else "short"
    rules = {
        "high_effort": ctx.rvol >= t["min_relative_volume"],
        "small_spread": ctx.spread_rel <= t["max_spread_rel"],
        "small_change": change_atr <= t["max_change_atr"],
        "directional_context": abs(move) >= t["min_context_move"],
    }
    kind = "demand_absorbing_supply" if side == "long" else "supply_absorbing_demand"
    evidence = {**common_evidence(bars), "absorption_type": kind, "context_return": round(move, 6), "spread_rel": round(ctx.spread_rel, 4), "change_atr": round(change_atr, 4)}
    bonus = min(ctx.rvol, 4.0) * 3
    return rules_result(side, rules, rules_quality(rules, bonus), evidence, "effort_result_not_met", "Effort vs result: heavy volume produced little price progress (absorption)")


def vsa_stopping_volume(bars: list[Bar], t: dict) -> SetupResult:
    if len(bars) < 40:
        return insufficient("long", "Stopping volume requires trend, spread and volume context")
    _, _, lows, closes, _ = vectors(bars)
    ctx = bar_context(bars, 10, 10)
    ret10 = percent_return(closes, 10) or 0.0
    current = bars[-1]
    rules = {
        "prior_decline": ret10 <= t["max_return_10"],
        "down_bar_or_new_low": current.close < bars[-2].close or current.low < min(lows[-11:-1]),
        "high_volume": ctx.rvol >= t["min_relative_volume"],
        "wide_spread": ctx.spread_atr >= t["min_spread_atr"],
        "close_off_low": ctx.clv >= t["min_close_location"],
    }
    bonus = abs(min(ret10, 0.0)) * 60 + min(ctx.rvol, 4.0) * 2
    evidence = {**common_evidence(bars), "return_10": round(ret10, 6), "spread_atr": round(ctx.spread_atr, 4), "close_location": round(ctx.clv, 4), "levels": {"stopping_low": round(current.low, 4)}}
    return rules_result("long", rules, rules_quality(rules, bonus), evidence, "stopping_volume_context_not_met", "Stopping volume: heavy, wide bar after a decline that closes away from its low")


def _low_volume(bars: list[Bar], t: dict, bullish: bool) -> SetupResult:
    side = "long" if bullish else "short"
    if len(bars) < 60:
        return insufficient(side, "No supply / no demand needs 60 bars of trend context")
    _, _, _, closes, volumes = vectors(bars)
    ctx = bar_context(bars, 20, 10)
    ret5 = percent_return(closes, 5) or 0.0
    current, previous = bars[-1], bars[-2]
    trend_ok = ctx.sma50 is not None and (previous.close > ctx.sma50 if bullish else previous.close < ctx.sma50)
    rules = {
        ("down_bar" if bullish else "up_bar"): current.close < previous.close if bullish else current.close > previous.close,
        "volume_below_prior_two": current.volume < volumes[-2] and current.volume < volumes[-3],
        "low_volume": ctx.rvol <= t["max_volume_ratio"],
        "narrow_spread": ctx.spread_rel <= t["max_spread_rel"],
        ("uptrend_context" if bullish else "downtrend_context"): trend_ok,
        ("short_pullback" if bullish else "short_rally"): ret5 < 0 if bullish else ret5 > 0,
    }
    bonus = (1 - min(ctx.rvol / t["max_volume_ratio"], 1)) * 12 + (1 - min(ctx.spread_rel / t["max_spread_rel"], 1)) * 8
    evidence = {**common_evidence(bars), "volume_ratio": round(ctx.rvol, 4), "spread_rel": round(ctx.spread_rel, 4), "return_5": round(ret5, 6), "sma50": None if ctx.sma50 is None else round(ctx.sma50, 4)}
    if bullish:
        return rules_result(side, rules, rules_quality(rules, bonus), evidence, "no_supply_context_not_met", "No supply: narrow, quiet down bar during a pullback in an uptrend")
    return rules_result(side, rules, rules_quality(rules, bonus), evidence, "no_demand_context_not_met", "No demand: narrow, quiet up bar during a rally in a downtrend")


def vsa_no_supply(bars: list[Bar], t: dict) -> SetupResult:
    return _low_volume(bars, t, bullish=True)


def vsa_no_demand(bars: list[Bar], t: dict) -> SetupResult:
    return _low_volume(bars, t, bullish=False)


FALSE_BREAK_THRESHOLDS = {"range_bars": 30, "trend_bars": 20, "max_bars_since_event": 2, "min_range_atr": 2.0, "max_range_atr": 14.0, "min_touches": 2, "max_penetration_atr": 1.25, "min_close_location": 0.5}
VSA_DEFINITIONS = {
    # setup_id: (version, display, description, timeframes-all, history, window, side, features, thresholds, quality text, fn, tags, hint)
    "vsa_spring": ("2.0.0", "Wyckoff Spring", "Undercut of a tested trading-range support that closes back inside the range within two bars.", 72, 3, "directional", ("range_support", "range_width_atr", "touches", "penetration_atr", "volume_character", "event_status"), dict(FALSE_BREAK_THRESHOLDS), "0-100 rule completion plus volume character and confirmation. Not a trade instruction.", vsa_spring, ("vsa", "wyckoff", "spring", "support"), "reversal"),
    "vsa_upthrust": ("2.0.0", "Wyckoff Upthrust", "Overshoot of a tested trading-range resistance that closes back inside the range within two bars.", 72, 3, "directional", ("range_resistance", "range_width_atr", "touches", "penetration_atr", "volume_character", "event_status"), dict(FALSE_BREAK_THRESHOLDS), "0-100 rule completion plus volume character and confirmation. Not a trade instruction.", vsa_upthrust, ("vsa", "wyckoff", "upthrust", "resistance"), "reversal"),
    "vsa_test": ("1.0.0", "Wyckoff Test", "Quiet retest that holds above a spring low from the last 3-15 bars.", 90, 16, "directional", ("spring_ts", "spring_low", "test_relative_volume", "spread_rel"), {"range_bars": 30, "trend_bars": 20, "min_bars_since_event": 2, "max_bars_since_event": 15, "max_test_distance_atr": 1.0, "max_relative_volume": 0.9, "max_spread_rel": 1.0, "min_close_location": 0.4}, "0-100 rule completion plus volume quietness. Not a trade instruction.", vsa_test, ("vsa", "wyckoff", "test", "secondary-test"), "reversal"),
    "vsa_shakeout": ("1.0.0", "Shakeout", "Wide, high-volume flush below the 10-bar low in an uptrend that recovers into the upper half of the bar.", 70, 11, "directional", ("recent_low", "spread_atr", "close_location"), {"low_bars": 10, "min_spread_atr": 1.5, "min_relative_volume": 1.5, "min_close_location": 0.5}, "0-100 rule completion plus volume. Not a trade instruction.", vsa_shakeout, ("vsa", "wyckoff", "shakeout"), "reversal"),
    "vsa_climax": ("1.0.0", "Climactic Action", "Selling climax after a 20-bar decline or buying climax after an advance: ultra volume, wide spread, new extreme, close off the extreme.", 60, 21, "mixed", ("climax_type", "move_return", "spread_atr", "close_location"), {"move_bars": 20, "min_move": 0.10, "min_relative_volume": 2.5, "min_volume_vs_50_max": 0.9, "min_spread_atr": 1.8, "min_close_off": 0.35}, "0-100 rule completion plus volume. Describes exhaustion context, not a reversal forecast.", vsa_climax, ("vsa", "climax", "exhaustion"), "reversal"),
    "vsa_effort_vs_result": ("1.0.0", "Effort vs Result", "High relative volume with a narrow spread and small change after a directional move (absorption).", 40, 11, "mixed", ("absorption_type", "context_return", "spread_rel", "change_atr"), {"context_bars": 10, "min_relative_volume": 2.0, "max_spread_rel": 0.7, "max_change_atr": 0.5, "min_context_move": 0.03}, "0-100 rule completion plus volume. Not a trade instruction.", vsa_effort_vs_result, ("vsa", "absorption", "effort-result"), "reversal"),
    "vsa_stopping_volume": ("2.0.0", "Stopping Volume", "High-volume wide down bar or new low after a decline that closes away from its low.", 40, 11, "directional", ("return_10", "spread_atr", "close_location"), {"max_return_10": -0.04, "min_relative_volume": 1.8, "min_spread_atr": 1.2, "min_close_location": 0.45}, "0-100 rule completion plus decline depth and volume.", vsa_stopping_volume, ("vsa", "stopping-volume", "reversal"), "reversal"),
    "vsa_no_supply": ("2.0.0", "No Supply", "Narrow down bar on volume below the prior two bars and the 20-bar average, during a pullback in an uptrend.", 60, 5, "directional", ("volume_ratio", "spread_rel", "return_5"), {"max_volume_ratio": 0.8, "max_spread_rel": 0.8}, "0-100 rule completion plus quietness.", vsa_no_supply, ("vsa", "no-supply", "low-volume"), "trend"),
    "vsa_no_demand": ("2.0.0", "No Demand", "Narrow up bar on volume below the prior two bars and the 20-bar average, during a rally in a downtrend.", 60, 5, "directional", ("volume_ratio", "spread_rel", "return_5"), {"max_volume_ratio": 0.8, "max_spread_rel": 0.8}, "0-100 rule completion plus quietness.", vsa_no_demand, ("vsa", "no-demand", "low-volume"), "reversal"),
}
