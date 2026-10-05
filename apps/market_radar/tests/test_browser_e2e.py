"""Opt-in headless browser E2E (demo data, offline).

Run with MARKET_RADAR_BROWSER_E2E=1. Needs node and Chrome or Edge; the live-data
variant is run by hand: node tests/js/browser_e2e.cjs <url> <chrome> <out> live
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

from backend.server import AppContext, Handler, Server

ROOT = Path(__file__).resolve().parents[1]
BROWSERS = [
    os.environ.get("MARKET_RADAR_CHROME", ""),
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    "/usr/bin/google-chrome",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
]
BROWSER = next((path for path in BROWSERS if path and Path(path).is_file()), None)
NODE = shutil.which("node")


@unittest.skipUnless(os.environ.get("MARKET_RADAR_BROWSER_E2E") == "1" and BROWSER and NODE, "set MARKET_RADAR_BROWSER_E2E=1 with node and Chrome/Edge installed")
class BrowserE2ETests(unittest.TestCase):
    def test_demo_workflow_in_headless_browser(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = AppContext(ROOT, Path(tmp) / "runtime", "test", True)
            server = Server(("127.0.0.1", 0), Handler, app)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                completed = subprocess.run(
                    [NODE, str(ROOT / "tests" / "js" / "browser_e2e.cjs"), f"http://127.0.0.1:{server.server_port}", BROWSER, str(Path(tmp) / "shots"), "demo"],
                    capture_output=True, text=True, timeout=300,
                )
            finally:
                server.shutdown()
                server.server_close()
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)


if __name__ == "__main__":
    unittest.main()
