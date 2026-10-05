from __future__ import annotations

import tempfile
import time
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

from backend.cache import FileCache
from backend.market_calendar import (
    DAILY_FINALIZATION_GRACE_SECONDS, bar_is_partial, calendar_status, data_lag, early_closes,
    expected_latest_bar_end, freshness_state, holidays, is_trading_day, market_session, session_bounds,
)

UTC = timezone.utc


def utc(*args):
    return datetime(*args, tzinfo=UTC)


class HolidayTests(unittest.TestCase):
    def test_2026_nyse_holidays(self):
        expected = {date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3), date(2026, 5, 25),
                    date(2026, 6, 19), date(2026, 7, 3), date(2026, 9, 7), date(2026, 11, 26), date(2026, 12, 25)}
        self.assertEqual(set(holidays(2026)), expected)

    def test_observance_rules(self):
        self.assertIn(date(2027, 3, 26), holidays(2027))      # Good Friday
        self.assertIn(date(2027, 6, 18), holidays(2027))      # Juneteenth on Saturday -> Friday
        self.assertIn(date(2027, 12, 24), holidays(2027))     # Christmas on Saturday -> Friday
        self.assertNotIn(date(2027, 12, 31), holidays(2027))  # Saturday New Year is not observed
        self.assertNotIn(date(2022, 1, 1), holidays(2022))

    def test_early_closes(self):
        self.assertEqual(early_closes(2026), frozenset({date(2026, 11, 27), date(2026, 12, 24)}))
        self.assertIn(date(2025, 7, 3), early_closes(2025))
        self.assertEqual(session_bounds(date(2026, 11, 27))[1], utc(2026, 11, 27, 18, 0))

    def test_sessions_and_dst(self):
        self.assertFalse(is_trading_day(date(2026, 9, 7)))
        self.assertEqual(session_bounds(date(2026, 9, 16)), (utc(2026, 9, 16, 13, 30), utc(2026, 9, 16, 20, 0)))
        self.assertEqual(session_bounds(date(2026, 1, 15)), (utc(2026, 1, 15, 14, 30), utc(2026, 1, 15, 21, 0)))
        self.assertEqual(market_session(utc(2026, 9, 7, 15, 0)), "closed")
        self.assertEqual(market_session(utc(2026, 9, 16, 15, 0)), "regular")
        self.assertEqual(market_session(utc(2026, 9, 16, 21, 0)), "after_hours")


class BarCompletionTests(unittest.TestCase):
    def test_daily_bar_completes_at_the_close(self):
        open_stamp = utc(2026, 9, 16, 13, 30)
        self.assertTrue(bar_is_partial(open_stamp, "1d", utc(2026, 9, 16, 19, 59)))
        self.assertFalse(bar_is_partial(open_stamp, "1d", utc(2026, 9, 16, 20, 0)))
        self.assertFalse(bar_is_partial(utc(2026, 9, 16, 0, 0), "1d", utc(2026, 9, 16, 20, 1)))
        self.assertTrue(bar_is_partial(utc(2026, 11, 27, 14, 30), "1d", utc(2026, 11, 27, 17, 59)))
        self.assertFalse(bar_is_partial(utc(2026, 11, 27, 14, 30), "1d", utc(2026, 11, 27, 18, 0)))

    def test_last_intraday_bar_ends_at_the_close(self):
        self.assertFalse(bar_is_partial(utc(2026, 9, 16, 19, 30), "1h", utc(2026, 9, 16, 20, 0)))
        self.assertTrue(bar_is_partial(utc(2026, 9, 16, 19, 30), "1h", utc(2026, 9, 16, 19, 59)))
        self.assertTrue(bar_is_partial(utc(2026, 9, 16, 19, 55), "5m", utc(2026, 9, 16, 19, 59)))

    def test_off_session_bars_keep_their_length(self):
        self.assertTrue(bar_is_partial(utc(2026, 1, 1, 0, 0), "1h", utc(2026, 1, 1, 0, 59)))
        self.assertFalse(bar_is_partial(utc(2026, 1, 1, 0, 0), "1h", utc(2026, 1, 1, 1, 0)))


