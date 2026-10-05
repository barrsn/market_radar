from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from backend import broker_alpaca, secrets_store
from backend.server import AppContext

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(secrets_store.available(), "DPAPI secret storage needs Windows")
class SecretsStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._patch = mock.patch.dict(os.environ, {"MARKET_RADAR_SECRETS_ROOT": self.tmp.name})
        self._patch.start()

    def tearDown(self):
        self._patch.stop()
        self.tmp.cleanup()

    def test_round_trip_and_plaintext_never_on_disk(self):
        info = secrets_store.save_secret("dummy_test", {"key_id": "DUMMY-ID-987", "secret_key": "not-a-real-secret-xyz"})
        self.assertEqual(set(info.fields), {"key_id", "secret_key"})
        loaded = secrets_store.load_secret("dummy_test")
        self.assertEqual(loaded, {"key_id": "DUMMY-ID-987", "secret_key": "not-a-real-secret-xyz"})
        raw = secrets_store._secret_path("dummy_test").read_bytes()
        self.assertNotIn(b"DUMMY-ID-987", raw)
        self.assertNotIn(b"not-a-real-secret-xyz", raw)

    def test_empty_and_missing_fields(self):
        with self.assertRaises(ValueError):
            secrets_store.save_secret("dummy_test", {"key_id": "   "})
        self.assertIsNone(secrets_store.load_secret("never_saved"))

    def test_name_sanitisation(self):
        secrets_store.save_secret("Alpaca Paper!", {"token": "x"})
        self.assertEqual(secrets_store.load_secret("Alpaca Paper!"), {"token": "x"})
        with self.assertRaises(ValueError):
            secrets_store._secret_path("   ")

    def test_list_and_delete(self):
        secrets_store.save_secret("a", {"k": "1"})
        secrets_store.save_secret("b", {"k": "2"})
        names = {item.name for item in secrets_store.list_secrets()}
        self.assertEqual(names, {"a", "b"})
        self.assertTrue(secrets_store.delete_secret("a"))
        self.assertFalse(secrets_store.delete_secret("a"))
        self.assertEqual({item.name for item in secrets_store.list_secrets()}, {"b"})

    def test_wrong_account_cannot_decrypt(self):
        # DPAPI ties ciphertext to the encrypting Windows logon session; corrupting the
        # blob simulates "not decryptable by this identity" without a second real account.
        secrets_store.save_secret("dummy_test", {"k": "v"})
        path = secrets_store._secret_path("dummy_test")
        corrupted = bytearray(path.read_bytes())
        corrupted[-1] ^= 0xFF
        path.write_bytes(bytes(corrupted))
        self.assertIsNone(secrets_store.load_secret("dummy_test"))

    def test_cli_set_reads_via_getpass_and_status_never_prints_values(self):
        with mock.patch("getpass.getpass", side_effect=["CLI-KEY-1", "CLI-SECRET-1"]):
            self.assertEqual(secrets_store._main(["set", "alpaca"]), 0)
        loaded = secrets_store.load_secret("alpaca")
        self.assertEqual(loaded, {"key_id": "CLI-KEY-1", "secret_key": "CLI-SECRET-1"})
        buf = []
        with mock.patch("builtins.print", side_effect=lambda *a, **k: buf.append(" ".join(str(x) for x in a))):
            secrets_store._main(["status"])
        joined = "\n".join(buf)
        self.assertIn("alpaca", joined)
        self.assertNotIn("CLI-KEY-1", joined)
        self.assertNotIn("CLI-SECRET-1", joined)
        self.assertEqual(secrets_store._main(["remove", "alpaca"]), 0)
        self.assertIsNone(secrets_store.load_secret("alpaca"))

    def test_cli_is_importable_as_a_module(self):
        completed = subprocess.run([sys.executable, "-m", "backend.secrets_store", "status"], cwd=ROOT, capture_output=True, text=True,
                                    env={**os.environ, "MARKET_RADAR_SECRETS_ROOT": self.tmp.name}, timeout=15)
        self.assertEqual(completed.returncode, 0)
        self.assertIn("No secrets stored", completed.stdout)


@unittest.skipUnless(secrets_store.available(), "DPAPI secret storage needs Windows")
class AlpacaCredentialPreferenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self._patch = mock.patch.dict(os.environ, {"MARKET_RADAR_SECRETS_ROOT": self.tmp.name, "APCA_API_KEY_ID": "ENV-KEY", "APCA_API_SECRET_KEY": "ENV-SECRET"})
        self._patch.start()

    def tearDown(self):
        self._patch.stop()
        self.tmp.cleanup()

    def test_store_takes_priority_over_environment(self):
        self.assertEqual(broker_alpaca.credentials(), ("ENV-KEY", "ENV-SECRET"))
        self.assertEqual(broker_alpaca.credentials_source(), "environment variables")
        secrets_store.save_secret("alpaca", {"key_id": "STORE-KEY", "secret_key": "STORE-SECRET"})
        self.assertEqual(broker_alpaca.credentials(), ("STORE-KEY", "STORE-SECRET"))
        self.assertEqual(broker_alpaca.credentials_source(), "encrypted local store (DPAPI)")

    def test_incomplete_store_entry_falls_back_to_environment(self):
        secrets_store.save_secret("alpaca", {"key_id": "STORE-KEY-ONLY"})
        self.assertEqual(broker_alpaca.credentials(), ("ENV-KEY", "ENV-SECRET"))


