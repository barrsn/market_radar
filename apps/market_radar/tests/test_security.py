import json,tempfile,threading,unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen
from backend.server import AppContext,Server,Handler

ROOT=Path(__file__).resolve().parents[1]
class SecurityTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.app=AppContext(ROOT,Path(self.tmp.name),'test',True)
        self.server=Server(('127.0.0.1',0),Handler,self.app);self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.base=f'http://127.0.0.1:{self.server.server_port}'
    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.tmp.cleanup()
    def test_order_endpoint_absent(self):
        with self.assertRaises(HTTPError) as cm: urlopen(self.base+'/api/orders')
        self.assertEqual(cm.exception.code,404)
    def test_security_headers_present(self):
        with urlopen(self.base+'/') as response:
            self.assertEqual(response.headers['X-Frame-Options'],'DENY')
            self.assertIn("default-src 'self'",response.headers['Content-Security-Policy'])
    def test_path_traversal_not_served(self):
        with self.assertRaises(HTTPError) as cm: urlopen(self.base+'/../VERSION')
        self.assertEqual(cm.exception.code,404)
