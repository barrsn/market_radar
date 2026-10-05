import tempfile, threading, time, unittest
from pathlib import Path

from backend.market_data import DemoProvider
from backend.schemas import ScanRequest
from backend.server import AppContext

ROOT=Path(__file__).resolve().parents[1]

class SlowProvider:
    provider_id="slow"
    def __init__(self,delegate): self.delegate=delegate
    def fetch_bars(self,*args,**kwargs):
        time.sleep(.03)
        return self.delegate.fetch_bars(*args,**kwargs)

class TimeoutTests(unittest.TestCase):
    def test_symbol_timeout_is_visible_and_isolated(self):
        with tempfile.TemporaryDirectory() as td:
            app=AppContext(ROOT,Path(td),"test",True)
            app.providers["demo"]=SlowProvider(DemoProvider(ROOT/"fixtures/demo-bars.json"))
            app.engine.providers=app.providers
            app.engine.config["scanner"]["symbol_timeout_seconds"]=.01
            req=ScanRequest("nr4","1d","demo","demo",100,0,"setup_quality","2026-07-30T14:00:00Z")
            result,_=app.engine.run(req,threading.Event())
            self.assertEqual(result["status"],"partial")
            self.assertTrue(result["failures"])
            self.assertTrue(all(x["code"]=="symbol_timeout" for x in result["failures"]))
            self.assertEqual(result["matched_count"],0)