class LagTests(unittest.TestCase):
    def test_complete_feed_is_not_stale_over_weekend_or_holiday(self):
        friday = utc(2026, 9, 4, 13, 30)  # Labor Day Monday follows
        self.assertEqual(data_lag(friday, "1d", utc(2026, 9, 8, 13, 0))["bars_behind"], 0)
        last_5m = utc(2026, 9, 4, 19, 55)
        self.assertEqual(data_lag(last_5m, "5m", utc(2026, 9, 8, 13, 0))["bars_behind"], 0)

    def test_missing_daily_session_counts(self):
        tuesday = utc(2026, 9, 15, 13, 30)
        self.assertEqual(data_lag(tuesday, "1d", utc(2026, 9, 16, 15, 0))["bars_behind"], 0)
        self.assertEqual(data_lag(tuesday, "1d", utc(2026, 9, 16, 20, 30))["bars_behind"], 1)
        self.assertEqual(data_lag(tuesday, "1d", utc(2026, 9, 18, 20, 30))["bars_behind"], 3)

    def test_intraday_lag_in_session(self):
        now = utc(2026, 9, 16, 15, 2)
        self.assertEqual(expected_latest_bar_end("5m", now), utc(2026, 9, 16, 15, 0))
        self.assertEqual(data_lag(utc(2026, 9, 16, 14, 55), "5m", now)["bars_behind"], 0)
        self.assertEqual(data_lag(utc(2026, 9, 16, 14, 35), "5m", now)["bars_behind"], 4)
        self.assertEqual(expected_latest_bar_end("5m", utc(2026, 9, 16, 13, 31)), utc(2026, 9, 15, 20, 0))

    def test_calendar_status(self):
        status = calendar_status(utc(2026, 9, 7, 15, 0))
        self.assertEqual((status["holiday"], status["trading_day"], status["next_event"]), ("Labor Day", False, "open"))
        self.assertEqual(status["next_event_at"], utc(2026, 9, 8, 13, 30))
        self.assertEqual(calendar_status(utc(2026, 9, 16, 15, 0))["next_event_at"], utc(2026, 9, 16, 20, 0))


