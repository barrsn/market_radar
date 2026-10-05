"""US equity (NYSE) session calendar, rule-based.

Covers weekends, the regular NYSE full-day holidays (with weekend observance)
and the standard 13:00 early closes. Unscheduled closures (national mourning,
weather) are not known in advance and are not modelled.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
UTC = timezone.utc

TIMEFRAME_SECONDS = {"5m": 300, "15m": 900, "1h": 3600, "1d": 86400}
REGULAR_OPEN = time(9, 30)
REGULAR_CLOSE = time(16, 0)
EARLY_CLOSE = time(13, 0)
CALENDAR_QUALITY = "rule_based_nyse_holidays_and_early_closes"


def _easter(year: int) -> date:
    """Anonymous Gregorian computus."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return date(year, month, day + 1)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def _last_weekday(year: int, month: int, weekday: int) -> date:
    last = (date(year, month + 1, 1) if month < 12 else date(year + 1, 1, 1)) - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def _observed(day: date) -> date:
    if day.weekday() == 5:
        return day - timedelta(days=1)
    if day.weekday() == 6:
        return day + timedelta(days=1)
    return day


@lru_cache(maxsize=64)
def holidays(year: int) -> dict[date, str]:
    out = {
        _nth_weekday(year, 1, 0, 3): "Martin Luther King Jr. Day",
        _nth_weekday(year, 2, 0, 3): "Washington's Birthday",
        _easter(year) - timedelta(days=2): "Good Friday",
        _last_weekday(year, 5, 0): "Memorial Day",
        _observed(date(year, 7, 4)): "Independence Day",
        _nth_weekday(year, 9, 0, 1): "Labor Day",
        _nth_weekday(year, 11, 3, 4): "Thanksgiving Day",
        _observed(date(year, 12, 25)): "Christmas Day",
    }
    new_year = date(year, 1, 1)
    if new_year.weekday() != 5:  # NYSE does not observe a Saturday New Year on the prior Friday
        out[_observed(new_year)] = "New Year's Day"
    if year >= 2022:
        out[_observed(date(year, 6, 19))] = "Juneteenth"
    return out


@lru_cache(maxsize=64)
def early_closes(year: int) -> frozenset[date]:
    out = set()
    july3 = date(year, 7, 3)
    if july3.weekday() < 5 and date(year, 7, 4).weekday() not in (5, 6):
        out.add(july3)
    out.add(_nth_weekday(year, 11, 3, 4) + timedelta(days=1))
    eve = date(year, 12, 24)
    if eve.weekday() < 5:
        out.add(eve)
    return frozenset(day for day in out if is_trading_day(day))


def holiday_name(day: date) -> str | None:
    return holidays(day.year).get(day)


def is_trading_day(day: date) -> bool:
    return day.weekday() < 5 and day not in holidays(day.year)


def session_bounds(day: date) -> tuple[datetime, datetime] | None:
    if not is_trading_day(day):
        return None
    close = EARLY_CLOSE if day in early_closes(day.year) else REGULAR_CLOSE
    return datetime.combine(day, REGULAR_OPEN, NY).astimezone(UTC), datetime.combine(day, close, NY).astimezone(UTC)


def previous_trading_day(day: date) -> date:
    day -= timedelta(days=1)
    while not is_trading_day(day):
        day -= timedelta(days=1)
    return day


def next_trading_day(day: date) -> date:
    day += timedelta(days=1)
    while not is_trading_day(day):
        day += timedelta(days=1)
    return day


def market_session(now_utc: datetime) -> str:
    local = now_utc.astimezone(NY)
    bounds = session_bounds(local.date())
    if bounds is None:
        return "closed"
    open_, close = bounds
    if now_utc < open_:
        return "pre_market" if local.time() >= time(4, 0) else "closed"
    if now_utc < close:
        return "regular"
    return "after_hours" if local.time() < time(20, 0) else "closed"


def daily_bar_date(timestamp_utc: datetime) -> date:
    """Trading date a daily bar belongs to.

    Providers stamp daily bars at the open (Yahoo, 13:30/14:30 UTC) or at
    midnight UTC (most files); midnight UTC would otherwise map to the
    previous New York date.
    """
    if timestamp_utc.astimezone(UTC).time() == time(0, 0):
        return timestamp_utc.astimezone(UTC).date()
    return timestamp_utc.astimezone(NY).date()


def bar_end(timestamp_utc: datetime, timeframe: str) -> datetime:
    """Instant at which the bar that starts at ``timestamp_utc`` is complete."""
    if timeframe == "1d":
        bounds = session_bounds(daily_bar_date(timestamp_utc))
        return bounds[1] if bounds else timestamp_utc + timedelta(days=1)
    end = timestamp_utc + timedelta(seconds=TIMEFRAME_SECONDS[timeframe])
    bounds = session_bounds(timestamp_utc.astimezone(NY).date())
    if bounds and bounds[0] <= timestamp_utc < bounds[1]:
        end = min(end, bounds[1])  # the last bar of a session ends at the close, e.g. 15:30-16:00 for 1h
    return end


