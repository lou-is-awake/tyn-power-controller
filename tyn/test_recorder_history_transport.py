"""Recorder transport is a bounded GET over explicit native bindings only."""
import json
from unittest import TestCase
from urllib.parse import parse_qs,urlsplit
from transport import Supervisor

class Response:
    status=200
    def read(self,n=-1):return json.dumps([[{'entity_id':'sensor.pv','state':'0','last_updated':'1970-01-01T00:30:00+00:00','attributes':{'unit_of_measurement':'W'}}]]).encode()

class Connection:
    def __init__(self,*a,**kw):self.calls=[]
    def request(self,*a):self.calls.append(a)
    def getresponse(self):return Response()
    def close(self):pass

class RecorderTransport(TestCase):
    def setUp(self):
        self.connections=[]
        def http(*a,**kw):
            c=Connection(*a,**kw);self.connections.append(c);return c
        self.client=Supervisor({},('sensor.pv',),http=http,ws=lambda:None,token='synthetic',history_enabled=True)

    def test_get_is_filtered_to_bound_entity_and_bounded_window(self):
        result=self.client.history(['sensor.pv'],1800,2100)
        self.assertIn('sensor.pv',result)
        method,path,body,headers=self.connections[0].calls[0]
        self.assertEqual(method,'GET')
        parsed=urlsplit(path)
        self.assertTrue(parsed.path.startswith('/core/api/history/period/'))
        q=parse_qs(parsed.query)
        self.assertEqual(q['filter_entity_id'],['sensor.pv'])
        self.assertEqual(q['significant_changes_only'],['0'])
        self.assertEqual(body,None)

    def test_arbitrary_entity_and_overlong_window_rejected_before_network(self):
        with self.assertRaises(PermissionError):self.client.history(['sensor.secret'],0,300)
        with self.assertRaises(ValueError):self.client.history(['sensor.pv'],0,6*3600+1)
        self.assertEqual(self.connections,[])

    def test_disabled_explicitly_denies_history_before_network(self):
        self.client.history_enabled=False
        with self.assertRaises(PermissionError):self.client.history(['sensor.pv'],1800,2100)
        self.assertEqual(self.connections,[])

    def test_out_of_window_and_unordered_rows_rejected(self):
        self.client._http=lambda *a,**kw:Connection(*a,**kw)
        with self.assertRaises(ValueError):self.client.history(['sensor.pv'],1801,2100)
