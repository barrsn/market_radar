import json
import re
import unittest
from pathlib import Path

from backend.config_contract import validate_column_presets

ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "configs/column_presets.json").read_text(encoding="utf-8"))
APP_JS = (ROOT / "frontend" / "app.js").read_text(encoding="utf-8")


def frontend_columns() -> list[tuple[str, str]]:
    line = re.search(r"^const COLUMNS = \[(.+?)\];", APP_JS, re.MULTILINE)
    assert line, "COLUMNS array not found in frontend/app.js"
    return re.findall(r"\['([^']+)', '([^']+)'\]", line.group(1))


class ColumnPresetContractTests(unittest.TestCase):
    """The previous column_presets.json was dead config: nothing read it, and its column
    names ('setup_side', 'bar_timestamp') had drifted out of any relationship with the
    ids the grid actually renders. These tests make that failure loud."""

    def test_shipped_presets_are_valid(self):
        self.assertEqual(validate_column_presets(CONFIG), [])

    def test_config_columns_match_the_frontend_column_list_exactly(self):
        config_pairs = [(c["id"], c["label"]) for c in CONFIG["columns"]]
        self.assertEqual(config_pairs, frontend_columns(),
                         "configs/column_presets.json and COLUMNS in frontend/app.js have drifted")

    def test_the_full_preset_really_shows_every_column(self):
        full = next(p for p in CONFIG["presets"] if p["id"] == "full")
        self.assertEqual(sorted(full["columns"]), sorted(c["id"] for c in CONFIG["columns"]))

    def test_a_preset_referencing_an_unknown_column_is_rejected(self):
        broken = json.loads(json.dumps(CONFIG))
        broken["presets"][1]["columns"].append("not_a_column")
        errors = validate_column_presets(broken)
        self.assertTrue(any("not_a_column" in e for e in errors), errors)

    def test_duplicate_preset_ids_are_rejected(self):
        broken = json.loads(json.dumps(CONFIG))
        broken["presets"].append(json.loads(json.dumps(broken["presets"][0])))
        errors = validate_column_presets(broken)
        self.assertTrue(any("duplicate preset id" in e for e in errors), errors)


if __name__ == "__main__":
    unittest.main()
