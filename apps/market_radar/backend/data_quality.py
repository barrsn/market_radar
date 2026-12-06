"""Per-symbol data-quality flags shown next to every result row."""
from __future__ import annotations

from statistics import median

from .market_calendar import TIMEFRAME_SECONDS
from .schemas import Bar, parse_utc

MAX_DAILY_GAP_DAYS = 5  # a long weekend plus a holiday is 4 calendar days


def bar_quality_flags(bars: list[Bar], timeframe: str, lookback: int = 60) -> list[str]:
    flags: set[str] = set()
    recent = bars[-lookback:]
    if len(recent) < 2:
        return ["INSUFFICIENT_HISTORY"]
    step = TIMEFRAME_SECONDS[timeframe]
    stamps = [parse_utc(bar.timestamp) for bar in recent]
    for previous, current in zip(stamps, stamps[1:]):
        gap = (current - previous).total_seconds()
        if timeframe == "1d":
            if gap > MAX_DAILY_GAP_DAYS * 86400:
                flags.add("GAP")
        elif previous.date() == current.date() and gap > 2 * step:
            flags.add("GAP")
    ranges = [bar.high - bar.low for bar in recent]
    typical = median(ranges)
    if typical > 0 and any(value > 8 * typical for value in ranges[-20:]):
        flags.add("OUTLIER")
    if any(bar.volume <= 0 for bar in recent[-5:]):
        flags.add("ZERO_VOLUME")
    # Unadjusted split/reverse split (Yahoo serves these; see close_history.py) or an
    # extreme one-session move: returns spanning it are not comparable.
    from .close_history import has_price_discontinuity
    if timeframe == "1d" and has_price_discontinuity([bar.close for bar in recent], window=len(recent)):
        flags.add("PRICE_DISCONTINUITY")
    if any(bar.high < max(bar.open, bar.close) or bar.low > min(bar.open, bar.close) for bar in recent):
        flags.add("CORRUPT")
    return sorted(flags)
