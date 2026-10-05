import tempfile,threading,unittest
from pathlib import Path
from backend.server import AppContext
from backend.schemas import ScanRequest
from backend.export import export_handoff
from integration.algotds_adapter import load_handoff
ROOT=Path(__file__).resolve().parents[1]
class HandoffTests(unittest.TestCase):
 def test_export_and_fail_closed_adapter(self):
  with tempfile.TemporaryDirectory() as td:
   app=AppContext(ROOT,Path(td),'test',True);req=ScanRequest('volume_spike','1d','demo','demo',100,0,'setup_quality','2026-07-30T14:00:00Z');result,bars=app.engine.run(req,threading.Event());bundle=export_handoff(Path(td)/'handoff',result,bars,app.version);loaded=load_handoff(bundle)
   self.assertEqual({e.label_status for e in loaded['event_windows']},{'pending'});self.assertIsNone(loaded['automatic_action'])
   (bundle/'scan.json').write_text('{}',encoding='utf-8')
   with self.assertRaises(ValueError): load_handoff(bundle)
 def test_unlisted_payload_file_is_rejected(self):
  with tempfile.TemporaryDirectory() as td:
   app=AppContext(ROOT,Path(td),'test',True);req=ScanRequest('volume_spike','1d','demo','demo',100,0,'setup_quality','2026-07-30T14:00:00Z');result,bars=app.engine.run(req,threading.Event());bundle=export_handoff(Path(td)/'handoff',result,bars,app.version)
   (bundle/'bars'/'INJECTED.json').write_text('{"symbol":"INJECTED","bars":[]}',encoding='utf-8')
   with self.assertRaisesRegex(ValueError,'bundle file set mismatch'): load_handoff(bundle)


 def test_setup_pack_exports_actual_matched_setup_identity(self):
  with tempfile.TemporaryDirectory() as td:
   app=AppContext(ROOT,Path(td),'test',True);req=ScanRequest('opportunity_radar','1d','demo','demo',100,0,'setup_quality','2026-07-30T14:00:00Z');result,bars=app.engine.run(req,threading.Event());bundle=export_handoff(Path(td)/'handoff',result,bars,app.version);loaded=load_handoff(bundle)
   self.assertTrue(loaded['event_windows'])
   self.assertTrue(all(event.setup_id!='opportunity_radar' for event in loaded['event_windows']))
   expected={(row['symbol'],row['matched_setup_id'],row['matched_setup_version']) for row in result['rows']}
   actual={(event.symbol,event.setup_id,event.setup_version) for event in loaded['event_windows']}
   self.assertEqual(actual,expected)
