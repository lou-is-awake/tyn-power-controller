"""Offline authoritative HA Recorder profile and isolated worker regressions."""
import json,sqlite3,threading,time,unittest
from datetime import datetime,timedelta
from zoneinfo import ZoneInfo
from transport import Supervisor
from services import AuthoritativeProfile,compile_base
from runtime import stamp,iso,dt
from native import fixture
from test_native_qualification import install_initial_states
from ha_app import build_runtime
from test_ha_app import fixture_options,backend_states,FakeSupervisorHTTP,FakeWS

T=int(stamp('2026-12-04T12:00:00+11:00'))
ROLES={'load':'sensor.example_total_load','ac':'sensor.example_ac','ev_power':'sensor.example_ev_power'}

def bounds(end_iso):
    end=datetime.fromisoformat(end_iso).replace(tzinfo=ZoneInfo('Australia/Sydney'))
    return (int((end-timedelta(days=7)).timestamp()),int(end.timestamp()))

def metadata():
    return [dict(statistic_id=entity,source='recorder',unit_class='power',has_mean=True,mean_type=1,
                 statistics_unit_of_measurement='W' if role=='load' else 'kW',
                 display_unit_of_measurement='kW' if role=='load' else 'W') for role,entity in ROLES.items()]

def rows(start,end):
    return {ROLES[role]:[dict(start=t*1000,end=(t+3600)*1000,mean=(.812+dt(t).hour/1000 if role=='load' else .212 if role=='ac' else .3))
                        for t in range(start,end,3600)] for role in ROLES}

class RecorderWS:
    def __init__(self,meta,stats):self.meta=meta;self.stats=stats;self.sent=[]
    def __enter__(self):self.queue=[{'type':'auth_required'}];return self
    def __exit__(self,*exc):pass
    def send(self,raw):
        packet=json.loads(raw);self.sent.append(packet)
        if packet['type']=='auth':self.queue.append({'type':'auth_ok'})
        elif packet['type']=='recorder/get_statistics_metadata':self.queue.append({'id':1,'type':'result','success':True,'result':self.meta})
        elif packet['type']=='recorder/statistics_during_period':self.queue.append({'id':2,'type':'result','success':True,'result':self.stats})
        else:raise AssertionError('unexpected websocket request')
    def recv(self,timeout):
        if timeout>8:raise AssertionError('unbounded timeout')
        return json.dumps(self.queue.pop(0))

def client(ws,roles=ROLES,write=False):
    return Supervisor({},ROLES.values(),http=lambda *_a,**_k:None,ws=lambda:ws,token='synthetic',write_enabled=write,profile_roles=roles)

