"""Whole-market breadth from the daily-close history tier, with history.

Before this module the scanner's "Breadth" KPI was computed over the 40-80 candidates a scan
had just SELECTED for strength -- a biased sample presented as market breadth -- and the
Market tab's A/D came from one delayed snapshot with no history. Here every completed session
of the last ``WINDOW_SESSIONS`` is measured over the same universe, from completed closes only.

Rules:
  * Every count carries its own denominator. A symbol with no close on a session, or whose
    previous close is not the calendar's previous session, is UNKNOWN for that comparison --
    never a decliner, never unchanged.
  * Series with a price discontinuity (unadjusted split, see close_history.py) are excluded:
    one 1:20 reverse split would otherwise add a fake ">= +4%" advancer.
  * Closing basis: new highs/lows compare closes (spark carries no highs/lows), and are
    labelled so -- they are not the exchange's official intraday new-high counts.
  * Survivorship: the universe is today's listed common stocks; past sessions are measured
    over that same membership, which leaves out names delisted since. Disclosed, not fixed.

The Stockbee-style momentum counts (+/-4% day, 5/10-day ratio) follow the definitions in
xang1234/stock-screener's breadth service (Apache-2.0), except that missing data is unknown
here rather than 0.0.
"""
from __future__ import annotations

from collections import Counter, deque
from datetime import date
from typing import Any, Iterable, Mapping, Sequence

from .data_contracts import is_derivative_listing

# 120 sessions: long enough for the McClellan oscillator's 39-session EMA to forget its
# seed (0.95^81 < 2%), short enough that 52-week highs/lows (which need 252 PRIOR closes of
# the 320 kept) are measured on the most recent sessions; older ones report them as null.
WINDOW_SESSIONS = 120
MCCLELLAN_FAST, MCCLELLAN_SLOW = 19, 39
ZWEIG_EMA, ZWEIG_LOW, ZWEIG_HIGH, ZWEIG_DAYS = 10, 0.40, 0.615, 10
HIGH_LOW_INDEX_DAYS = 10
BIG_MOVE = 0.04
SMA_PERIODS = (20, 50, 200)
HIGH_LOW_LOOKBACK = 252
MIN_SESSION_SHARE = 0.5   # a date counts as a session when at least half the series have it
METHOD = (
    "completed daily closes, today's listed US common stocks priced >= $1; advance/decline vs the "
    "previous session's close; +/-4% day counts; % of closes above their own 20/50/200-session SMA; "
    "new 52-week CLOSING highs/lows (close vs the prior 252 closes). Unknown is never counted as down."
)


def _prior_window_extremes(closes: Sequence[float], window: int) -> tuple[list[float | None], list[float | None]]:
    """For each index i: max and min of closes[i-window:i] (the PRIOR window, excluding i),
    or None when fewer than ``window`` prior closes exist. Monotonic deques, O(n)."""
    highs: list[float | None] = [None] * len(closes)
    lows: list[float | None] = [None] * len(closes)
    max_q: deque[int] = deque()
    min_q: deque[int] = deque()
    for i, value in enumerate(closes):
        if i >= window:
            while max_q and max_q[0] < i - window:
                max_q.popleft()
            while min_q and min_q[0] < i - window:
                min_q.popleft()
            highs[i] = closes[max_q[0]]
            lows[i] = closes[min_q[0]]
        while max_q and closes[max_q[-1]] <= value:
            max_q.pop()
        max_q.append(i)
        while min_q and closes[min_q[-1]] >= value:
            min_q.pop()
        min_q.append(i)
    return highs, lows


def _ratio(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator, 4) if denominator else None


def _ema(values: Sequence[float | None], span: int) -> list[float | None]:
    """Standard EMA (alpha = 2/(span+1)) seeded with the first known value; None stays None."""
    alpha = 2.0 / (span + 1.0)
    out: list[float | None] = []
    current = None
    for value in values:
        if value is not None:
            current = value if current is None else current + alpha * (value - current)
        out.append(None if value is None else current)
    return out


