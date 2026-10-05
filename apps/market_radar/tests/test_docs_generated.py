"""Documentation must not drift from the code that actually defines behaviour.

Mirrors the existing configs/setups.json drift check (tests/test_setup_catalog.py)
for the markdown catalog, and adds a couple of cross-document consistency
checks the 2.7 reconciliation asked for.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

from backend.setups import SETUPS
from tools.generate_setup_catalog import render

ROOT = Path(__file__).resolve().parents[1]


class SetupCatalogDocTests(unittest.TestCase):
    def test_scanner_catalog_md_matches_the_registry(self):
        catalog = ROOT / "docs" / "SCANNER_CATALOG.md"
        current = catalog.read_text(encoding="utf-8")
        self.assertEqual(render(current), current, "docs/SCANNER_CATALOG.md is stale; run `python tools/generate_setup_catalog.py --write`")

    def test_readme_setup_count_matches_the_registry(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        match = re.search(r"(\d+)\s+(?:setup|הגדר)", readme)
        self.assertIsNotNone(match, "README.md should state the setup count so this test can check it")
        self.assertEqual(int(match.group(1)), len(SETUPS), "README.md setup count is stale; it must equal len(backend.setups.SETUPS)")


class BrokerClaimConsistencyTests(unittest.TestCase):
    """README must not claim "no broker" while AGENTS.md documents read-only Alpaca access."""

    def test_readme_does_not_claim_no_broker_connection(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertNotIn("אין broker connection", readme)
        self.assertNotIn("no broker connection", readme.lower())

    def test_readme_and_agents_agree_broker_is_read_only_market_data(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn("Alpaca", readme)
        self.assertIn("read-only", agents.lower())
        self.assertIn("no order, account or position endpoint", agents.lower())

    def test_licenses_md_documents_alpaca(self):
        licenses = (ROOT / "LICENSES.md").read_text(encoding="utf-8")
        self.assertIn("Alpaca", licenses)


if __name__ == "__main__":
    unittest.main()
