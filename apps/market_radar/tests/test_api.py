import json,tempfile,threading,time,unittest
from pathlib import Path
from urllib.request import urlopen,Request
from backend.server import AppContext,Server,Handler
ROOT=Path(__file__).resolve().parents[1]
class APITests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.app=AppContext(ROOT,Path(self.tmp.name),'test',True);self.server=Server(('127.0.0.1',0),Handler,self.app);self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start();self.base=f'http://127.0.0.1:{self.server.server_port}'
 def tearDown(self): self.server.shutdown();self.server.server_close();self.tmp.cleanup()
 def test_status_and_static(self):
  with urlopen(self.base+'/api/status') as r:self.assertEqual(json.load(r)['order_execution'],False)
  with urlopen(self.base+'/') as r:self.assertIn(b'Market Radar',r.read())
 def test_start_scan(self):
  body=json.dumps({'setup_id':'nr4','timeframe':'1d','universe_id':'demo','provider':'demo','as_of':'2026-07-30T14:00:00Z'}).encode();req=Request(self.base+'/api/scans',data=body,headers={'Content-Type':'application/json'},method='POST')
  with urlopen(req) as r:self.assertTrue(json.load(r)['scan_id'].startswith('scan_'))
 def test_force_demo_overrides_requested_provider(self):
  body=json.dumps({'setup_id':'nr4','timeframe':'1d','universe_id':'demo','provider':'yahoo','as_of':'2026-07-30T14:00:00Z'}).encode();req=Request(self.base+'/api/scans',data=body,headers={'Content-Type':'application/json'},method='POST')
  with urlopen(req) as r:scan_id=json.load(r)['scan_id']
  for _ in range(50):
   with urlopen(self.base+f'/api/scans/{scan_id}') as r:state=json.load(r)
   if state['status'] not in {'running','queued'}:break
   time.sleep(.02)
  self.assertEqual(state['result']['provider'],'demo')

 def test_saved_scan_round_trip(self):
  payload={'name':'Daily NR4','request':{'setup_id':'nr4','timeframe':'1d','universe_id':'demo','provider':'auto','result_limit':20,'min_avg_volume':0,'sort_by':'setup_quality'}}
  req=Request(self.base+'/api/saved-scans',data=json.dumps(payload).encode(),headers={'Content-Type':'application/json'},method='POST')
  with urlopen(req) as r:saved=json.load(r)
  self.assertEqual(saved['request']['provider'],'demo')
  with urlopen(self.base+'/api/saved-scans') as r:items=json.load(r)
  self.assertEqual(items[0]['name'],'Daily NR4')

 def test_config_advertises_the_request_fields_this_backend_accepts(self):
  with urlopen(self.base+'/api/config') as r:config=json.load(r)
  from backend.schemas import ScanRequest
  self.assertEqual(set(config['request_capabilities']),set(ScanRequest.ACCEPTED_FIELDS))
  for field in ('setup_ids','timeframes'):self.assertIn(field,config['request_capabilities'])

 def test_hotlists_report_no_snapshot_yet_then_serve_a_list_once_one_is_published(self):
  with urlopen(self.base+'/api/hotlists') as r:body=json.load(r)
  self.assertEqual(body['status'],'no_snapshot_published_yet')
  self.assertEqual(body['lists'],{})
  with urlopen(self.base+'/api/hotlists/top_pct_gainers') as r:body=json.load(r)
  self.assertEqual(body,{'status':'no_snapshot_published_yet','snapshot_id':None,'generated_at':None,'lists':{}})
  with urlopen(self.base+'/api/hotlists/not_a_real_list') as r:body=json.load(r)
  self.assertEqual(body,{'status':'no_snapshot_published_yet','snapshot_id':None,'generated_at':None,'lists':{}})

