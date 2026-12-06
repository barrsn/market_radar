"""Regular-session intraday setups (America/New_York).

Only bars from the decision bar's own regular session are used for session
levels, and the opening range must be complete before a signal can fire.
"""
from __future__ import annotations

from datetime import time
from statistics import median

from .indicators import ema_series, relative_volume
from .market_calendar import NY, TIMEFRAME_SECONDS
from .schemas import Bar, SetupResult, parse_utc
from .setup_common import common_evidence, insufficient, rules_quality, rules_result

SESSION_OPEN = time(9, 30)
SESSION_CLOSE = time(16, 0)


def session_bars(bars: list[Bar]) -> list[Bar]:
    """Bars of the last bar's regular session, in order."""
    last_day = parse_utc(bars[-1].timestamp).astimezone(NY).date()
    out = []
    for bar in reversed(bars):
        local = parse_utc(bar.timestamp).astimezone(NY)
        if local.date() != last_day:
            break
        if SESSION_OPEN <= local.time() < SESSION_CLOSE:
            out.append(bar)
    out.reverse()
    return out


def time_of_day_rvol(bars: list[Bar], min_sessions: int = 3) -> dict | None:
    """Cumulative volume so far today versus the median cumulative volume at the same time on prior sessions.

    Plain RVOL (bar volume / average bar volume) misreads the open, where volume
    is always heavy; this compares like with like (spec A39.4).
    """
    by_day: dict = {}
    for bar in bars:
        local = parse_utc(bar.timestamp).astimezone(NY)
        if SESSION_OPEN <= local.time() < SESSION_CLOSE:
            by_day.setdefault(local.date(), []).append((local.time(), bar.volume))
    if len(by_day) < min_sessions + 1:
        return None
    days = sorted(by_day)
    today = by_day[days[-1]]
    cutoff = today[-1][0]
    so_far = sum(volume for _, volume in today)
    history = [sum(volume for moment, volume in by_day[day] if moment <= cutoff) for day in days[:-1]]
    history = [value for value in history if value > 0]
    if len(history) < min_sessions:
        return None
    baseline = median(history)
    return {"tod_rvol": round(so_far / baseline, 3) if baseline else None, "tod_sessions": len(history), "tod_cutoff": cutoff.strftime("%H:%M")}


def _timeframe(bars: list[Bar]) -> int:
    if len(bars) < 2:
        return 0
    return int((parse_utc(bars[-1].timestamp) - parse_utc(bars[-2].timestamp)).total_seconds())