@unittest.skipUnless(secrets_store.available(), "DPAPI secret storage needs Windows")
class ProductionStoreIsolationTests(unittest.TestCase):
    """Step 0.1 (P0B narrowed): prove -- don't just assume -- that running this test
    suite never touches the developer's real Alpaca credential file. `tests/__init__.py`
    sets `MARKET_RADAR_SECRETS_ROOT` (a Market-Radar-specific override) before any test
    module is imported; this snapshots whatever is actually sitting at the *real*
    (LOCALAPPDATA-based, override-free) secrets path, exercises the store hard through
    the current (redirected) environment, and asserts the real path is byte-for-byte
    unchanged afterward."""

    def _real_secrets_dir(self) -> Path | None:
        # secrets_root() with the override unset -- what production would actually use.
        # Peeking at this, without ever writing to it, is exactly the "real path" this test
        # must prove stays untouched.
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MARKET_RADAR_SECRETS_ROOT", None)
            base = os.environ.get("LOCALAPPDATA")
            if not base:
                return None
            return Path(base) / "algotds" / "market_radar" / "secrets"

    def _snapshot(self, directory: Path | None) -> dict[str, tuple[int, float]] | None:
        if directory is None or not directory.is_dir():
            return None
        return {p.name: (p.stat().st_size, p.stat().st_mtime) for p in directory.glob("*.dpapi")}

    def test_secrets_root_is_not_the_real_secrets_directory(self):
        real_secrets_dir = self._real_secrets_dir()
        if real_secrets_dir is None:
            self.skipTest("no LOCALAPPDATA observed on this system to compare against")
        self.assertIn("MARKET_RADAR_SECRETS_ROOT", os.environ, "test process was not given the narrow override")
        current_root = secrets_store.secrets_root()
        self.assertNotEqual(current_root.resolve(), real_secrets_dir.resolve())

    def test_heavy_secret_store_use_never_touches_the_real_directory(self):
        real_dir = self._real_secrets_dir()
        before = self._snapshot(real_dir)
        # Exercise every mutating entry point the way real tests do -- through whatever
        # MARKET_RADAR_SECRETS_ROOT this process currently has (the package-level
        # redirect), not a test-local override -- so this proves the *default* test
        # isolation actually works.
        secrets_store.save_secret("dummy_isolation_probe", {"key_id": "DUMMY", "secret_key": "DUMMY"})
        secrets_store.load_secret("dummy_isolation_probe")
        secrets_store.list_secrets()
        secrets_store.delete_secret("dummy_isolation_probe")
        with mock.patch("getpass.getpass", side_effect=["CLI-DUMMY-KEY", "CLI-DUMMY-SECRET"]):
            secrets_store._main(["set", "alpaca"])
        secrets_store._main(["status"])
        secrets_store._main(["remove", "alpaca"])
        # Building an AppContext (as almost every other test does) constructs an
        # AlpacaProvider, which reads "alpaca" from the store -- the exact call chain that
        # motivated this whole test.
        with tempfile.TemporaryDirectory() as runtime_td:
            AppContext(ROOT, Path(runtime_td), "isolation-check", True)
        after = self._snapshot(real_dir)
        self.assertEqual(before, after, "the real secrets directory changed during a test run")


class OnlyMarketRadarSecretsAreRedirectedTests(unittest.TestCase):
    """Step 0.1 regression: the suite-wide redirect must stay narrow. It may only affect
    backend.secrets_store.secrets_root() -- never LOCALAPPDATA itself, and never an
    unrelated LOCALAPPDATA-based path elsewhere in the app (e.g.
    backend.tvremix_import.default_runtime_root, an unrelated cache/config location that
    has no reason to move just because a secrets test is running)."""

    def test_market_radar_secrets_root_override_is_set_for_the_suite(self):
        self.assertIn("MARKET_RADAR_SECRETS_ROOT", os.environ)

    @unittest.skipUnless(sys.platform == "win32", "LOCALAPPDATA is a Windows-specific profile path")
    def test_localappdata_itself_is_the_real_untouched_profile_path(self):
        value = os.environ.get("LOCALAPPDATA") or ""
        self.assertIn("AppData", value, "LOCALAPPDATA no longer looks like a real Windows profile path")
        self.assertNotIn("market_radar_test_secrets_", value, "LOCALAPPDATA was redirected to the test secrets root")

    def test_unrelated_localappdata_consumer_is_unaffected_by_the_secrets_redirect(self):
        from backend.tvremix_import import default_runtime_root

        secrets_dir = str(secrets_store.secrets_root())
        other_dir = str(default_runtime_root())
        self.assertNotEqual(secrets_dir, other_dir)
        self.assertNotIn("market_radar_test_secrets_", other_dir)


if __name__ == "__main__":
    unittest.main()
