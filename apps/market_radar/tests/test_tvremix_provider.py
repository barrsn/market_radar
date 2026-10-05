from __future__ import annotations

import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from backend.schemas import ScanRequest
from backend.server import AppContext
from backend.tvremix import TvremixSnapshotError, TvremixSnapshotProvider

ROOT = Path(__file__).resolve().parents[1]
UTC = timezone.utc


def make_payload(
    *,
    count: int = 60,
    start: datetime = datetime(2026, 1, 1, 13, 30, tzinfo=UTC),
    symbol: str = "NASDAQ:AAPL",
    interval: str = "1D",
) -> dict:
    bars = []
    for index in range(count):
        timestamp = start + timedelta(days=index)
        base = 100.0 + index * 0.2
        bars.append({
            "t": timestamp.timestamp(),
            "o": base,
            "h": base + 1.0,
            "l": base - 1.0,
            "c": base + 0.25,
            "v": 1_000_000.0 + index,
        })
    return {
        "success": True,
        "symbol": symbol,
        "interval": interval,
        "count": count,
        "summary": {"last_close": bars[-1]["c"]},
        "bars": bars,
    }


class TvremixQuoteSemanticsTests(unittest.TestCase):
    """The quote row is DAILY semantics everywhere in the app; a snapshot that cannot
    supply a daily figure must leave it unknown rather than invent one."""

    def test_a_single_daily_bar_reports_an_unknown_change_not_zero(self):
        with tempfile.TemporaryDirectory() as td:
            provider = TvremixSnapshotProvider(Path(td))
            provider.ingest({"structuredContent": make_payload(count=1)}, received_at="2026-04-01T14:00:00Z")
            quote = provider._quote_snapshot("AAPL")
        self.assertIsNone(quote["change_percent"])
        self.assertIsNotNone(quote["price"])

    def test_a_daily_series_still_reports_its_real_change_and_volume(self):
        with tempfile.TemporaryDirectory() as td:
            provider = TvremixSnapshotProvider(Path(td))
            provider.ingest({"structuredContent": make_payload(count=30)}, received_at="2026-04-01T14:00:00Z")
            quote = provider._quote_snapshot("AAPL")
        self.assertAlmostEqual(quote["change_percent"], (100.0 + 29 * 0.2 + 0.25) / (100.0 + 28 * 0.2 + 0.25) - 1.0)
        self.assertEqual(quote["volume"], 1_000_029.0)
        self.assertEqual(quote["quote_timeframe"], "1d")

    def test_an_intraday_only_snapshot_does_not_pass_off_intraday_bars_as_daily_figures(self):
        # With no 1d file the quote falls back to whichever timeframe exists; a 15-minute
        # "change" and an average 15-minute volume must not be reported as the day's.
        with tempfile.TemporaryDirectory() as td:
            provider = TvremixSnapshotProvider(Path(td))
            payload = make_payload(count=40, interval="15", start=datetime(2026, 3, 31, 13, 30, tzinfo=UTC))
            for bar_index, bar in enumerate(payload["bars"]):
                bar["t"] = (datetime(2026, 3, 31, 13, 30, tzinfo=UTC) + timedelta(minutes=15 * bar_index)).timestamp()
            provider.ingest({"structuredContent": payload}, received_at="2026-04-01T14:00:00Z")
            quote = provider._quote_snapshot("AAPL")
        self.assertNotEqual(quote["quote_timeframe"], "1d")
        for field in ("change_percent", "volume", "avg_volume", "dollar_volume"):
            self.assertIsNone(quote[field], f"{field} must not be derived from intraday bars")
        self.assertIsNotNone(quote["price"])


