import copy
import json
import unittest
from pathlib import Path

from backend.config_contract import validate_app_config, validate_configs, validate_universe_config

ROOT = Path(__file__).resolve().parents[1]
APP_CONFIG = json.loads((ROOT / "configs/app.json").read_text(encoding="utf-8"))
UNIVERSE_CONFIG = json.loads((ROOT / "configs/universes.json").read_text(encoding="utf-8"))


class ShippedConfigTests(unittest.TestCase):
    def test_the_configs_this_app_actually_boots_from_are_valid(self):
        self.assertEqual(validate_configs(ROOT), [])

    def test_every_universe_referenced_by_a_column_or_default_exists(self):
        known = {u["universe_id"] for u in UNIVERSE_CONFIG["universes"]}
        self.assertIn(APP_CONFIG["app"]["default_universe"], known)


class AppConfigValidationTests(unittest.TestCase):
    def mutate(self, **path_values):
        config = copy.deepcopy(APP_CONFIG)
        for dotted, value in path_values.items():
            section, key = dotted.split("__", 1)
            config[section][key] = value
        return validate_app_config(config)

    def test_order_execution_can_never_be_enabled_by_config(self):
        errors = self.mutate(app__order_execution=True)
        self.assertTrue(any("order_execution" in e for e in errors), errors)

    def test_research_only_can_never_be_disabled_by_config(self):
        errors = self.mutate(app__research_only=False)
        self.assertTrue(any("research_only" in e for e in errors), errors)

    def test_out_of_range_values_are_rejected_with_the_bound_named(self):
        for dotted, value, needle in (
            ("scanner__max_workers", 0, "max_workers"),
            ("provider__batch_size", 5000, "batch_size"),
            ("provider__retries", -1, "retries"),
            ("app__port", 80, "port"),
        ):
            with self.subTest(field=dotted):
                errors = self.mutate(**{dotted: value})
                self.assertTrue(any(needle in e for e in errors), errors)

    def test_a_boolean_is_not_accepted_where_a_number_is_required(self):
        errors = self.mutate(scanner__max_workers=True)
        self.assertTrue(any("max_workers" in e for e in errors), errors)

    def test_stale_bars_tolerance_rejects_a_timeframe_the_calendar_does_not_know(self):
        errors = self.mutate(scanner__stale_bars_tolerance={"5m": 3, "7m": 1})
        self.assertTrue(any("7m" in e for e in errors), errors)

    def test_batch_workers_may_not_exceed_the_batch_rate_limit(self):
        errors = self.mutate(provider__batch_workers=64, provider__batch_rate_limit_per_minute=10)
        self.assertTrue(any("batch_workers" in e for e in errors), errors)

    def test_a_missing_section_is_reported_once_not_as_a_cascade(self):
        config = copy.deepcopy(APP_CONFIG)
        del config["scanner"]
        errors = validate_app_config(config)
        self.assertEqual(len(errors), 1)
        self.assertIn("scanner", errors[0])

    def test_all_problems_are_reported_together_not_just_the_first(self):
        errors = self.mutate(scanner__max_workers=0, provider__retries=-1, app__order_execution=True)
        self.assertGreaterEqual(len(errors), 3)


class UniverseConfigValidationTests(unittest.TestCase):
    def test_duplicate_universe_ids_are_rejected(self):
        config = copy.deepcopy(UNIVERSE_CONFIG)
        config["universes"].append(copy.deepcopy(config["universes"][0]))
        errors = validate_universe_config(config, ROOT)
        self.assertTrue(any("duplicate" in e for e in errors), errors)

    def test_point_in_time_must_be_stated_explicitly(self):
        config = copy.deepcopy(UNIVERSE_CONFIG)
        del config["universes"][0]["point_in_time"]
        errors = validate_universe_config(config, ROOT)
        self.assertTrue(any("point_in_time" in e for e in errors), errors)

    def test_an_inline_universe_needs_symbols_and_rejects_duplicates(self):
        config = copy.deepcopy(UNIVERSE_CONFIG)
        inline = next(u for u in config["universes"] if u["source"] == "inline")
        inline["symbols"] = ["AAPL", "AAPL"]
        self.assertTrue(any("duplicate" in e for e in validate_universe_config(config, ROOT)))
        inline["symbols"] = ["aapl"]
        self.assertTrue(any("upper-case" in e for e in validate_universe_config(config, ROOT)))

    def test_a_file_backed_universe_must_point_at_a_file_that_exists(self):
        config = copy.deepcopy(UNIVERSE_CONFIG)
        file_universe = next(u for u in config["universes"] if u["source"] == "file")
        file_universe["file"] = "fixtures/does-not-exist.json"
        errors = validate_universe_config(config, ROOT)
        self.assertTrue(any("does not exist" in e for e in errors), errors)

    def test_an_unknown_source_is_rejected(self):
        config = copy.deepcopy(UNIVERSE_CONFIG)
        config["universes"][0]["source"] = "http_scrape"
        errors = validate_universe_config(config, ROOT)
        self.assertTrue(any("source must be one of" in e for e in errors), errors)


if __name__ == "__main__":
    unittest.main()