def _indicators(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Classic breadth indicators over the session rows (all descriptive, none a forecast):
      * McClellan oscillator: EMA19 - EMA39 of ratio-adjusted net advances,
        1000 * (A - D) / (A + D)  (McClellan's ratio-adjusted form).
      * Zweig breadth thrust: the 10-session EMA of A / (A + D) rising from below 0.40 to
        above 0.615 within 10 sessions (Martin Zweig, "Winning on Wall Street").
      * High-low index: 10-session SMA of new highs / (new highs + new lows), in percent.
    Each value is written onto its row; ``latest`` carries the last values and the thrust."""
    rana = [1000.0 * (r["advancers"] - r["decliners"]) / (r["advancers"] + r["decliners"]) if r["advancers"] + r["decliners"] else None for r in rows]
    fast, slow = _ema(rana, MCCLELLAN_FAST), _ema(rana, MCCLELLAN_SLOW)
    share = [r["advancers"] / (r["advancers"] + r["decliners"]) if r["advancers"] + r["decliners"] else None for r in rows]
    zweig = _ema(share, ZWEIG_EMA)
    record = [None if r["new_52w_highs"] is None or r["new_52w_highs"] + r["new_52w_lows"] == 0 else
              100.0 * r["new_52w_highs"] / (r["new_52w_highs"] + r["new_52w_lows"]) for r in rows]
    thrust_on = None
    for k, row in enumerate(rows):
        warm = k + 1 >= MCCLELLAN_SLOW
        row["mcclellan"] = round(fast[k] - slow[k], 2) if warm and fast[k] is not None and slow[k] is not None else None
        row["zweig_ema"] = round(zweig[k], 4) if k + 1 >= ZWEIG_EMA and zweig[k] is not None else None
        window = [record[j] for j in range(max(0, k - HIGH_LOW_INDEX_DAYS + 1), k + 1)]
        row["high_low_index"] = round(sum(window) / len(window), 1) if len(window) == HIGH_LOW_INDEX_DAYS and None not in window else None
        if row["zweig_ema"] is not None and row["zweig_ema"] > ZWEIG_HIGH:
            recent = [rows[j]["zweig_ema"] for j in range(max(0, k - ZWEIG_DAYS), k)]
            if any(v is not None and v < ZWEIG_LOW for v in recent):
                thrust_on = row["date"]
    last = rows[-1]
    return {"mcclellan": last["mcclellan"], "zweig_ema": last["zweig_ema"], "high_low_index": last["high_low_index"],
            "zweig_thrust_last": thrust_on}


def compute_breadth(series: Mapping[str, tuple[Sequence[int], Sequence[float]]], session_ordinal: int,
                    universe: Iterable[str] | None = None, window: int = WINDOW_SESSIONS,
                    excluded: Mapping[str, str] | None = None,
                    groups: Mapping[str, str] | None = None) -> dict[str, Any] | None:
    """``series`` maps symbol -> (date ordinals, closes), oldest first. ``universe`` limits
    the symbols measured (None = all). ``excluded`` maps symbol -> reason, for disclosure.
    ``groups`` maps symbol -> sector for a per-group breakdown of the latest session."""
    wanted = set(universe) if universe is not None else set(series)
    members = {s: series[s] for s in wanted if s in series}
    missing = sum(1 for s in wanted if s not in series and s not in (excluded or {}))
    stale = {s for s, (dates, _) in members.items() if not len(dates) or dates[-1] != session_ordinal}
    live = {s: v for s, v in members.items() if s not in stale}
    if not live:
        return None

    # The session calendar is the data's own: dates most series share (half-day sessions
    # included, stray provider dates excluded), ending at the completed session.
    counts = Counter(d for dates, _ in live.values() for d in dates[-(window + 1):])
    sessions = sorted(d for d, n in counts.items() if n >= MIN_SESSION_SHARE * len(live) and d <= session_ordinal)[-(window + 1):]
    if len(sessions) < 2:
        return None
    position = {d: k for k, d in enumerate(sessions)}
    n_sessions = len(sessions)
    zero = lambda: [0] * n_sessions  # noqa: E731
    adv, dec, unch, known = zero(), zero(), zero(), zero()
    up4, down4 = zero(), zero()
    above = {p: zero() for p in SMA_PERIODS}
    eligible = {p: zero() for p in SMA_PERIODS}
    new_high, new_low, eligible_hl = zero(), zero(), zero()
    last_k, back_k = n_sessions - 1, n_sessions - 6
    by_group: dict[str, Counter] = {}

    for symbol, (dates, closes) in live.items():
        closes = list(closes)
        group = by_group.setdefault(groups[symbol], Counter()) if groups and groups.get(symbol) else None
        prefix = [0.0]
        for value in closes:
            prefix.append(prefix[-1] + value)
        prior_high, prior_low = _prior_window_extremes(closes, HIGH_LOW_LOOKBACK)
        first = max(0, len(dates) - (n_sessions + 1))
        for i in range(first, len(dates)):
            k = position.get(dates[i])
            if k is None:
                continue
            close = closes[i]
            if i > 0 and k > 0 and dates[i - 1] == sessions[k - 1] and closes[i - 1] > 0:
                change = close / closes[i - 1] - 1.0
                known[k] += 1
                if change > 0:
                    adv[k] += 1
                elif change < 0:
                    dec[k] += 1
                else:
                    unch[k] += 1
                if group is not None and k == last_k:
                    group["known"] += 1
                    group["adv"] += change > 0
                    group["dec"] += change < 0
                if change >= BIG_MOVE:
                    up4[k] += 1
                elif change <= -BIG_MOVE:
                    down4[k] += 1
            for period in SMA_PERIODS:
                if i + 1 >= period:
                    eligible[period][k] += 1
                    is_above = close > (prefix[i + 1] - prefix[i + 1 - period]) / period
                    above[period][k] += is_above
                    if group is not None and period in (50, 200) and k in (last_k, back_k):
                        tag = "" if k == last_k else "_5ago"
                        group[f"elig{period}{tag}"] += 1
                        group[f"above{period}{tag}"] += is_above
            if prior_high[i] is not None:
                eligible_hl[k] += 1
                new_high[k] += close > prior_high[i]
                new_low[k] += close < prior_low[i]
                if group is not None and k == last_k:
                    group["highs"] += close > prior_high[i]
                    group["lows"] += close < prior_low[i]

    rows: list[dict[str, Any]] = []
    ad_line = 0
    for k in range(1, n_sessions):  # session 0 only anchors the first comparison
        ad_line += adv[k] - dec[k]
        rows.append({
            "date": date.fromordinal(sessions[k]).isoformat(),
            "advancers": adv[k], "decliners": dec[k], "unchanged": unch[k], "change_known": known[k],
            "ad_line": ad_line,
            "up_4pct": up4[k], "down_4pct": down4[k],
            **{f"above_sma{p}": above[p][k] for p in SMA_PERIODS},
            **{f"eligible_sma{p}": eligible[p][k] for p in SMA_PERIODS},
            **{f"pct_above_sma{p}": _ratio(above[p][k], eligible[p][k]) for p in SMA_PERIODS},
            # null, not 0, on sessions where no symbol had 252 prior closes yet
            "new_52w_highs": new_high[k] if eligible_hl[k] else None, "new_52w_lows": new_low[k] if eligible_hl[k] else None,
            "eligible_52w": eligible_hl[k],
        })
    indicators = _indicators(rows)

    def rolling_ratio(sessions_back: int) -> float | None:
        recent = rows[-sessions_back:]
        if len(recent) < sessions_back:
            return None
        ups, downs = sum(r["up_4pct"] for r in recent), sum(r["down_4pct"] for r in recent)
        return round(ups / downs, 3) if downs else None

    last = rows[-1]
    latest = {
        **last,
        "advancers_share": _ratio(last["advancers"], last["change_known"]),
        "net_new_highs": None if last["new_52w_highs"] is None else last["new_52w_highs"] - last["new_52w_lows"],
        **indicators,
        "up_down_4pct_ratio_5d": rolling_ratio(5),
        "up_down_4pct_ratio_10d": rolling_ratio(10),
        "ad_line_change_20": (last["ad_line"] - rows[-21]["ad_line"]) if len(rows) > 20 else None,
        "pct_above_sma50_change_5": (round(last["pct_above_sma50"] - rows[-6]["pct_above_sma50"], 4)
                                     if len(rows) > 5 and last["pct_above_sma50"] is not None and rows[-6]["pct_above_sma50"] is not None else None),
    }
    reasons = Counter((excluded or {}).values())
    return {
        "session": date.fromordinal(session_ordinal).isoformat(),
        "method": METHOD,
        "basis": "closing",
        "universe": {
            "requested": len(wanted), "measured": len(live), "stale_excluded": len(stale),
            "no_history": missing, **{f"excluded_{reason}": count for reason, count in sorted(reasons.items())},
            "survivorship": "today's listed membership applied to past sessions",
        },
        "latest": latest,
        "groups": _group_rows(by_group),
        "series": rows,
    }


def _group_rows(by_group: Mapping[str, Counter]) -> list[dict[str, Any]]:
    """Latest-session breadth per sector, strongest participation first."""
    out = []
    for name, c in by_group.items():
        pct50 = _ratio(c["above50"], c["elig50"])
        pct50_ago = _ratio(c["above50_5ago"], c["elig50_5ago"])
        out.append({
            "name": name, "members": c["elig50"] or c["known"], "change_known": c["known"],
            "advancers_share": _ratio(c["adv"], c["known"]),
            "pct_above_sma50": pct50, "eligible_sma50": c["elig50"],
            "pct_above_sma200": _ratio(c["above200"], c["elig200"]), "eligible_sma200": c["elig200"],
            "pct_above_sma50_change_5": None if pct50 is None or pct50_ago is None else round(pct50 - pct50_ago, 4),
            "new_52w_highs": c["highs"], "new_52w_lows": c["lows"],
        })
    out.sort(key=lambda g: (g["pct_above_sma50"] is None, -(g["pct_above_sma50"] or 0.0), g["name"]))
    return out


def breadth_groups(quotes: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    """symbol -> provider sector string, for the per-sector breakdown."""
    return {row["symbol"]: str(row["sector"]) for row in quotes if row.get("sector")}


def breadth_universe(quotes: Iterable[Mapping[str, Any]], min_price: float = 1.0) -> set[str]:
    """Today's US common stocks (provider quote type EQUITY) priced at or above ``min_price``.
    ETFs are left out so one basket is not counted twice next to its own constituents."""
    out = set()
    for row in quotes:
        price = row.get("price")
        if (str(row.get("quote_type") or "").upper() == "EQUITY" and price is not None and float(price) >= min_price
                and not is_derivative_listing(row["symbol"], row.get("name"))):
            out.add(row["symbol"])
    return out