class TvremixSnapshotProviderTests(unittest.TestCase):
    def test_ingests_structured_mcp_result_and_loads_completed_bars(self):
        with tempfile.TemporaryDirectory() as td:
            provider = TvremixSnapshotProvider(Path(td))
            receipt = provider.ingest(
                {"structuredContent": make_payload()},
                received_at="2026-04-01T14:00:00Z",
            )
            bars = provider.fetch_bars("AAPL", "1d", "2026-04-01T14:00:00Z", 30)
            metadata = provider.metadata("AAPL", "1d")

        self.assertEqual(receipt["provider"], "tvremix")
        self.assertEqual(receipt["resolved_symbol"], "NASDAQ:AAPL")
        self.assertEqual(len(bars), 60)
        self.assertTrue(all(not bar.is_partial_bar for bar in bars))
        self.assertEqual(metadata["source_tool"], "mcp__tvremix__get_ohlcv")
        self.assertEqual(len(metadata["payload_sha256"]), 64)

    def test_rejects_credentials_and_duplicate_timestamps(self):
        with tempfile.TemporaryDirectory() as td:
            provider = TvremixSnapshotProvider(Path(td))
            with self.assertRaisesRegex(TvremixSnapshotError, "credentials_not_allowed"):
                provider.ingest(
                    {"api_key": "must-not-be-stored", "payload": make_payload()},
                    received_at="2026-04-01T14:00:00Z",
                )
            duplicate = make_payload()
            duplicate["bars"][2]["t"] = duplicate["bars"][1]["t"]
            with self.assertRaisesRegex(TvremixSnapshotError, "strictly increasing"):
                provider.ingest(duplicate, received_at="2026-04-01T14:00:00Z")

    def test_partial_bar_stays_excluded_until_a_fresh_mcp_snapshot_arrives(self):
        payload = make_payload(
            count=32,
            start=datetime(2026, 3, 1, 13, 30, tzinfo=UTC),
        )
        with tempfile.TemporaryDirectory() as td:
            provider = TvremixSnapshotProvider(Path(td))
            receipt = provider.ingest(payload, received_at="2026-04-01T14:00:00Z")
            bars = provider.fetch_bars("AAPL", "1d", "2026-04-02T14:00:00Z", 31)
            with self.assertRaisesRegex(TvremixSnapshotError, "insufficient_history:31/32"):
                provider.fetch_bars("AAPL", "1d", "2026-04-02T14:00:00Z", 32)

        self.assertEqual(receipt["partial_bars"], 1)
        self.assertEqual(len(bars), 31)
        self.assertEqual(bars[-1].timestamp, "2026-03-31T13:30:00Z")

    def test_tampered_snapshot_fails_identity_validation(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            provider = TvremixSnapshotProvider(root)
            provider.ingest(make_payload(), received_at="2026-04-01T14:00:00Z")
            path = root / "AAPL" / "1d.json"
            text = path.read_text(encoding="utf-8").replace('"close": 100.25', '"close": 999.0', 1)
            path.write_text(text, encoding="utf-8")
            with self.assertRaisesRegex(TvremixSnapshotError, "identity_mismatch"):
                provider.fetch_bars("AAPL", "1d", "2026-04-01T14:00:00Z", 30)


class TvremixAppIntegrationTests(unittest.TestCase):
    def test_api_import_exposes_availability_and_bars(self):
        with tempfile.TemporaryDirectory() as td:
            app = AppContext(ROOT, Path(td), "test", False)
            status, imported = app.api.post("/api/tvremix/import", make_payload())
            config_status, config = app.api.get("/api/config")
            bars_status, bars = app.api.get(
                "/api/bars?symbol=AAPL&timeframe=1d&provider=tvremix&as_of=2026-04-01T14:00:00Z"
            )

        self.assertEqual(status, 201)
        self.assertEqual(imported["receipt"]["provider"], "tvremix")
        self.assertEqual(config_status, 200)
        self.assertTrue(config["providers"]["tvremix"]["available"])
        self.assertEqual(bars_status, 200)
        self.assertEqual(bars["provider"], "tvremix")
        self.assertGreaterEqual(len(bars["bars"]), 30)

    def test_auto_prefers_complete_tvremix_coverage_and_records_receipt(self):
        class SingleUniverse:
            def get(self, universe_id, refresh=False):
                return {
                    "universe_id": universe_id,
                    "symbols": ["AAPL"],
                    "catalog_count": 1,
                    "point_in_time": False,
                    "source_status": "test",
                    "catalog_quality": "test",
                }

        class NetworkForbidden:
            def fetch_bars(self, *args, **kwargs):
                raise AssertionError("Yahoo must not run when TVREMIX coverage is complete")

            def fetch_quotes(self, *args, **kwargs):
                raise AssertionError("Yahoo must not run when TVREMIX coverage is complete")

        payload = make_payload(
            count=100,
            start=datetime(2026, 4, 1, 13, 30, tzinfo=UTC),
        )
        with tempfile.TemporaryDirectory() as td:
            app = AppContext(ROOT, Path(td), "test", False)
            app.providers["tvremix"].ingest(payload, received_at="2026-07-10T14:00:00Z")
            app.providers["yahoo"] = NetworkForbidden()
            app.engine.providers = app.providers
            app.engine.universes = SingleUniverse()
            request = ScanRequest(
                "nr4",
                "1d",
                "tvremix_test",
                "auto",
                20,
                0.0,
                "setup_quality",
                "2026-07-10T14:00:00Z",
                "direct",
                20,
            )
            result, _ = app.engine.run(request, threading.Event())

        self.assertEqual(result["provider"], "tvremix")
        self.assertEqual(result["provider_counts"], {"tvremix": 1})
        receipt = result["provenance"]["provider_snapshot_receipts"]["AAPL:1d"]
        self.assertEqual(receipt["resolved_symbol"], "NASDAQ:AAPL")
        self.assertEqual(receipt["source_tool"], "mcp__tvremix__get_ohlcv")

    def test_api_rejects_secret_bearing_payload(self):
        with tempfile.TemporaryDirectory() as td:
            app = AppContext(ROOT, Path(td), "test", False)
            with self.assertRaisesRegex(ValueError, "credentials_not_allowed"):
                app.api.post(
                    "/api/tvremix/import",
                    {"authorization": "Bearer forbidden", "payload": make_payload()},
                )


if __name__ == "__main__":
    unittest.main()
