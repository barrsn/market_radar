import json
import unittest
from pathlib import Path
from backend.setups import SETUPS

ROOT=Path(__file__).resolve().parents[1]

class SetupCatalogTests(unittest.TestCase):
    def test_config_catalog_matches_executable_definitions(self):
        catalog=json.loads((ROOT/'configs/setups.json').read_text(encoding='utf-8'))
        self.assertEqual(catalog['schema_version'],'1.1.0')
        self.assertEqual(catalog['setups'],[setup.public_dict() for setup in SETUPS.values()])

    def test_warmup_and_decision_window_are_separate(self):
        for setup in SETUPS.values():
            self.assertGreaterEqual(setup.required_history_bars,setup.decision_window_bars)
            self.assertGreater(setup.required_history_bars,0)
            self.assertGreater(setup.decision_window_bars,0)
