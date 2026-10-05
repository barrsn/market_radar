from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from backend.data_quality import bar_quality_flags
from backend.live_data import LiveDataError, NasdaqSnapshot, parse_live_chart
from backend.market_data import YahooProvider
from backend.cache import FileCache
from backend.schemas import Bar, iso_utc
from backend.server import AppContext
from backend.setups import SETUPS
from backend.signals import parse_setup_ids, signal_markers

ROOT = Path(__file__).resolve().parents[1]
UTC = timezone.utc


def chart_payload(epochs, closes, volumes=None, meta=None):
    volumes = volumes or [1000] * len(epochs)
    return {"chart": {"result": [{
        "meta": meta or {"regularMarketPrice": closes[-1], "regularMarketTime": epochs[-1]},
        "timestamp": epochs,
        "indicators": {"quote": [{"open": closes, "high": [None if c is None else c + 1 for c in closes], "low": [None if c is None else c - 1 for c in closes], "close": closes, "volume": volumes}]},
    }]}}


class LiveChartParsingTests(unittest.TestCase):
    def test_forming_bar_is_kept_and_flagged(self):
        now = datetime(2026, 9, 16, 19, 7, tzinfo=UTC)
        start = int(datetime(2026, 9, 16, 18, 55, tzinfo=UTC).timestamp())
        parsed = parse_live_chart(chart_payload([start, start + 300, start + 600], [10.0, 11.0, 12.0]), "5m", now)
        self.assertEqual([bar.is_partial_bar for bar in parsed["bars"]], [False, False, True])
        self.assertEqual(parsed["last_price"], 12.0)

    def test_off_grid_tick_merges_into_forming_bar(self):
        now = datetime(2026, 9, 16, 19, 9, tzinfo=UTC)
        start = int(datetime(2026, 9, 16, 18, 55, tzinfo=UTC).timestamp())
        payload = chart_payload([start, start + 300, start + 600, start + 772], [10.0, 11.0, 12.0, 14.0], [5, 5, 5, 0])
        bars = parse_live_chart(payload, "5m", now)["bars"]
        self.assertEqual(len(bars), 3)
        self.assertEqual((bars[-1].close, bars[-1].high, bars[-1].volume), (14.0, 15.0, 5.0))

    def test_closing_print_folds_into_last_session_bar(self):
        now = datetime(2026, 9, 16, 23, 0, tzinfo=UTC)
        start = int(datetime(2026, 9, 16, 19, 50, tzinfo=UTC).timestamp())
        payload = chart_payload([start, start + 300, start + 600], [10.0, 11.0, 12.5], [5, 5, 0])
        bars = parse_live_chart(payload, "5m", now)["bars"]
        self.assertEqual([bar.timestamp for bar in bars], ["2026-09-16T19:50:00Z", "2026-09-16T19:55:00Z"])
        self.assertEqual(bars[-1].close, 12.5)
        self.assertFalse(bars[-1].is_partial_bar)

    def test_future_and_null_rows_are_dropped(self):
        now = datetime(2026, 9, 16, 19, 0, tzinfo=UTC)
        start = int(datetime(2026, 9, 15, 13, 30, tzinfo=UTC).timestamp())
        payload = chart_payload([start, start + 86400, start + 2 * 86400], [10.0, None, 12.0])
        bars = parse_live_chart(payload, "1d", now)["bars"]
        self.assertEqual([bar.close for bar in bars], [10.0])

    def test_invalid_payload_raises(self):
        with self.assertRaises(LiveDataError):
            parse_live_chart({"chart": {"result": []}}, "1d", datetime.now(UTC))

    def test_null_close_on_the_most_recent_completed_daily_bar_is_not_silently_dropped(self):
        # Reproduces a real, observed Yahoo v8 chart quirk (confirmed against the live
        # endpoint): the most recent daily bar can carry open/high/low/volume but a
        # null close for hours after the session actually closed. The old behavior
        # dropped the entire bar whenever ANY of open/high/low/close was null, making
        # the whole trading day vanish from the 1D chart -- this was the actual root
        # cause of "1D looks a day behind 5m" (see backend/live_data.py::
        # parse_live_chart's docstring for the full story).
        yesterday_epoch = int(datetime(2026, 9, 15, 13, 30, tzinfo=UTC).timestamp())
        today_epoch = int(datetime(2026, 9, 16, 13, 30, tzinfo=UTC).timestamp())
        payload = {"chart": {"result": [{
            "meta": {"regularMarketPrice": 334.76, "regularMarketTime": today_epoch},
            "timestamp": [yesterday_epoch, today_epoch],
            "indicators": {"quote": [{
                "open": [330.0, 334.755], "high": [332.0, 338.34], "low": [329.0, 330.19],
                "close": [331.34, None], "volume": [31748200, 36423997],
            }]},
        }]}}
        # Well after the session's 20:00 UTC close, not during it.
        now = datetime(2026, 9, 17, 1, 0, tzinfo=UTC)
        parsed = parse_live_chart(payload, "1d", now)
        self.assertEqual(len(parsed["bars"]), 2, "the most recent trading day must not disappear")
        latest = parsed["bars"][-1]
        self.assertEqual(latest.timestamp, "2026-09-16T13:30:00Z")
        self.assertEqual(latest.close, 334.76)  # stood in from meta.regularMarketPrice
        self.assertTrue(latest.is_partial_bar)  # never presented as a normal finalized close
        self.assertEqual(parsed["provisional_close_bars"], ["2026-09-16T13:30:00Z"])

    def test_null_close_with_no_live_price_either_is_genuinely_dropped(self):
        epoch = int(datetime(2026, 9, 16, 13, 30, tzinfo=UTC).timestamp())
        payload = {"chart": {"result": [{
            "meta": {},
            "timestamp": [epoch],
            "indicators": {"quote": [{"open": [330.0], "high": [332.0], "low": [329.0], "close": [None], "volume": [1000]}]},
        }]}}
        parsed = parse_live_chart(payload, "1d", datetime(2026, 9, 17, 1, 0, tzinfo=UTC))
        self.assertEqual(parsed["bars"], [])
        self.assertEqual(parsed["provisional_close_bars"], [])


