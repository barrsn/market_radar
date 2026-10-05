from __future__ import annotations

import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from backend.setup_evidence import latest_setup_evidence

ROOT = Path(__file__).resolve().parents[1]
STUDY = ROOT.parents[1] / "research" / "setup_event_study.py"


class SetupEvidenceTests(unittest.TestCase):
    def test_reads_latest_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            for run_id, verdict in (("20260101T000000Z", "PASS"), ("20260201T000000Z", "FAIL")):
                (Path(tmp) / run_id).mkdir()
                report = {"run_id": run_id, "overall": verdict, "results": [{"setup_id": "vcp", "horizon": 5, "verdict": verdict, "p_holm": 0.5, "holdout": {"event_dates": 40, "mean_ret": 0.01, "mean_excess": 0.002}}]}
                (Path(tmp) / run_id / "report.json").write_text(json.dumps(report), encoding="utf-8")
            with mock.patch.dict(os.environ, {"MARKET_RADAR_EVENT_STUDY_DIR": tmp}):
                evidence = latest_setup_evidence(ROOT)
        self.assertEqual((evidence["run_id"], evidence["overall"]), ("20260201T000000Z", "FAIL"))
        self.assertEqual(evidence["setups"]["vcp"]["5"]["holdout_event_dates"], 40)

    def test_missing_report_is_not_an_error(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"MARKET_RADAR_EVENT_STUDY_DIR": str(Path(tmp) / "none")}):
            self.assertEqual(latest_setup_evidence(ROOT), {"available": False, "setups": {}})


@unittest.skipUnless(STUDY.is_file(), "research tool not present")
class StudyStatisticsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("setup_event_study", STUDY)
        cls.study = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.study)

    def test_holm_is_monotone_and_capped(self):
        adjusted = self.study.holm({"a": 0.01, "b": 0.04, "c": 0.03, "d": None})
        self.assertAlmostEqual(adjusted["a"], 0.03)
        self.assertAlmostEqual(adjusted["c"], 0.06)
        self.assertAlmostEqual(adjusted["b"], 0.06)
        self.assertNotIn("d", adjusted)

    def test_t_test(self):
        t, p = self.study.t_test([0.01] * 20 + [0.03] * 20)
        self.assertGreater(t, 5)
        self.assertLess(p, 1e-6)
        self.assertEqual(self.study.t_test([0.0, 0.0]), (None, None))


if __name__ == "__main__":
    unittest.main()