class FreshnessStateTests(unittest.TestCase):
    """P0: the daily-vs-5m "freshness" symptom was never a cache bug -- the chart API's
    `freshness` field was a hardcoded per-provider label string, never a computed state.
    `freshness_state()` is the fix: a real state derived from the SAME `data_lag()` the
    scanner already trusts. These tests prove the exact scenario that looked like a bug:
    a 1D bar correctly showing yesterday's close during today's regular session must be
    CURRENT (or CURRENT_WITH_PARTIAL), never indistinguishable from real staleness.
    """

    def test_daily_bar_showing_yesterdays_close_mid_session_is_current_not_stale(self):
        # 2026-09-16 is a Wednesday trading day (see test_sessions_and_dst); 2026-09-15 is
        # the prior trading day. At 15:30 UTC (11:30 ET) on the 16th, the last COMPLETED
        # daily bar is legitimately the 15th's close -- that is correct, not stale.
        yesterday_open = utc(2026, 9, 15, 13, 30)
        mid_session = utc(2026, 9, 16, 15, 30)
        result = freshness_state(yesterday_open, "1d", mid_session, has_partial_bar=False)
        self.assertEqual(result["state"], "CURRENT")
        self.assertEqual(result["bars_behind"], 0)

    def test_daily_bar_with_a_tracked_partial_today_is_current_with_partial(self):
        yesterday_open = utc(2026, 9, 15, 13, 30)
        mid_session = utc(2026, 9, 16, 15, 30)
        result = freshness_state(yesterday_open, "1d", mid_session, has_partial_bar=True)
        self.assertEqual(result["state"], "CURRENT_WITH_PARTIAL")
        self.assertEqual(result["bars_behind"], 0)

    def test_5m_forming_bar_present_is_current_with_partial(self):
        now = utc(2026, 9, 16, 15, 2)
        last_closed_5m = utc(2026, 9, 16, 14, 55)  # matches expected_latest_bar_end("5m", now)
        result = freshness_state(last_closed_5m, "5m", now, has_partial_bar=True)
        self.assertEqual(result["state"], "CURRENT_WITH_PARTIAL")

    def test_5m_a_few_bars_behind_in_session_is_stale(self):
        now = utc(2026, 9, 16, 15, 2)
        result = freshness_state(utc(2026, 9, 16, 14, 35), "5m", now, has_partial_bar=False)
        self.assertEqual(result["bars_behind"], 4)
        self.assertEqual(result["state"], "STALE")

    def test_one_bar_behind_is_partly_stale_not_fully_stale(self):
        now = utc(2026, 9, 16, 15, 2)
        result = freshness_state(utc(2026, 9, 16, 14, 50), "5m", now, has_partial_bar=False)
        self.assertEqual(result["bars_behind"], 1)
        self.assertEqual(result["state"], "PARTLY_STALE")

    def test_daily_bar_missing_right_after_close_is_partly_stale_within_grace_period(self):
        close = utc(2026, 9, 16, 20, 0)
        yesterday_open = utc(2026, 9, 15, 13, 30)
        just_after_close = close + __import__("datetime").timedelta(seconds=300)
        result = freshness_state(yesterday_open, "1d", just_after_close, has_partial_bar=False)
        self.assertEqual(result["state"], "PARTLY_STALE")
        self.assertIn("grace period", result["reason"])

    def test_daily_bar_missing_past_grace_period_is_provider_delayed(self):
        close = utc(2026, 9, 16, 20, 0)
        yesterday_open = utc(2026, 9, 15, 13, 30)
        long_after_close = close + __import__("datetime").timedelta(seconds=DAILY_FINALIZATION_GRACE_SECONDS + 600)
        result = freshness_state(yesterday_open, "1d", long_after_close, has_partial_bar=False)
        self.assertEqual(result["state"], "PROVIDER_DELAYED")

    def test_weekend_fully_caught_up_is_session_closed_not_stale(self):
        last_friday_open = utc(2026, 9, 4, 13, 30)  # 2026-09-04 is a Friday
        sunday = utc(2026, 9, 6, 15, 0)
        result = freshness_state(last_friday_open, "1d", sunday, has_partial_bar=False)
        self.assertEqual(result["state"], "SESSION_CLOSED")
        self.assertEqual(result["bars_behind"], 0)

    def test_no_data_is_distinct_from_stale(self):
        result = freshness_state(None, "1d", utc(2026, 9, 16, 15, 30))
        self.assertEqual(result["state"], "NO_DATA")
        self.assertIsNone(result["bars_behind"])

    def test_unsupported_timeframe_does_not_raise(self):
        result = freshness_state(utc(2026, 9, 16, 13, 30), "3d", utc(2026, 9, 16, 15, 30))
        self.assertEqual(result["state"], "UNSUPPORTED")

    def test_every_state_is_a_declared_state(self):
        from backend.market_calendar import FRESHNESS_STATES
        scenarios = [
            (utc(2026, 9, 15, 13, 30), "1d", utc(2026, 9, 16, 15, 30), False),
            (None, "1d", utc(2026, 9, 16, 15, 30), False),
            (utc(2026, 9, 16, 14, 35), "5m", utc(2026, 9, 16, 15, 2), False),
            (utc(2026, 9, 4, 13, 30), "1d", utc(2026, 9, 6, 15, 0), False),
        ]
        for latest, timeframe, now, partial in scenarios:
            with self.subTest(latest=latest, timeframe=timeframe):
                self.assertIn(freshness_state(latest, timeframe, now, has_partial_bar=partial)["state"], FRESHNESS_STATES)


