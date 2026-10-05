"""Regular-session intraday setups (America/New_York).

Only bars from the decision bar's own regular session are used for session
levels, and the opening range must be complete before a signal can fire.
"""
from __future__ import annotations

from datetime import time
from statistics import median

from .indicators import relative_volume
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


INTRADAY_DEFINITIONS = {
    "opening_range_breakout": ("1.0.0", "Opening Range Breakout", "First completed close above or below the 30-minute opening range of the regular session, with volume.", 30, 2, "mixed", ("or_high", "or_low", "or_width_pct", "bars_since_open"), {"range_minutes": 30, "min_relative_volume": 1.2, "max_range_pct": 0.04}, "0-100 rule completion plus relative volume. Session-level heuristic, not a trade instruction.", opening_range_breakout, ("orb", "opening", "intraday"), "momentum"),
    "vwap_reclaim": ("1.0.0", "VWAP Reclaim / Reject", "Close back through session VWAP after at least three bars on the other side, with volume.", 30, 4, "mixed", ("session_vwap", "distance_from_vwap_pct"), {"min_bars_other_side": 3, "min_relative_volume": 1.0}, "0-100 rule completion plus relative volume.", vwap_reclaim, ("vwap", "intraday", "reclaim"), "momentum"),
}
