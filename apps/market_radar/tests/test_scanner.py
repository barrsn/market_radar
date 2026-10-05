import json,tempfile,threading,unittest
from pathlib import Path
from backend.server import AppContext
from backend.schemas import ScanRequest

ROOT=Path(__file__).resolve().parents[1]
class ScannerTests(unittest.TestCase):
 def setUp(self): self.tmp=tempfile.TemporaryDirectory(); self.app=AppContext(ROOT,Path(self.tmp.name),'test',True)
 def tearDown(self): self.tmp.cleanup()
 def test_demo_scan_is_deterministic_except_ids_and_timing(self):
  req=ScanRequest('momentum_acceleration','1d','demo','demo',100,0,'setup_quality','2026-07-30T14:00:00Z')
  r1,_=self.app.engine.run(req,threading.Event());r2,_=self.app.engine.run(req,threading.Event())
  self.assertEqual(r1['rows'],r2['rows']);self.assertEqual(r1['exclusions'],r2['exclusions']);self.assertEqual(r1['partial_bar_policy'],'excluded')
 def test_quality_is_not_probability(self):
  req=ScanRequest('volume_spike','1d','demo','demo',100,0,'setup_quality','2026-07-30T14:00:00Z');r,_=self.app.engine.run(req,threading.Event())
  for row in r['rows']: self.assertEqual(row['setup_quality_type'],'heuristic_score')