class CacheTests(unittest.TestCase):
    def test_max_age_and_prune(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = FileCache(Path(tmp), 300)
            cache.set("a", [1])
            cache.set("b", [2])
            self.assertEqual(cache.get("a", max_age=10), [1])
            old = time.time() - 10_000
            import os
            os.utime(cache._path("a"), (old, old))
            self.assertIsNone(cache.get("a", max_age=10))
            self.assertEqual(cache.get("a", max_age=20_000), [1])
            self.assertEqual(cache.prune(max_age_seconds=5_000), 1)
            self.assertEqual(cache.stats()["entries"], 1)
            cache.set("c", [3])
            self.assertEqual(cache.prune(max_age_seconds=5_000, max_files=1), 1)


class IntradayLagAcrossSessionsTests(unittest.TestCase):
    """data_lag used wall-clock arithmetic for intraday gaps, so overnight and weekend
    hours counted as bars: a 5m feed one bar behind at the open came out hundreds of bars
    behind, went STALE, and was dropped by the scanner's staleness gate for the first
    minutes of every session."""

    def test_an_overnight_gap_counts_only_the_missing_bars_of_the_new_session(self):
        # Thu 15:55 ET bar (ends 16:00); now Fri 09:41 ET -> 09:30-09:35 and 09:35-09:40 missing.
        self.assertEqual(data_lag(utc(2024, 2, 8, 20, 55), "5m", utc(2024, 2, 9, 14, 41))["bars_behind"], 2)

    def test_a_weekend_gap_counts_no_weekend_bars(self):
        self.assertEqual(data_lag(utc(2024, 2, 9, 20, 0), "1h", utc(2024, 2, 12, 15, 35))["bars_behind"], 1)
        self.assertEqual(data_lag(utc(2024, 2, 9, 20, 55), "5m", utc(2024, 2, 12, 14, 41))["bars_behind"], 2)

    def test_a_holiday_contributes_no_bars(self):
        # Presidents Day 2024-02-19 is closed: Fri 15:00 ET 1h bar, now Tue 10:35 ET -> 1.
        self.assertEqual(data_lag(utc(2024, 2, 16, 20, 0), "1h", utc(2024, 2, 20, 15, 35))["bars_behind"], 1)

    def test_a_whole_missed_session_counts_its_bars_including_the_short_last_one(self):
        # Wed 15:00 ET bar (ends 16:00); now Fri 12:05 ET: all of Thu (7 one-hour bars, the
        # last 15:30-16:00) plus Fri 10:30 and 11:30.
        self.assertEqual(data_lag(utc(2024, 2, 7, 20, 0), "1h", utc(2024, 2, 9, 17, 5))["bars_behind"], 9)

    def test_an_early_close_has_no_bars_after_it(self):
        # 2024-11-29 closes at 13:00 ET; the 12:45 15m bar is the session's last.
        self.assertEqual(data_lag(utc(2024, 11, 29, 17, 45), "15m", utc(2024, 11, 29, 18, 30))["bars_behind"], 0)

    def test_same_session_lag_is_unchanged(self):
        self.assertEqual(data_lag(utc(2024, 2, 12, 15, 0), "5m", utc(2024, 2, 12, 15, 21))["bars_behind"], 3)
        self.assertEqual(data_lag(utc(2024, 2, 12, 15, 0), "15m", utc(2024, 2, 12, 15, 20))["bars_behind"], 0)

    def test_one_bar_behind_after_a_weekend_is_not_reported_stale(self):
        state = freshness_state(utc(2024, 2, 9, 20, 0), "1h", utc(2024, 2, 12, 15, 35))
        self.assertEqual(state["state"], "PARTLY_STALE")
        self.assertEqual(state["bars_behind"], 1)


if __name__ == "__main__":
    unittest.main()