def opening_range_breakout(bars: list[Bar], t: dict) -> SetupResult:
    """First completed close beyond the opening range of today's session."""
    step = _timeframe(bars)
    if len(bars) < 30 or step not in (TIMEFRAME_SECONDS["5m"], TIMEFRAME_SECONDS["15m"]):
        return insufficient("neutral", "Opening range breakout needs 5m or 15m bars")
    session = session_bars(bars)
    range_bars = max(1, int(t["range_minutes"] * 60 // step))
    first = parse_utc(session[0].timestamp).astimezone(NY).time() if session else None
    if len(session) <= range_bars or first != SESSION_OPEN:
        rules = {"session_started_at_open": first == SESSION_OPEN, "opening_range_complete": len(session) > range_bars, "first_break": False, "volume_confirmed": False}
        return rules_result("neutral", rules, rules_quality(rules), {**common_evidence(bars)}, "opening_range_not_ready", "Opening range is not complete yet")
    opening = session[:range_bars]
    or_high = max(bar.high for bar in opening)
    or_low = min(bar.low for bar in opening)
    after = session[range_bars:]
    current = after[-1]
    up = current.close > or_high
    down = current.close < or_low
    earlier = after[:-1]
    first_break = (up and all(bar.close <= or_high for bar in earlier)) or (down and all(bar.close >= or_low for bar in earlier))
    rvol = relative_volume([bar.volume for bar in bars], 20) or 0.0
    width = (or_high - or_low) / or_low if or_low else 0.0
    rules = {
        "session_started_at_open": True,
        "opening_range_complete": True,
        "closed_outside_range": up or down,
        "first_break": first_break,
        "volume_confirmed": rvol >= t["min_relative_volume"],
        "range_not_too_wide": width <= t["max_range_pct"],
    }
    side = "long" if up else "short" if down else "neutral"
    evidence = {**common_evidence(bars), "or_minutes": int(t["range_minutes"]), "or_high": round(or_high, 4), "or_low": round(or_low, 4), "or_width_pct": round(width, 6), "bars_since_open": len(session), "levels": {"OR high": round(or_high, 4), "OR low": round(or_low, 4)}}
    return rules_result(side, rules, rules_quality(rules, min(rvol, 3.0) * 5), evidence, "opening_range_breakout_not_met", f"First close {'above' if up else 'below' if down else 'outside'} the {int(t['range_minutes'])}-minute opening range")


def session_vwap(session: list[Bar]) -> list[float]:
    total_pv = total_volume = 0.0
    out = []
    for bar in session:
        typical = (bar.high + bar.low + bar.close) / 3.0
        total_pv += typical * bar.volume
        total_volume += bar.volume
        out.append(total_pv / total_volume if total_volume > 0 else typical)
    return out


def vwap_reclaim(bars: list[Bar], t: dict) -> SetupResult:
    """Close back above (reclaim) or below (reject) session VWAP after several bars on the other side."""
    step = _timeframe(bars)
    if len(bars) < 30 or step not in (TIMEFRAME_SECONDS["5m"], TIMEFRAME_SECONDS["15m"]):
        return insufficient("neutral", "VWAP reclaim needs 5m or 15m bars")
    session = session_bars(bars)
    need = int(t["min_bars_other_side"]) + 1
    if len(session) <= need:
        rules = {"enough_session_bars": False, "crossed_vwap": False, "held_other_side": False, "volume_confirmed": False}
        return rules_result("neutral", rules, rules_quality(rules), {**common_evidence(bars)}, "vwap_session_too_short", "Not enough session bars for a VWAP cross")
    vwap = session_vwap(session)
    closes = [bar.close for bar in session]
    reclaim = closes[-1] > vwap[-1] and closes[-2] <= vwap[-2]
    reject = closes[-1] < vwap[-1] and closes[-2] >= vwap[-2]
    prior = range(len(session) - need, len(session) - 1)
    held = all(closes[i] <= vwap[i] for i in prior) if reclaim else all(closes[i] >= vwap[i] for i in prior) if reject else False
    rvol = relative_volume([bar.volume for bar in bars], 20) or 0.0
    rules = {
        "enough_session_bars": True,
        "crossed_vwap": reclaim or reject,
        "held_other_side": held,
        "volume_confirmed": rvol >= t["min_relative_volume"],
    }
    side = "long" if reclaim else "short" if reject else "neutral"
    evidence = {**common_evidence(bars), "session_vwap": round(vwap[-1], 4), "distance_from_vwap_pct": round(closes[-1] / vwap[-1] - 1.0, 6), "levels": {"VWAP": round(vwap[-1], 4)}}
    kind = "reclaim" if reclaim else "rejection" if reject else "cross"
    return rules_result(side, rules, rules_quality(rules, min(rvol, 3.0) * 5), evidence, "vwap_cross_not_met", f"Session VWAP {kind} after {need - 1}+ bars on the other side")


# ---------------------------------------------------------------------------
# Intraday trend-following setups. Shared context: today's regular session only, session
# VWAP, and EMA9/EMA20 over every bar supplied (prior sessions warm the averages up, so
# the first bars of the day are not computed from three values). Each is symmetric: the
# short side mirrors the long side. Thresholds are a priori conventions, not fitted.
# ---------------------------------------------------------------------------
def _trend_context(bars: list[Bar]) -> dict | None:
    session = session_bars(bars)
    if not session:
        return None
    closes_all = [bar.close for bar in bars]
    ema9_all, ema20_all = ema_series(closes_all, 9), ema_series(closes_all, 20)
    if len(ema20_all) < len(closes_all):  # not enough bars to warm the averages
        return None
    n = len(session)
    vwap = session_vwap(session)
    closes = [bar.close for bar in session]
    above = sum(c > v for c, v in zip(closes, vwap)) / n
    below = sum(c < v for c, v in zip(closes, vwap)) / n
    return {
        "session": session, "vwap": vwap, "closes": closes,
        "ema9": ema9_all[-n:], "ema20": ema20_all[-n:],
        "share_above_vwap": above, "share_below_vwap": below,
        "hod": max(bar.high for bar in session), "lod": min(bar.low for bar in session),
    }


def _bar_minutes_ok(bars: list[Bar]) -> bool:
    return _timeframe(bars) in (TIMEFRAME_SECONDS["5m"], TIMEFRAME_SECONDS["15m"])


def _base_evidence(bars: list[Bar], ctx: dict) -> dict:
    return {
        **common_evidence(bars),
        "session_vwap": round(ctx["vwap"][-1], 4),
        "ema9": round(ctx["ema9"][-1], 4),
        "ema20": round(ctx["ema20"][-1], 4),
        "share_above_vwap": round(ctx["share_above_vwap"], 4),
        "share_below_vwap": round(ctx["share_below_vwap"], 4),
        "session_bars": len(ctx["session"]),
        "levels": {"VWAP": round(ctx["vwap"][-1], 4), "HOD": round(ctx["hod"], 4), "LOD": round(ctx["lod"], 4)},
    }


def vwap_trend_day(bars: list[Bar], t: dict) -> SetupResult:
    """A trend day in progress: most of the session on one side of VWAP, EMA9 over EMA20,
    the lows (highs) of the last third above (below) those of the first third, and the
    last close near that end of the day's range."""
    if len(bars) < 40 or not _bar_minutes_ok(bars):
        return insufficient("neutral", "VWAP trend day needs 5m or 15m bars")
    ctx = _trend_context(bars)
    min_bars = max(4, int(t["min_session_minutes"] * 60 // _timeframe(bars)))
    if ctx is None or len(ctx["session"]) < min_bars:
        rules = {"enough_session_bars": False, "held_vwap_side": False, "ema_stack": False, "structure": False, "near_extreme": False}
        return rules_result("neutral", rules, rules_quality(rules), {**common_evidence(bars)}, "trend_day_too_early", f"Needs {t['min_session_minutes']} minutes of the session first")
    session, closes = ctx["session"], ctx["closes"]
    long = closes[-1] > ctx["vwap"][-1] and ctx["share_above_vwap"] >= ctx["share_below_vwap"]
    third = max(1, len(session) // 3)
    first, last_third = session[:third], session[-third:]
    day_range = ctx["hod"] - ctx["lod"]
    if long:
        held = ctx["share_above_vwap"] >= t["min_share_vwap_side"]
        stack = ctx["ema9"][-1] > ctx["ema20"][-1] and closes[-1] > ctx["ema20"][-1]
        structure = min(b.low for b in last_third) > min(b.low for b in first)
        near = day_range > 0 and (ctx["hod"] - closes[-1]) / day_range <= t["max_from_extreme_share"]
    else:
        held = ctx["share_below_vwap"] >= t["min_share_vwap_side"]
        stack = ctx["ema9"][-1] < ctx["ema20"][-1] and closes[-1] < ctx["ema20"][-1]
        structure = max(b.high for b in last_third) < max(b.high for b in first)
        near = day_range > 0 and (closes[-1] - ctx["lod"]) / day_range <= t["max_from_extreme_share"]
    rules = {"enough_session_bars": True, "held_vwap_side": held, "ema_stack": stack, "structure": structure, "near_extreme": near}
    share = ctx["share_above_vwap"] if long else ctx["share_below_vwap"]
    side = ("long" if long else "short") if any((held, stack)) else "neutral"
    return rules_result(side, rules, rules_quality(rules, share * 20), _base_evidence(bars, ctx), "trend_day_not_met",
                        f"Trend day {'up' if long else 'down'}: {share:.0%} of session closes on that side of VWAP")


def trend_pullback(bars: list[Bar], t: dict) -> SetupResult:
    """First resumption after a pullback inside an intraday trend: the trend context holds
    (VWAP side, EMA9 over EMA20), a recent bar tagged EMA20 or VWAP without closing through
    VWAP, and this bar closes beyond the previous bar's high (low)."""
    if len(bars) < 40 or not _bar_minutes_ok(bars):
        return insufficient("neutral", "Intraday trend pullback needs 5m or 15m bars")
    ctx = _trend_context(bars)
    lookback = int(t["pullback_bars"])
    if ctx is None or len(ctx["session"]) < lookback + 4:
        rules = {"trend_context": False, "pullback_tagged_support": False, "held_vwap": False, "resumed": False}
        return rules_result("neutral", rules, rules_quality(rules), {**common_evidence(bars)}, "trend_pullback_too_early", "Session too short for a pullback")
    session, closes, vwap, ema20, ema9 = ctx["session"], ctx["closes"], ctx["vwap"], ctx["ema20"], ctx["ema9"]
    long = ema9[-1] >= ema20[-1]
    window = range(len(session) - 1 - lookback, len(session) - 1)
    tol = t["touch_tolerance_pct"] / 100.0
    if long:
        context = ctx["share_above_vwap"] >= t["min_share_vwap_side"] and ema9[-1] > ema20[-1]
        tagged = any(session[i].low <= max(ema20[i], vwap[i]) * (1 + tol) for i in window)
        held = all(closes[i] >= vwap[i] * (1 - tol) for i in window)
        resumed = closes[-1] > session[-2].high and closes[-1] > ema9[-1]
    else:
        context = ctx["share_below_vwap"] >= t["min_share_vwap_side"] and ema9[-1] < ema20[-1]
        tagged = any(session[i].high >= min(ema20[i], vwap[i]) * (1 - tol) for i in window)
        held = all(closes[i] <= vwap[i] * (1 + tol) for i in window)
        resumed = closes[-1] < session[-2].low and closes[-1] < ema9[-1]
    rules = {"trend_context": context, "pullback_tagged_support": tagged, "held_vwap": held, "resumed": resumed}
    rvol = relative_volume([bar.volume for bar in bars], 20) or 0.0
    side = ("long" if long else "short") if context else "neutral"
    return rules_result(side, rules, rules_quality(rules, min(rvol, 3.0) * 5), _base_evidence(bars, ctx), "trend_pullback_not_met",
                        f"Pullback to EMA20/VWAP inside an intraday {'up' if long else 'down'}trend, then a close beyond the prior bar")


def hod_flag_break(bars: list[Bar], t: dict) -> SetupResult:
    """First close through the high (low) of day after a tight flag: the extreme was set at
    least N bars ago, the flag since then is narrow relative to the day's range and held
    above (below) VWAP, and the breakout bar trades more volume than the flag's average."""
    if len(bars) < 40 or not _bar_minutes_ok(bars):
        return insufficient("neutral", "HOD/LOD flag break needs 5m or 15m bars")
    ctx = _trend_context(bars)
    min_flag = int(t["min_flag_bars"])
    if ctx is None or len(ctx["session"]) < min_flag + 3:
        rules = {"flag_long_enough": False, "flag_tight": False, "flag_held_vwap": False, "broke_extreme": False, "volume_expanded": False}
        return rules_result("neutral", rules, rules_quality(rules), {**common_evidence(bars)}, "flag_break_too_early", "Session too short for a flag")
    session, vwap = ctx["session"], ctx["vwap"]
    prior = session[:-1]
    current = session[-1]
    prior_hod, prior_lod = max(b.high for b in prior), min(b.low for b in prior)
    long = current.close > prior_hod or (current.close >= prior_lod and ctx["share_above_vwap"] >= ctx["share_below_vwap"])
    if long:
        idx = max(i for i, b in enumerate(prior) if b.high == prior_hod)
        flag = prior[idx + 1:]
        broke = current.close > prior_hod
        held = bool(flag) and all(b.low >= vwap[idx + 1 + k] for k, b in enumerate(flag))
    else:
        idx = max(i for i, b in enumerate(prior) if b.low == prior_lod)
        flag = prior[idx + 1:]
        broke = current.close < prior_lod
        held = bool(flag) and all(b.high <= vwap[idx + 1 + k] for k, b in enumerate(flag))
    day_range = prior_hod - prior_lod
    flag_range = (max(b.high for b in flag) - min(b.low for b in flag)) if flag else 0.0
    flag_volume = sum(b.volume for b in flag) / len(flag) if flag else 0.0
    rules = {
        "flag_long_enough": len(flag) >= min_flag,
        "flag_tight": bool(flag) and day_range > 0 and flag_range / day_range <= t["max_flag_range_share"],
        "flag_held_vwap": held,
        "broke_extreme": broke,
        "volume_expanded": flag_volume > 0 and current.volume >= t["min_volume_vs_flag"] * flag_volume,
    }
    side = "long" if long else "short"
    evidence = {**_base_evidence(bars, ctx), "flag_bars": len(flag), "flag_range_share": round(flag_range / day_range, 4) if day_range else None,
                "breakout_volume_vs_flag": round(current.volume / flag_volume, 3) if flag_volume else None,
                "levels": {"VWAP": round(vwap[-1], 4), "prior HOD": round(prior_hod, 4), "prior LOD": round(prior_lod, 4)}}
    return rules_result(side if broke else "neutral", rules, rules_quality(rules), evidence, "flag_break_not_met",
                        f"First close through the {'high' if long else 'low'} of day after a {len(flag)}-bar flag")


INTRADAY_DEFINITIONS = {
    "opening_range_breakout": ("1.0.0", "Opening Range Breakout", "First completed close above or below the 30-minute opening range of the regular session, with volume.", 30, 2, "mixed", ("or_high", "or_low", "or_width_pct", "bars_since_open"), {"range_minutes": 30, "min_relative_volume": 1.2, "max_range_pct": 0.04}, "0-100 rule completion plus relative volume. Session-level heuristic, not a trade instruction.", opening_range_breakout, ("orb", "opening", "intraday"), "momentum"),
    "vwap_trend_day": ("1.0.0", "VWAP Trend Day", "Trend day in progress: at least 80% of session closes on one side of VWAP, EMA9 over EMA20, rising lows (falling highs) and the close in the top (bottom) quarter of the day's range.", 40, 3, "mixed", ("session_vwap", "ema9", "ema20", "share_above_vwap", "share_below_vwap"), {"min_session_minutes": 60, "min_share_vwap_side": 0.8, "max_from_extreme_share": 0.25}, "0-100 rule completion plus the share of the session on the trend side of VWAP. Descriptive, not a forecast.", vwap_trend_day, ("trend", "vwap", "intraday", "trend-day"), "momentum"),
    "intraday_trend_pullback": ("1.0.0", "Intraday Trend Pullback", "Inside an intraday trend (70%+ of closes on one side of VWAP, EMA9 over EMA20), a pullback in the last six bars tags EMA20 or VWAP without closing through VWAP, then a close beyond the prior bar's high (low).", 40, 2, "mixed", ("session_vwap", "ema9", "ema20", "share_above_vwap"), {"pullback_bars": 6, "touch_tolerance_pct": 0.1, "min_share_vwap_side": 0.7}, "0-100 rule completion plus relative volume. Descriptive, not a forecast.", trend_pullback, ("trend", "pullback", "vwap", "ema", "intraday"), "momentum"),
    "hod_flag_break": ("1.0.0", "HOD / LOD Flag Break", "First close through the high (low) of day after a flag of at least six bars that stays within 35% of the day's range and above (below) VWAP, on more volume than the flag's average.", 40, 2, "mixed", ("flag_bars", "flag_range_share", "breakout_volume_vs_flag", "session_vwap"), {"min_flag_bars": 6, "max_flag_range_share": 0.35, "min_volume_vs_flag": 1.3}, "0-100 rule completion. Descriptive, not a forecast.", hod_flag_break, ("trend", "breakout", "flag", "hod", "intraday"), "momentum"),
    "vwap_reclaim": ("1.0.0", "VWAP Reclaim / Reject", "Close back through session VWAP after at least three bars on the other side, with volume.", 30, 4, "mixed", ("session_vwap", "distance_from_vwap_pct"), {"min_bars_other_side": 3, "min_relative_volume": 1.0}, "0-100 rule completion plus relative volume.", vwap_reclaim, ("vwap", "intraday", "reclaim"), "momentum"),
}
