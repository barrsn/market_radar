import tempfile, threading, unittest
from pathlib import Path
from backend.server import AppContext
from backend.schemas import ScanRequest, parse_utc

ROOT=Path(__file__).resolve().parents[1]

class RuntimePolicyTests(unittest.TestCase):
    def test_runtime_state_stays_outside_repository(self):
        forbidden=[ROOT/'cache',ROOT/'logs',ROOT/'snapshots',ROOT/'database',ROOT/'.venv',ROOT/'node_modules']
        before={p:p.exists() for p in forbidden}
        with tempfile.TemporaryDirectory() as td:
            app=AppContext(ROOT,Path(td),'test',True)
            req=ScanRequest('nr4','1d','demo','demo',100,0,'setup_quality','2026-07-30T14:00:00Z')
            app.engine.run(req,threading.Event())
            self.assertTrue((Path(td)/'database'/'market_radar.sqlite3').exists())
        self.assertEqual(before,{p:p.exists() for p in forbidden})

    def test_scan_ids_are_unique(self):
        with tempfile.TemporaryDirectory() as td:
            app=AppContext(ROOT,Path(td),'test',True)
            ids={app.engine.new_scan_id() for _ in range(100)}
            self.assertEqual(len(ids),100)

    def test_all_result_timestamps_are_not_after_as_of(self):
        with tempfile.TemporaryDirectory() as td:
            app=AppContext(ROOT,Path(td),'test',True)
            req=ScanRequest('volume_spike','1d','demo','demo',100,0,'setup_quality','2026-07-30T14:00:00Z')
            result,_=app.engine.run(req,threading.Event())
            cutoff=parse_utc(result['as_of'])
            for row in result['rows']:
                self.assertLessEqual(parse_utc(row['bar_timestamp']),cutoff)
                self.assertLessEqual(parse_utc(row['decision_ts']),cutoff)
                self.assertFalse(row['is_partial_bar'])
