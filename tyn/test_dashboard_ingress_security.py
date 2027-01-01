"""Ingress peer and subpath regressions for the native dashboard."""
import json,threading,unittest
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.parse import urljoin
from urllib.request import Request,urlopen
from dashboard import dashboard_html,make_handler,SUPERVISOR_INGRESS_PEER

class IngressSecurityTests(unittest.TestCase):
    def test_relative_api_urls_resolve_under_non_root_ingress_prefix(self):
        html=dashboard_html('test-csrf-token-'+('x'*24)).decode()
        self.assertIn("fetch('./api/state'",html)
        self.assertIn("fetch('./api/action'",html)
        self.assertNotIn("fetch('/api/state'",html)
        self.assertNotIn("fetch('/api/action'",html)
        prefix='http://ha.example.invalid/api/hassio_ingress/private-token/'
        self.assertEqual(urljoin(prefix,'./api/state'),prefix+'api/state')
        self.assertEqual(urljoin(prefix,'./api/action'),prefix+'api/action')

    def test_loopback_and_spoofed_forwarded_peer_are_denied_before_csrf(self):
        csrf='offline-test-csrf-token-0123456789abcd'
        calls=[]
        handler=make_handler(lambda:{'ready':True},lambda a,p:calls.append((a,p)) or 'ok',csrf)
        server=ThreadingHTTPServer(('127.0.0.1',0),handler)
        server._tyn_test_peer_override=None
        worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
        url=f'http://127.0.0.1:{server.server_port}'
        try:
            for path in ('/','/api/state'):
                req=Request(url+path,headers={'X-Forwarded-For':SUPERVISOR_INGRESS_PEER})
                with self.assertRaises(HTTPError) as err:urlopen(req,timeout=2)
                self.assertEqual(err.exception.code,403)
            body=json.dumps({'action':'release','payload':{}}).encode()
            req=Request(url+'/api/action',data=body,method='POST',headers={
                'Content-Type':'application/json','X-App-CSRF':csrf,'X-Forwarded-For':SUPERVISOR_INGRESS_PEER})
            with self.assertRaises(HTTPError) as err:urlopen(req,timeout=2)
            self.assertEqual(err.exception.code,403)
            self.assertEqual(calls,[])
        finally:
            server.shutdown();worker.join(timeout=2);server.server_close()

    def test_supervisor_peer_test_seam_allows_state_and_valid_action(self):
        csrf='offline-test-csrf-token-0123456789abcd'; calls=[]
        handler=make_handler(lambda:{'ready':True},lambda a,p:calls.append((a,p)) or 'accepted',csrf)
        server=ThreadingHTTPServer(('127.0.0.1',0),handler)
        # Test-only server attribute stands in for the fixed Supervisor TCP peer.
        # No app option, HTTP header, or production entrypoint can set this value.
        server._tyn_test_peer_override=SUPERVISOR_INGRESS_PEER
        worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
        url=f'http://127.0.0.1:{server.server_port}'
        try:
            self.assertEqual(json.loads(urlopen(url+'/api/state',timeout=2).read()),{'ready':True})
            body=json.dumps({'action':'release','payload':{}}).encode()
            req=Request(url+'/api/action',data=body,method='POST',headers={'Content-Type':'application/json','X-App-CSRF':csrf})
            with urlopen(req,timeout=2) as response:
                self.assertEqual(response.status,202)
            self.assertEqual(calls,[('release',{})])
        finally:
            server.shutdown();worker.join(timeout=2);server.server_close()

    def test_state_exception_returns_only_redacted_stage_and_type(self):
        csrf='offline-test-csrf-token-0123456789abcd'
        def broken_snapshot():
            raise RuntimeError('private entity and database details must not be exposed')
        server=ThreadingHTTPServer(('127.0.0.1',0),make_handler(
            broken_snapshot,lambda a,p:'unused',csrf))
        server._tyn_test_peer_override=SUPERVISOR_INGRESS_PEER
        worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
        try:
            with self.assertRaises(HTTPError) as err:
                urlopen(f'http://127.0.0.1:{server.server_port}/api/state',timeout=2)
            self.assertEqual(err.exception.code,503)
            body=json.loads(err.exception.read())
            self.assertEqual(body,{'error':'app state unavailable','diagnostic':
                {'stage':'snapshot','exception_type':'RuntimeError'}})
            self.assertNotIn('private entity',str(body))
            self.assertNotIn('database details',str(body))
        finally:
            server.shutdown();worker.join(timeout=2);server.server_close()

    def test_state_json_encoding_failure_is_distinguished_without_value_disclosure(self):
        csrf='offline-test-csrf-token-0123456789abcd'
        server=ThreadingHTTPServer(('127.0.0.1',0),make_handler(
            lambda:{'value':object()},lambda a,p:'unused',csrf))
        server._tyn_test_peer_override=SUPERVISOR_INGRESS_PEER
        worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
        try:
            with self.assertRaises(HTTPError) as err:
                urlopen(f'http://127.0.0.1:{server.server_port}/api/state',timeout=2)
            self.assertEqual(err.exception.code,503)
            body=json.loads(err.exception.read())
            self.assertEqual(body,{'error':'app state unavailable','diagnostic':
                {'stage':'json_encode','exception_type':'TypeError'}})
        finally:
            server.shutdown();worker.join(timeout=2);server.server_close()

if __name__=='__main__': unittest.main()
