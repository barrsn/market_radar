"""Test-suite isolation: redirect Market Radar's DPAPI secret storage away from the
real user credential store, before any test module is imported.

`backend.secrets_store.secrets_root()` resolves under `%LOCALAPPDATA%` by default.
Almost every test in this suite builds an `AppContext`, which constructs an
`AlpacaProvider`, which calls `secrets_store.load_secret("alpaca")` -- a real DPAPI
read against whatever file is at that path. Left alone, the *entire* test suite reads
(and, in test_secrets_store.py, writes and deletes) the developer's actual Alpaca
credential file on every run -- not just the tests that mention secrets by name.

This sets `MARKET_RADAR_SECRETS_ROOT` (a Market-Radar-specific override --
`secrets_store.secrets_root()` docstring) rather than the global `LOCALAPPDATA`, so
only this app's secret storage is redirected. `LOCALAPPDATA` also backs unrelated
paths (e.g. backend/tvremix_import.py::default_runtime_root) that have no reason to
be redirected just because a secrets test is running -- see
test_secrets_store.py::OnlyMarketRadarSecretsAreRedirectedTests for the regression
proof that this stays narrow.

Runs once, at package import time, before `unittest discover` imports any test
module, so the redirect is in place for the whole suite.
"""
from __future__ import annotations

import atexit
import os
import shutil
import tempfile

_TEST_SECRETS_ROOT = tempfile.mkdtemp(prefix="market_radar_test_secrets_")
os.environ["MARKET_RADAR_SECRETS_ROOT"] = _TEST_SECRETS_ROOT
atexit.register(shutil.rmtree, _TEST_SECRETS_ROOT, ignore_errors=True)