class QuoteFallbackTests(unittest.TestCase):
    def test_nasdaq_rows_are_normalized(self):
        snapshot = NasdaqSnapshot()
        payload = {"data": {"rows": [
            {"symbol": "BRK/B", "lastsale": "$512.10", "pctchange": "-1.25%", "volume": "3,100,000", "marketCap": "1100000000000.00", "sector": "Finance", "industry": "Insurance"},
            {"symbol": "BAD", "lastsale": "NA"},
        ]}}
        with mock.patch("backend.live_data.urlopen") as opener:
            opener.return_value.__enter__.return_value.read.return_value = __import__("json").dumps(payload).encode()
            rows = snapshot.rows()
        self.assertEqual(set(rows), {"BRK.B"})
        self.assertAlmostEqual(rows["BRK.B"]["change_percent"], -0.0125)
        self.assertEqual(rows["BRK.B"]["sector"], "Finance")
        self.assertEqual(rows["BRK.B"]["quote_source"], "nasdaq_screener_delayed")
        # Regression: the Nasdaq screener feed supplies neither a trailing average-volume
        # figure nor a classified security type -- both must stay genuinely absent, never
        # fabricated as avg_volume=0.0 / quote_type="EQUITY" (a prior bug: those defaults
        # made every row here look like a verified, zero-volume, confirmed-equity symbol).
        self.assertIsNone(rows["BRK.B"]["avg_volume"])
        self.assertIsNone(rows["BRK.B"]["quote_type"])

    def test_a_row_without_a_market_cap_reports_none_not_a_zero_capitalisation(self):
        # Same "missing is not zero" rule as avg_volume/quote_type above. Verified live
        # against Yahoo: ETFs (SPY, XLK) genuinely carry no marketCap, and a fabricated
        # 0.0 makes them look like real zero-capitalisation companies to cap weighting.
        snapshot = NasdaqSnapshot()
        payload = {"data": {"rows": [
            {"symbol": "NOCAP", "lastsale": "$10.00", "pctchange": "1.00%", "volume": "1,000"},
        ]}}
        with mock.patch("backend.live_data.urlopen") as opener:
            opener.return_value.__enter__.return_value.read.return_value = __import__("json").dumps(payload).encode()
            rows = snapshot.rows()
        self.assertIsNone(rows["NOCAP"]["market_cap"])

    def test_yahoo_quote_refusal_falls_back_to_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            provider = YahooProvider(FileCache(Path(tmp), 60))
            provider.session = mock.Mock()
            provider.session.get_json.side_effect = LiveDataError("yahoo_http_401")
            provider.snapshot = mock.Mock()
            provider.snapshot.rows.return_value = {"AAPL": {"symbol": "AAPL", "price": 1.0, "quote_source": "nasdaq_screener_delayed"}}
            rows, failures = provider.fetch_quotes(["AAPL", "ZZZZ"])
        self.assertEqual([row["symbol"] for row in rows], ["AAPL"])
        self.assertEqual(failures, [{"symbol": "ZZZZ", "code": "quote_missing", "message": "Not in Nasdaq snapshot"}])

    def test_both_sources_down_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            provider = YahooProvider(FileCache(Path(tmp), 60))
            provider.session = mock.Mock()
            provider.session.get_json.side_effect = LiveDataError("yahoo_http_401")
            provider.snapshot = mock.Mock()
            provider.snapshot.rows.side_effect = LiveDataError("nasdaq_snapshot_unavailable")
            rows, failures = provider.fetch_quotes(["AAPL"])
        self.assertEqual(rows, [])
        self.assertEqual(failures[0]["code"], "batch_quote_unavailable")


class DemoApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.app = AppContext(ROOT, Path(cls.tmp.name), "test", True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_chart_endpoint(self):
        status, payload = self.app.api.get("/api/chart?symbol=AAPL&timeframe=1d&provider=yahoo&limit=120")
        self.assertEqual(status, 200)
        self.assertEqual(payload["provider"], "demo")
        self.assertEqual(len(payload["bars"]), 120)
        self.assertEqual(payload["partial_bar_policy"], "displayed_flagged_never_evaluated")
        self.assertFalse(payload["has_partial_bar"])

    def test_chart_endpoint_rejects_bad_input(self):
        for query in ("symbol=../x", "symbol=AAPL&timeframe=2m", "symbol=AAPL&provider=broker", "symbol=AAPL&limit=5", "symbol=AAPL&limit=x"):
            with self.subTest(query=query):
                self.assertEqual(self.app.api.get(f"/api/chart?{query}")[0], 400)

    def test_signals_endpoint(self):
        status, payload = self.app.api.get("/api/signals?symbol=AAPL&timeframe=1d&provider=demo&limit=400&setups=vsa_spring,breakout_20,volume_spike")
        self.assertEqual(status, 200)
        self.assertEqual(payload["setups"], ["vsa_spring", "breakout_20", "volume_spike"])
        for marker in payload["markers"]:
            self.assertIn(marker["side"], {"long", "short", "neutral"})
        self.assertEqual(self.app.api.get("/api/signals?symbol=AAPL&setups=opportunity_radar")[0], 400)
        self.assertEqual(self.app.api.get("/api/signals?symbol=AAPL&setups=" + ",".join(list(SETUPS)[1:15]))[0], 400)

    def test_quotes_endpoint(self):
        status, payload = self.app.api.get("/api/quotes?symbols=AAPL,MSFT,NOPE")
        self.assertEqual(status, 200)
        self.assertEqual(payload["source"], "demo_fixture")
        self.assertEqual({row["symbol"] for row in payload["rows"]}, {"AAPL", "MSFT"})
        self.assertEqual(self.app.api.get("/api/quotes?symbols=")[0], 400)


class SignalMarkerTests(unittest.TestCase):
    def test_markers_match_prefix_evaluation_and_skip_partial_bars(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = AppContext(ROOT, Path(tmp), "test", True)
            bars = app.providers["demo"].fetch_bars("NVDA", "1d", "2026-07-30T14:00:00Z", 200)
        forming = Bar(iso_utc(datetime(2026, 7, 31, 13, 30, tzinfo=UTC)), bars[-1].close, bars[-1].close * 1.5, bars[-1].close, bars[-1].close * 1.4, 9e9, True)
        setup_ids = parse_setup_ids("volume_spike,breakout_20", "1d")
        markers = signal_markers(bars + [forming], setup_ids)
        self.assertNotIn(forming.timestamp, {marker["timestamp"] for marker in markers})
        index = {bar.timestamp: i for i, bar in enumerate(bars)}
        for marker in markers:
            setup = SETUPS[marker["setup_id"]]
            prefix = bars[: index[marker["timestamp"]] + 1]
            self.assertTrue(setup.evaluator(prefix, setup.thresholds).matched, marker)

    def test_parse_setup_ids_filters_timeframes(self):
        self.assertNotIn("vcp", parse_setup_ids("vcp,nr4", "5m"))
        self.assertIn("vsa_spring", parse_setup_ids("", "1d"))


class DataQualityTests(unittest.TestCase):
    def bars(self, count=40, step=timedelta(days=1)):
        start = datetime(2026, 1, 5, 21, tzinfo=UTC)
        return [Bar(iso_utc(start + step * i), 10, 11, 9, 10.5, 1000, False) for i in range(count)]

    def test_clean_series_has_no_flags(self):
        self.assertEqual(bar_quality_flags(self.bars(), "1d"), [])

    def test_gap_outlier_and_zero_volume(self):
        bars = self.bars()
        bars[20:] = [Bar(iso_utc(datetime.fromisoformat(b.timestamp.replace("Z", "+00:00")) + timedelta(days=10)), b.open, b.high, b.low, b.close, b.volume, False) for b in bars[20:]]
        bars[-3] = Bar(bars[-3].timestamp, 10, 40, 9, 10.5, 1000, False)
        bars[-1] = Bar(bars[-1].timestamp, 10, 11, 9, 10.5, 0, False)
        self.assertEqual(bar_quality_flags(bars, "1d"), ["GAP", "OUTLIER", "ZERO_VOLUME"])

    def test_intraday_overnight_is_not_a_gap(self):
        start = datetime(2026, 1, 5, 20, 50, tzinfo=UTC)
        bars = [Bar(iso_utc(start + timedelta(minutes=5 * i)), 10, 11, 9, 10.5, 1000, False) for i in range(2)]
        bars += [Bar(iso_utc(datetime(2026, 1, 6, 14, 30, tzinfo=UTC) + timedelta(minutes=5 * i)), 10, 11, 9, 10.5, 1000, False) for i in range(5)]
        self.assertEqual(bar_quality_flags(bars, "5m"), [])


if __name__ == "__main__":
    unittest.main()