class RecorderProfileTests(unittest.TestCase):
    def test_production_flag_only_enables_read_only_profile_worker(self):
        options,native,_=fixture_options(control=False);options['legacy_bindings']='{}'
        http=FakeSupervisorHTTP(backend_states(time.time(),native))
        default=build_runtime(options,path=':memory:',token='test-token',http=http,ws=FakeWS)
        try:self.assertFalse(hasattr(default,'profile_worker'))
        finally:default.stop()
        actual=build_runtime(options,path=':memory:',token='test-token',http=http,ws=FakeWS,profile_enabled=True)
        try:
            self.assertIs(actual.profile_worker.reader.__self__,actual.peer.core)
            self.assertIsNone(actual.peer.core.gateway)
            self.assertFalse(actual.peer.core.write_enabled)
            self.assertEqual(actual.peer.core._profile_roles,{k:native[k] for k in ('load','ac')})
        finally:actual.stop()

    def test_exact_three_bound_role_metadata_and_normalized_power(self):
        start,end=bounds('2026-12-04T00:00:00');ws=RecorderWS(metadata(),rows(start,end))
        data=client(ws).profile_hourly_statistics(start,end)
        self.assertEqual(len(data['home_ex_ev']),168)
        self.assertEqual(compile_base(data['home_ex_ev'],data['ac'],end),tuple((312+n)/1000 for n in range(24)))
        self.assertEqual(ws.sent[1],{'id':1,'type':'recorder/get_statistics_metadata','statistic_ids':list(ROLES.values())})
        self.assertEqual(ws.sent[2],{'id':2,'type':'recorder/statistics_during_period','statistic_ids':list(ROLES.values()),'start_time':iso(start),'end_time':iso(end),'period':'hour','types':['mean'],'units':{'power':'kW'}})
        self.assertEqual(len(ws.sent),3)

    def test_dst_167_and_169_complete_local_hours(self):
        for day,hours in [('2026-10-05T00:00:00',167),('2026-04-06T00:00:00',169)]:
            start,end=bounds(day);self.assertEqual((end-start)//3600,hours)
            ws=RecorderWS(metadata(),rows(start,end));data=client(ws).profile_hourly_statistics(start,end)
            self.assertEqual(len(data['home_ex_ev']),hours)
            self.assertEqual(compile_base(data['home_ex_ev'],data['ac'],end),tuple((312+n)/1000 for n in range(24)))

    def test_optional_absent_ev_uses_total_load_and_rejects_unbound_requests(self):
        start,end=bounds('2026-12-04T00:00:00');ws=RecorderWS(metadata(),rows(start,end))
        absent={'load':ROLES['load'],'ac':ROLES['ac']}
        ws2=RecorderWS([x for x in metadata() if x['statistic_id'] in absent.values()],{k:v for k,v in rows(start,end).items() if k in absent.values()})
        data=client(ws2,absent).profile_hourly_statistics(start,end)
        self.assertEqual(compile_base(data['home_ex_ev'],data['ac'],end),tuple((612+n)/1000 for n in range(24)))
        self.assertEqual(ws2.sent[1]['statistic_ids'],list(absent.values()))
        self.assertEqual(ws2.sent[2]['statistic_ids'],list(absent.values()))
        with self.assertRaises(PermissionError):client(ws,dict(ROLES,ev_power='sensor.unbound'))
        with self.assertRaises(PermissionError):client(ws,write=True)
        with self.assertRaises(PermissionError):client(ws,roles=None).profile_hourly_statistics(start,end)
        self.assertEqual(ws.sent,[])

    def test_incomplete_invalid_metadata_or_statistics_reject_entire_profile(self):
        start,end=bounds('2026-12-04T00:00:00')
        for modify in [lambda m,r:m.pop(),lambda m,r:m[0].update(source='external'),lambda m,r:m[0].update(unit_class='energy'),lambda m,r:m[0].update(statistics_unit_of_measurement='Wh'),lambda m,r:m[0].update(has_mean=False),lambda m,r:r[ROLES['ev_power']].pop(),lambda m,r:r[ROLES['load']][0].update(mean=None),lambda m,r:r[ROLES['ac']][0].update(start=start*1000+1),lambda m,r:r[ROLES['ac']][0].update(mean=True),lambda m,r:r.update({'sensor.extra':[]})]:
            m=metadata();r=rows(start,end);modify(m,r)
            with self.assertRaises(ValueError):client(RecorderWS(m,r)).profile_hourly_statistics(start,end)
        data=rows(start,end)
        for item in data[ROLES['ev_power']]:item['mean']=0
        self.assertEqual(len(client(RecorderWS(metadata(),data)).profile_hourly_statistics(start,end)['ac']),168)

class WorkerTests(unittest.TestCase):
    def wait_result(self,worker,start,end):
        limit=time.monotonic()+2
        while time.monotonic()<limit:
            status,profile=worker.request(start,end)
            if status!='pending':return status,profile
            time.sleep(.001)
        self.fail('profile worker did not finish')

    def setup_worker(self,reader):
        worker=AuthoritativeProfile(reader);stopped=threading.Event();thread=threading.Thread(target=worker.run,args=(stopped,))
        thread.start()
        def stop():stopped.set();worker.requested.set();thread.join(2);self.assertFalse(thread.is_alive())
        self.addCleanup(stop)
        return worker

    def test_fetch_is_off_lock_and_retries_only_on_fresh_connection(self):
        calls=[];allow=threading.Event();entered=threading.Event()
        def reader(start,end):calls.append((start,end));entered.set();allow.wait(1);raise ValueError('synthetic gap')
        worker=self.setup_worker(reader);worker.new_connection();start,end=bounds('2026-12-04T00:00:00')
        self.assertEqual(worker.request(start,end),('pending',None));self.assertTrue(entered.wait(1))
        # Result handoff lock cannot be held by a blocked remote fetch.
        for _ in range(10):self.assertEqual(worker.request(start,end),('pending',None))
        allow.set();self.assertEqual(self.wait_result(worker,start,end),('failed',None))
        self.assertEqual(len(calls),1)
        for _ in range(10):self.assertEqual(worker.request(start,end),('failed',None))
        worker.disconnected();worker.new_connection()
        self.assertEqual(self.wait_result(worker,start,end),('failed',None));self.assertEqual(len(calls),2)
        self.assertEqual(self.wait_result(worker,start+86400,end+86400),('failed',None));self.assertEqual(len(calls),3)

    def test_generation_discards_old_inflight_result(self):
        entered=threading.Event();allow=threading.Event();calls=[]
        def reader(start,end):
            calls.append(1)
            if len(calls)==1:entered.set();allow.wait(1)
            return {'home_ex_ev':[{'start':iso(t),'mean':9.0 if len(calls)==1 else .512} for t in range(start,end,3600)],'ac':[{'start':iso(t),'mean':.212} for t in range(start,end,3600)]}
        worker=self.setup_worker(reader);worker.new_connection();start,end=bounds('2026-12-04T00:00:00')
        worker.request(start,end);self.assertTrue(entered.wait(1));worker.disconnected();worker.new_connection()
        worker.request(start,end);allow.set()
        self.assertEqual(self.wait_result(worker,start,end),('ready',(.312,)*24));self.assertEqual(len(calls),2)

    def test_runtime_rolls_back_and_reapplies_staged_profile_without_refetch(self):
        endpoint,app=fixture(T);self.addCleanup(app.stop);app.safety_heartbeat.stop();install_initial_states(endpoint,app)
        start,end=bounds('2026-12-04T00:00:00');calls=[]
        def reader(a,b):
            calls.append((a,b));return {'home_ex_ev':[{'start':iso(t),'mean':.512} for t in range(int(a),int(b),3600)],'ac':[{'start':iso(t),'mean':.212} for t in range(int(a),int(b),3600)]}
        worker=self.setup_worker(reader);app.profile_worker=worker
        previous=tuple(app.local.l['profile_kw']);previous_end=app.local.l['profile_window_end']
        # A production-enabled profile must never query the local telemetry
        # store even when the authoritative result is pending or unavailable.
        local_stats=app.peer.stats
        def stats(period,*args):
            if period=='hour':raise AssertionError('local profile used')
            return local_stats(period,*args)
        app.peer.stats=stats
        app.connect(reconcile_safe=False);self.assertEqual(self.wait_result(worker,start,end),('ready',(.312,)*24))
        original=app.peer.elevated_buckets
        def fail_once():app.peer.elevated_buckets=original;raise sqlite3.OperationalError('synthetic rollback')
        app.peer.elevated_buckets=fail_once;app.peer.t=T+15;app.wake({})
        self.assertEqual(tuple(app.local.l['profile_kw']),previous);self.assertEqual(app.local.l['profile_window_end'],previous_end)
        app.peer.t=T+30;app.wake({});self.assertEqual(tuple(app.local.l['profile_kw']),(.312,)*24)
        self.assertEqual(app.local.l['profile_window_end'],end);self.assertEqual(len(calls),1)
        app.peer.t=T+45;app.wake({});self.assertEqual(len(calls),1)

    def test_runtime_failure_keeps_dated_profile_and_reconnect_restores_from_recorder(self):
        endpoint,app=fixture(T);self.addCleanup(app.stop);app.safety_heartbeat.stop();install_initial_states(endpoint,app)
        start,end=bounds('2026-12-04T00:00:00');calls=[]
        def reader(a,b):
            calls.append((a,b))
            if len(calls)==1:raise ValueError('synthetic incomplete coverage')
            return {'home_ex_ev':[{'start':iso(t),'mean':.512} for t in range(int(a),int(b),3600)],'ac':[{'start':iso(t),'mean':.212} for t in range(int(a),int(b),3600)]}
        worker=self.setup_worker(reader);app.profile_worker=worker
        previous=tuple(app.local.l['profile_kw']);previous_end=app.local.l['profile_window_end']
        app.connect(reconcile_safe=False);self.assertEqual(self.wait_result(worker,start,end),('failed',None))
        app.peer.t=T+15;app.wake({});self.assertEqual(tuple(app.local.l['profile_kw']),previous)
        self.assertEqual(app.local.l['profile_window_end'],previous_end);self.assertIn('profile',app.errors)
        app.peer.t=T+30;app.wake({});self.assertEqual(len(calls),1)
        app.disconnect();app.peer.t=T+45;app.connect(reconcile_safe=False)
        self.assertEqual(self.wait_result(worker,start,end),('ready',(.312,)*24))
        app.peer.t=T+60;app.wake({});self.assertEqual(len(calls),2)
        self.assertEqual(app.local.l['profile_window_end'],end);self.assertEqual(tuple(app.local.l['profile_kw']),(.312,)*24)
        self.assertNotIn('profile',app.errors)

    def test_current_dated_complete_profile_needs_no_new_query(self):
        endpoint,app=fixture(T,synthetic_history=True);self.addCleanup(app.stop);app.safety_heartbeat.stop();install_initial_states(endpoint,app)
        calls=[];worker=self.setup_worker(lambda *a:calls.append(a));app.profile_worker=worker
        app.connect(reconcile_safe=False);app.profile(T+15)
        self.assertFalse(worker.requested.is_set());self.assertEqual(calls,[])

if __name__=='__main__':unittest.main()