def bar_is_partial(timestamp_utc: datetime, timeframe: str, as_of_utc: datetime) -> bool:
    return bar_end(timestamp_utc, timeframe) > as_of_utc


def last_completed_session_close(now_utc: datetime) -> datetime:
    day = now_utc.astimezone(NY).date()
    bounds = session_bounds(day)
    if bounds and now_utc >= bounds[1]:
        return bounds[1]
    return session_bounds(previous_trading_day(day))[1]


def expected_latest_bar_end(timeframe: str, now_utc: datetime) -> datetime:
    """End of the most recent bar that a complete feed should already contain."""
    if timeframe == "1d":
        return last_completed_session_close(now_utc)
    bounds = session_bounds(now_utc.astimezone(NY).date())
    if bounds and bounds[0] < now_utc < bounds[1]:
        step = TIMEFRAME_SECONDS[timeframe]
        elapsed = int((now_utc - bounds[0]).total_seconds()) // step * step
        return bounds[0] + timedelta(seconds=elapsed) if elapsed else last_completed_session_close(now_utc)
    return last_completed_session_close(now_utc)


def sessions_between(start_utc: datetime, end_utc: datetime) -> int:
    """Number of session closes in (start, end]."""
    if end_utc <= start_utc:
        return 0
    count = 0
    day = start_utc.astimezone(NY).date()
    last = end_utc.astimezone(NY).date()
    while day <= last:
        bounds = session_bounds(day)
        if bounds and start_utc < bounds[1] <= end_utc:
            count += 1
        day += timedelta(days=1)
    return count


def intraday_bars_between(start_utc: datetime, end_utc: datetime, timeframe: str) -> int:
    """Number of `timeframe` bars that END in (start, end], counting only bars inside
    trading sessions. The last bar of a session ends at the close (early closes included)
    and holidays contribute nothing.

    Wall-clock arithmetic -- (end - start) / bar length -- counts overnight and weekend
    hours as if they were tradable bars: a 5m feed one bar behind at 09:41 ET came out
    212 bars behind, which marked every intraday symbol STALE, and made the scanner drop
    it, for the first minutes of every session until the provider delivered the day's
    opening bars."""
    if end_utc <= start_utc:
        return 0
    step = timedelta(seconds=TIMEFRAME_SECONDS[timeframe])
    count = 0
    day = start_utc.astimezone(NY).date()
    last_day = end_utc.astimezone(NY).date()
    while day <= last_day:
        bounds = session_bounds(day)
        if bounds and bounds[1] > start_utc and bounds[0] < end_utc:
            open_, close = bounds
            bar_end_at = open_ + step
            while True:
                bar_end_at = min(bar_end_at, close)
                if start_utc < bar_end_at <= end_utc:
                    count += 1
                if bar_end_at >= close or bar_end_at >= end_utc:
                    break
                bar_end_at += step
        day += timedelta(days=1)
    return count


def data_lag(latest_bar_start: datetime, timeframe: str, now_utc: datetime) -> dict:
    """How far a feed's last completed bar trails what the calendar says should exist."""
    have = bar_end(latest_bar_start, timeframe)
    expected = expected_latest_bar_end(timeframe, now_utc)
    if have >= expected:
        return {"bars_behind": 0, "sessions_behind": 0, "expected_bar_end": expected, "latest_bar_end": have}
    sessions = sessions_between(have, expected)
    if timeframe == "1d":
        bars = sessions
    else:
        # `expected` is itself a bar end after `have`, so this is at least 1.
        bars = intraday_bars_between(have, expected, timeframe)
    return {"bars_behind": bars, "sessions_behind": sessions, "expected_bar_end": expected, "latest_bar_end": have}


def calendar_status(now_utc: datetime) -> dict:
    day = now_utc.astimezone(NY).date()
    bounds = session_bounds(day)
    session = market_session(now_utc)
    if bounds and now_utc < bounds[0]:
        next_event, next_at = "open", bounds[0]
    elif bounds and now_utc < bounds[1]:
        next_event, next_at = "close", bounds[1]
    else:
        next_event, next_at = "open", session_bounds(next_trading_day(day))[0]
    return {
        "market_session": session,
        "trading_day": bounds is not None,
        "holiday": holiday_name(day),
        "early_close": bool(bounds) and day in early_closes(day.year),
        "next_event": next_event,
        "next_event_at": next_at,
        "last_completed_close": last_completed_session_close(now_utc),
        "calendar_quality": CALENDAR_QUALITY,
    }


def freshness_seconds(timestamp_utc: datetime, as_of_utc: datetime) -> float:
    return max(0.0, (as_of_utc - timestamp_utc).total_seconds())


