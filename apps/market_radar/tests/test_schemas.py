import json,unittest
from pathlib import Path
from backend.schemas import Bar,validate_bars,ScanRequest
ROOT=Path(__file__).resolve().parents[1]
class SchemaTests(unittest.TestCase):
 def test_schema_files_parse(self):
  for p in (ROOT/'schemas').glob('*.json'): self.assertIsInstance(json.loads(p.read_text()),dict)
 def test_duplicate_bars_rejected(self):
  b=Bar('2026-01-01T00:00:00Z',1,2,.5,1.5,10,False)
  with self.assertRaises(ValueError): validate_bars([b,b])
 def test_unknown_request_field_rejected(self):
  with self.assertRaises(ValueError): ScanRequest.from_dict({'setup_id':'nr4','timeframe':'1d','universe_id':'demo','x':1})
 def test_request_types_and_sort_are_fail_closed(self):
  from backend.schemas import ScanRequest
  base={'setup_id':'nr4','timeframe':'1d','universe_id':'demo'}
  for update in ({'result_limit':'10'},{'min_avg_volume':'0'},{'sort_by':'unknown'},{'as_of':123}):
   with self.subTest(update=update),self.assertRaises(ValueError): ScanRequest.from_dict({**base,**update})
 def test_classification_filter_fields_reject_non_string_and_blank_entries(self):
  base={'setup_id':'nr4','timeframe':'1d','universe_id':'demo'}
  for update in ({'sectors':[1]},{'sectors':['']},{'sectors':'Technology'},{'industries':[' ']},{'exchanges':[None]}):
   with self.subTest(update=update),self.assertRaises(ValueError): ScanRequest.from_dict({**base,**update})
 def test_classification_filter_fields_default_empty_and_are_trimmed(self):
  request=ScanRequest.from_dict({'setup_id':'nr4','timeframe':'1d','universe_id':'demo'})
  self.assertEqual((request.sectors,request.industries,request.exchanges),([],[],[]))
  request=ScanRequest.from_dict({'setup_id':'nr4','timeframe':'1d','universe_id':'demo','sectors':[' Technology ','Finance']})
  self.assertEqual(request.sectors,['Technology','Finance'])

