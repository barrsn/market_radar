from __future__ import annotations

import unittest

from tools.verify_contract import source_records


class ReleaseContractTests(unittest.TestCase):
    def test_source_manifest_order_is_platform_independent(self):
        paths = [record["path"] for record in source_records()]
        self.assertEqual(paths, sorted(paths))
        self.assertEqual(len(paths), len(set(paths)))


    def test_trading_endpoints_are_forbidden(self):
        import tools.verify_contract as contract
        source = (contract.ROOT / "backend" / "broker_alpaca.py").read_text(encoding="utf-8")
        self.assertIn("data.alpaca.markets", source)
        for forbidden in ("paper-api.alpaca", "api.alpaca.markets", "/v2/orders", "/v2/positions", "/v2/account"):
            self.assertNotIn(forbidden, source)
        self.assertEqual(contract.contract_errors(), [])


if __name__ == "__main__":
    unittest.main()