FRESHNESS_STATES = (
    "CURRENT", "CURRENT_WITH_PARTIAL", "PARTLY_STALE", "STALE", "NO_DATA",
    "PROVIDER_DELAYED", "SESSION_CLOSED", "UNSUPPORTED", "ERROR",
)
# `data_lag()` already tells the scanner (backend/scanner.py) how many bars a feed
# trails the calendar's expectation, and the scanner already excludes symbols whose
# lag exceeds `stale_bars_tolerance` (from configs/app.json). This is the SAME rule,
# reused, not duplicated -- 1 bar behind is normal right at a boundary (a provider
# hasn't posted the just-closed bar yet); more than that is a real gap. This module
# doesn't read the scanner's runtime config, because freshness display must be
# computable by any caller (chart, status, UI), not only inside a live scan.
DEFAULT_TOLERANCE_BARS = 1
# Providers commonly take a few minutes to finalize/post the daily bar after the
# close. This is a documented, chosen constant -- not a claim about any specific
# provider's actual SLA -- distinguishing "still finalizing" (PARTLY_STALE) from a
# real gap (PROVIDER_DELAYED) for exactly one missing daily bar right after a close.
DAILY_FINALIZATION_GRACE_SECONDS = 20 * 60


def freshness_state(latest_bar_start_utc: datetime | None, timeframe: str, now_utc: datetime,
                     has_partial_bar: bool = False, tolerance_bars: int = DEFAULT_TOLERANCE_BARS) -> dict:
    """The single computed freshness STATE + reason for one series, reusing `data_lag()`
    -- never a hardcoded per-provider label (see the fix to
    backend/live_data.py::LiveService.chart, which previously returned a static string
    like "live_delayed_up_to_15m" regardless of the timeframe or actual bar age). This
    is what makes "1D shows yesterday's close during today's regular session" legible
    as CURRENT_WITH_PARTIAL instead of looking indistinguishable from real staleness.

    `latest_bar_start_utc` is the START timestamp of the latest bar a caller actually
    has (the same convention `bar_end()`/`data_lag()` use). `has_partial_bar` tells
    this function whether a forming/partial bar for the CURRENT period is present
    alongside that latest completed bar -- callers that don't track a partial bar
    (e.g. a scan's completed-bars-only history) should pass `False`.
    """
    if timeframe not in TIMEFRAME_SECONDS:
        return {"state": "UNSUPPORTED", "reason": f"unknown timeframe {timeframe!r}",
                "bars_behind": None, "sessions_behind": None, "expected_bar_end": None, "latest_bar_end": None}
    if latest_bar_start_utc is None:
        return {"state": "NO_DATA", "reason": "no bar received from any provider",
                "bars_behind": None, "sessions_behind": None,
                "expected_bar_end": expected_latest_bar_end(timeframe, now_utc), "latest_bar_end": None}
    lag = data_lag(latest_bar_start_utc, timeframe, now_utc)
    bars_behind = lag["bars_behind"]
    session = market_session(now_utc)

    if bars_behind == 0:
        if has_partial_bar and session in ("regular", "pre_market", "after_hours"):
            return {"state": "CURRENT_WITH_PARTIAL",
                     "reason": "last completed bar matches the calendar's expected latest closed bar; "
                               "a partial/forming bar for the active session is also present", **lag}
        if session == "closed":
            return {"state": "SESSION_CLOSED",
                     "reason": "market is closed; the last completed bar is fully current for the closed state", **lag}
        return {"state": "CURRENT",
                 "reason": "last completed bar matches the calendar's expected latest closed bar", **lag}

    if timeframe == "1d" and bars_behind == 1:
        # Exactly one session behind: either the provider hasn't finalized today's
        # daily bar yet (normal, within the grace period) or it genuinely never
        # arrived (a real gap, past the grace period).
        seconds_since_expected = (now_utc - lag["expected_bar_end"]).total_seconds()
        if 0 <= seconds_since_expected <= DAILY_FINALIZATION_GRACE_SECONDS:
            return {"state": "PARTLY_STALE",
                     "reason": f"today's session closed {int(seconds_since_expected)}s ago; provider "
                               f"finalization grace period ({DAILY_FINALIZATION_GRACE_SECONDS}s) not yet elapsed", **lag}
        return {"state": "PROVIDER_DELAYED",
                 "reason": f"today's daily bar has been missing for {int(seconds_since_expected)}s, past "
                           f"the {DAILY_FINALIZATION_GRACE_SECONDS}s finalization grace period", **lag}

    if bars_behind <= tolerance_bars:
        return {"state": "PARTLY_STALE",
                 "reason": f"{bars_behind} bar(s) behind the calendar's expected latest closed bar (within tolerance {tolerance_bars})", **lag}
    return {"state": "STALE",
             "reason": f"{bars_behind} bar(s) behind the calendar's expected latest closed bar (tolerance {tolerance_bars})", **lag}
