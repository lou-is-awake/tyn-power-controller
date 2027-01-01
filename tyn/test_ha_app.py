"""Offline integration tests for the production HA/Supervisor composition root."""
import json, unittest
import tempfile, os
from datetime import datetime,timedelta
from zoneinfo import ZoneInfo
from ha_app import build_runtime, parse_options
from dashboard import NativeDashboardRuntime
from native import NATIVE
from runtime import example_inputs, eid, row, stamp, iso
from runtime_types import MODES

class FakeSupervisorHTTP:
    def __init__(self, states): self.states=states; self.calls=[]; self.reply=None
    def __call__(self, host, port, timeout):
        if (host,port)!=("supervisor",80) or timeout>4: raise AssertionError('API boundary')
        return self
    def request(self, method, path, body, headers):
        self.calls.append((method,path,headers.get('Authorization')))
        if headers.get('Authorization')!='Bearer test-token': raise PermissionError('bad token')
        if method=='GET' and path.startswith('/core/api/states/'):
            self.reply=self.states[path.rsplit('/',1)[1]]
        elif method=='POST' and path.startswith('/core/api/services/mqtt/publish'):
            self.reply=[]; self.calls[-1]=(method,path,json.loads(body))
        elif method=='POST' and path.startswith('/core/api/services/notify/send_message'):
            self.reply=[]; self.calls[-1]=(method,path,json.loads(body))
        elif method=='POST' and path.startswith('/core/api/services/'):
            data=json.loads(body); eid=data['entity_id']
            if path.endswith('/select_option'):
                self.states[eid]['state']=data['option']
            elif path.endswith('/set_value'):
                self.states[eid]['state']=str(data['value'])
            else: raise PermissionError('service')
            self.reply=[]
        else: raise PermissionError('path')
    def getresponse(self): return self
    status=200
    def read(self, n): return json.dumps(self.reply).encode()
    def close(self): pass

class FakeWS:
    def __init__(self): self.messages=[]; self.queue=[]
    def __enter__(self): self.queue=[{'type':'auth_required'}]; return self
    def __exit__(self,*args): pass
    def send(self, raw):
        m=json.loads(raw); self.messages.append(m)
        if m.get('type')=='auth': self.queue.append({'type':'auth_ok'})
        elif m.get('type')=='subscribe_events': self.queue.append({'type':'result','id':m['id'],'success':True})
        else: raise PermissionError('unexpected WS request')
    def recv(self, timeout):
        if self.queue: return json.dumps(self.queue.pop(0))
        raise EOFError

def fixture_options(control=False):
    native={}
    for key in NATIVE:
        domain='weather' if key in {'bom','fallback'} else ('switch' if key=='remote' else 'select' if key=='field' else 'number' if key=='backup' else 'sensor')
        native[key]=f'{domain}.example_{key}'
    c={k:f'{"select" if k=="mode" else "number"}.example_{k}' for k in ('mode','export','pcs','charge','discharge','backup')}
    legacy={k: ('input_datetime' if k.endswith('_start') or k in {'session_start','ev_end'} else
                'input_boolean' if k in {'glide','evening','heating','cooling','ev','shade','adaptive','active','manual_heat','manual_cool','sustain'} else
                'input_select' if k in {'continuation','phase','ev_method','ev_start_time'} else
                'input_text' if k in {'profile','shaded','raw','observed','elevated_event'} else 'input_number')+'.example_'+k
            for k in __import__('ha_app').LEGACY_KEYS}
    return {'app_mode':'commissioning' if control else 'observe_only',
            'ownership_handover_verified':bool(control),
            'native_bindings':json.dumps(native),
            'control_bindings':json.dumps(c if control else {}),
            'legacy_bindings':json.dumps(legacy),
            'ev_reporting_enabled':False,'legacy_notifications_retired':False,'notify_service':''}, native, c

def backend_states(t,native,c=None):
    demo,_,_,_=example_inputs(t); states={}
    for k,e in native.items():
        if k=='voltage': states[e]=dict(row(t,230,'V'),entity_id=e)
        elif k=='grid_power': states[e]=dict(row(t,0,'W'),entity_id=e)
        else: states[e]=dict(demo.states[eid(k)],entity_id=e)
    # The only shading geometry source is HA's built-in home zone, read once
    # through the normal authenticated read-only Supervisor API.
    states['zone.home']={'entity_id':'zone.home','state':'home','attributes':
                         {'latitude':-34.0,'longitude':151.0},
                         'last_updated':'2026-12-29T01:00:00+00:00'}
    if c:
        vals={'mode':MODES['sell'],'export':'10','pcs':'12','charge':'16.8','discharge':'19.2','backup':'15'}
        units={'mode':None,'export':'kW','pcs':'kW','charge':'kW','discharge':'kW','backup':'%'}
        for k,e in c.items():
            states[e]={'entity_id':e,'state':vals[k],'attributes':({} if units[k] is None else {'unit_of_measurement':units[k]}),'last_updated':'2026-12-29T01:00:00+00:00'}
    # Synthetic helper snapshot exercises the real migration compilers without
    # carrying any household identifiers or private historical values.
    legacy={k: 'input_datetime.example_'+k if k.endswith('_start') or k in {'session_start','ev_end'} else
            'input_boolean.example_'+k if k in {'glide','evening','heating','cooling','ev','shade','adaptive','active','manual_heat','manual_cool','sustain'} else
            'input_select.example_'+k if k in {'continuation','phase','ev_method','ev_start_time'} else
            'input_text.example_'+k if k in {'profile','shaded','raw','observed','elevated_event'} else 'input_number.example_'+k
            for k in __import__('ha_app').LEGACY_KEYS}
    values={'a_start':'00:00:00','a_reserve':'15','b_start':'07:30:00','b_reserve':'5','c_start':'17:00:00','c_reserve':'15',
            'glide':'on','cutoff':'20','negative':'-0.01','spike':'1','evening':'off','heating':'off','cooling':'off','ev':'off',
            'ev_start':'2026-12-29T10:00:00+11:00','ev_end':'2026-12-29T12:00:00+11:00','ev_kw':'7',
            'profile':json.dumps([400]*24),'shade':'off','adaptive':'off','shaded':'{}','raw':'{}','observed':'{}',
            'amps':'32','factor':'0.97','active':'off','meter':'0','session_start':'2026-12-29T00:00:00+11:00',
            'session_energy':'0','manual_heat':'off','manual_cool':'off','continuation':'None','phase':'Off',
            'sustain':'on','elevated_event':json.dumps({'v':1,'a':1,'s':t-600,'t':t-300,'e':25.,'q':0,'x':600,'m':0,'r':600.}),
            'ev_target_soc':'80','ev_start_soc':'20','ev_duration':'3.0','ev_energy_per_soc':'0.65',
            'ev_method':'energy','ev_start_time':'immediate'}
    for k,e in legacy.items():states[e]={'entity_id':e,'state':values[k],'last_updated':'2026-12-29T01:00:00+00:00','attributes':{}}
    return states

def run_once(app, ws_factory):
    try: app.peer.run(app,lambda: app.peer.t)
    except EOFError: pass

def valid_profile_seed(now=None):
    now=datetime.now(ZoneInfo('Australia/Sydney')) if now is None else datetime.fromtimestamp(now,ZoneInfo('Australia/Sydney'))
    end=(now.replace(hour=0,minute=0,second=0,microsecond=0)-timedelta(days=1))
    start=end-timedelta(days=7)
    completed=end+timedelta(hours=4)
    return {'schema':'tyn.load-profile.v1','window_start':start.isoformat(),
        'window_end':end.isoformat(),'completed_at':completed.isoformat(),
        'hourly_mean_kw':[round(.2+i*.01,3) for i in range(24)],
        'evidence':{'source':'recorder.get_statistics','hourly_records':168,
            'complete':True,'aligned':True,'trace_ref':'synthetic-ha-trace-001',
            'statistic_ids':{'home_ex_ev':'sensor.example_home_ex_ev','ac':'sensor.example_ac'},
            'formula':'max(0, home_ex_ev_mean_kw - max(0, ac_mean_kw - 0.012))'}}

class HAAppTests(unittest.TestCase):
    def test_optional_grid_power_ingest_is_chart_only_on_first_event(self):
        import tempfile,os
        t=stamp('2026-12-29T01:00:00+00:00');opts,native,_=fixture_options(False)
        states=backend_states(t,native)
        http=FakeSupervisorHTTP(states)
        grid_entity=native['grid_power']
        event_row=dict(row(t+1,1300,'W'),entity_id=grid_entity)
        class GridEventWS(FakeWS):
            def send(self,raw):
                message=json.loads(raw)
                super().send(raw)
                if message.get('type')=='subscribe_events':
                    self.queue.append({'type':'event','id':1,'event':{
                        'event_type':'state_changed','data':{
                            'entity_id':grid_entity,'new_state':event_row}}})
        with tempfile.TemporaryDirectory() as td:
            app=build_runtime(opts,path=os.path.join(td,'state.sqlite3'),token='test-token',
                              http=http,ws=GridEventWS)
            try:
                with self.assertRaises(EOFError):app.peer.run(app,lambda:t+1)
                self.assertEqual(app.peer.grid_power['state'],'1300')
                self.assertNotIn('grid_power',app.source.ids)
                stored=app.j.db.execute(
                    "SELECT value FROM chart_samples WHERE role='grid_power' AND source_at=?",
                    (float(t+1),)).fetchone()
                self.assertIsNone(stored)
                self.assertEqual(app.j.db.execute("SELECT COUNT(*) FROM chart_samples WHERE role='grid_power'").fetchone()[0],0)
                self.assertEqual(app.ctrl.dev.log,[])
            finally:app.stop()

    def test_native_root_reads_home_zone_once_for_legacy_pv_shading(self):
        import tempfile,os
        t=stamp('2026-12-29T01:00:00+00:00');opts,native,_=fixture_options(False)
        http=FakeSupervisorHTTP(backend_states(t,native))
        with tempfile.TemporaryDirectory() as td:
            app=build_runtime(opts,path=os.path.join(td,'state.sqlite3'),token='test-token',
                              http=http,ws=FakeWS)
            try:
                self.assertEqual((app.source.inputs.latitude_deg,app.source.inputs.longitude_deg),(-34.,151.))
                self.assertEqual(app.d.get('site_geometry_source'),'zone.home')
                self.assertEqual(sum(1 for method,path,_ in http.calls if method=='GET' and path=='/core/api/states/zone.home'),1)
                self.assertNotIn('zone.home',app.peer.ids.values())
                app.connect(reconcile_safe=False)
                self.assertEqual(NativeDashboardRuntime(app).state()['forecast_model']['site_geometry'],'zone.home')
            finally:app.stop()

    def test_missing_home_zone_fails_only_the_shade_adjustor(self):
        import tempfile,os
        import time
        t=time.time();opts,native,_=fixture_options(False)
        opts['legacy_bindings']='{}'
        states=backend_states(t,native);states['zone.home']['attributes']={'latitude':999.,'longitude':151.}
        http=FakeSupervisorHTTP(states)
        with tempfile.TemporaryDirectory() as td:
            app=build_runtime(opts,path=os.path.join(td,'state.sqlite3'),token='test-token',
                              http=http,ws=FakeWS)
            try:
                self.assertIsNone(app.source.inputs.latitude_deg)
                self.assertIsNone(app.source.inputs.longitude_deg)
                self.assertEqual(app.d.get('site_geometry_source'),'unavailable')
                from forecaster import Forecast
                self.assertEqual(Forecast(app.source.inputs,app.source.settings)._shade_factor(t),1.)
            finally:app.stop()

    def test_legacy_pv_adaptive_state_reaches_production_forecast_path(self):
        import time
        from datetime import datetime,timezone
        t=int(time.time());opts,native,_=fixture_options(False)
        states=backend_states(t,native)
        legacy=json.loads(opts['legacy_bindings'])
        poll=float(datetime.fromisoformat(states[native['poll']]['state']).timestamp())
        tick=int(t//300)*300
        state={'t':tick,'p':poll,'m':.7,'h':180,'s':0,'f':0,'a':0,'r':0,
               'q':1,'u':1,'g':t,'l':tick-300,'why':'usable','aW':700.0}
        states[legacy['shade']]['state']='on'
        states[legacy['adaptive']]['state']='on'
        states[legacy['shaded']]['state']=json.dumps(state)
        for day,key in enumerate(('today','tomorrow','third')):
            points=[]
            for n in range(48):
                start=t-600+(day*48+n)*1800
                points.append({'period_start':datetime.fromtimestamp(start,timezone.utc).isoformat(),
                               'pv_estimate':3.2})
            states[native[key]]['attributes']['detailedForecast']=points
        with tempfile.TemporaryDirectory() as td:
            app=build_runtime(opts,path=os.path.join(td,'tyn.sqlite3'),token='test-token',
                http=FakeSupervisorHTTP(states),ws=FakeWS)
            try:
                app.peer.t=t
                for role,entity in app.peer.ids.items():
                    current=states[entity]
                    if role=='voltage':app.peer.voltage=current
                    else:app.peer.states[eid(role)]=current
                app.connect(reconcile_safe=False)
                snap=app.source.physical_snapshot(tick)
                self.assertIsNotNone(snap)
                adjustment=snap['forecast_metadata']['pv_adjustment']
                self.assertTrue(adjustment['adaptive_qualified'])
                self.assertAlmostEqual(adjustment['raw_p50_kw'],3.2)
                self.assertAlmostEqual(adjustment['adaptive_reduction'],.7)
                expected=round(adjustment['raw_p50_kw']*adjustment['shade_factor']*
                               (1-adjustment['adaptive_reduction']),7)
                self.assertAlmostEqual(adjustment['effective_pv_kw'],expected,places=7)
                self.assertEqual(adjustment['adaptive_qualification'],'qualified')
                self.assertFalse(app.ctrl.armed)
                self.assertEqual(app.ctrl.dev.log,[])
            finally:app.stop()

    def test_dated_recorder_profile_seed_is_one_time_atomic_and_preserves_migrated_state(self):
        t=__import__('time').time(); opts,native,_=fixture_options(False)
        opts['legacy_bindings']='{}'
        with tempfile.TemporaryDirectory() as td:
            path=os.path.join(td,'state.sqlite3')
            initial=build_runtime(opts,path=path,token='test-token',http=FakeSupervisorHTTP(backend_states(t,native)),ws=FakeWS)
            try:
                initial.local.l['adaptive']=True
                initial.local.l['session_energy']=2.75
                initial.local.l['meter_baseline']=101.5
                initial.local.save()
                self.assertEqual(initial.source.inputs.load_profile_complete_days,0)
            finally:initial.stop()
            seed=valid_profile_seed(t)
            imported_opts=dict(opts,legacy_bindings='{}',profile_seed=json.dumps(seed))
            imported=build_runtime(imported_opts,path=path,token='test-token',http=FakeSupervisorHTTP(backend_states(t+60,native)),ws=FakeWS)
            try:
                local=imported.d['local']
                self.assertEqual(tuple(local['profile_kw']),tuple(seed['hourly_mean_kw']))
                self.assertEqual(local['profile_window_end'],__import__('migration').stamp(seed['window_end']))
                self.assertEqual(local['profile_as_of'],__import__('migration').stamp(seed['completed_at']))
                self.assertEqual(imported.source.inputs.load_profile_complete_days,7)
                self.assertEqual(local['profile_seed_receipt']['hourly_records'],168)
                self.assertTrue(local['adaptive'])
                self.assertEqual(local['session_energy'],2.75)
                self.assertEqual(local['meter_baseline'],101.5)
                self.assertFalse(imported.ctrl.armed)
                self.assertFalse(imported.control_enabled)
                self.assertFalse(any('/input_' in x[1] for x in imported.peer.requests))
            finally:imported.stop()
            # Same private config on restart is idempotent; removing legacy maps
            # cannot affect the app-owned profile or the other migrated state.
            restarted=build_runtime(imported_opts,path=path,token='test-token',http=FakeSupervisorHTTP(backend_states(t+120,native)),ws=FakeWS)
            try:
                self.assertEqual(tuple(restarted.d['local']['profile_kw']),tuple(seed['hourly_mean_kw']))
                self.assertEqual(restarted.source.inputs.load_profile_complete_days,7)
                self.assertTrue(restarted.d['local']['adaptive'])
                self.assertEqual(restarted.d['local']['session_energy'],2.75)
                self.assertFalse(restarted.ctrl.armed)
                self.assertEqual(restarted.j.db.execute('select count(*) from startup_migration').fetchone()[0],1)
            finally:restarted.stop()

    def test_profile_seed_rejects_bad_or_second_seed_without_overwriting_preferences(self):
        t=__import__('time').time();opts,native,_=fixture_options(False)
        seed=valid_profile_seed(t)
        bads=[]
        for update in (
            {'hourly_mean_kw':[.3]*23},
            {'window_end':'not-a-time'},
            {'evidence':dict(seed['evidence'],hourly_records=167)},
            {'evidence':dict(seed['evidence'],aligned=False)},
            {'evidence':dict(seed['evidence'],trace_ref='')},
            {'evidence':dict(seed['evidence'],statistic_ids=['sensor.example_home_ex_ev','sensor.example_ac'])},
            {'window_start':(datetime.fromisoformat(seed['window_start'])+timedelta(hours=1)).isoformat()},
            {'hourly_mean_kw':[.3]*23+[float('nan')]},
        ):
            bad=dict(seed);bad.update(update);bads.append(bad)
        for bad in bads:
            with self.subTest(bad=bad):
                opts_bad=dict(opts,legacy_bindings='{}',profile_seed=json.dumps(bad,allow_nan=True))
                with self.assertRaises(ValueError):parse_options(opts_bad)
        stale=valid_profile_seed(t)
        end=datetime.fromtimestamp(t,ZoneInfo('Australia/Sydney')).replace(hour=0,minute=0,second=0,microsecond=0)-timedelta(days=10)
        stale['window_end']=end.isoformat();stale['window_start']=(end-timedelta(days=7)).isoformat();stale['completed_at']=(end+timedelta(hours=4)).isoformat()
        opts_stale=dict(opts,legacy_bindings='{}',profile_seed=json.dumps(stale))
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaisesRegex(ValueError,'stale'):
                build_runtime(opts_stale,path=os.path.join(td,'stale.sqlite3'),token='test-token',http=FakeSupervisorHTTP(backend_states(t,native)),ws=FakeWS)
        future=valid_profile_seed(t);future['completed_at']=(datetime.fromtimestamp(t,ZoneInfo('Australia/Sydney'))+timedelta(hours=1)).isoformat()
        opts_future=dict(opts,legacy_bindings='{}',profile_seed=json.dumps(future))
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaisesRegex(ValueError,'future-dated'):
                build_runtime(opts_future,path=os.path.join(td,'future.sqlite3'),token='test-token',http=FakeSupervisorHTTP(backend_states(t,native)),ws=FakeWS)
        opts_seed=dict(opts,legacy_bindings='{}',profile_seed=json.dumps(seed))
        with tempfile.TemporaryDirectory() as td:
            path=os.path.join(td,'state.sqlite3')
            first=build_runtime(opts_seed,path=path,token='test-token',http=FakeSupervisorHTTP(backend_states(t,native)),ws=FakeWS)
            try:
                first.local.l['adaptive']=True;first.local.save()
            finally:first.stop()
            other=dict(seed);other['hourly_mean_kw']=[.9]*24
            different=dict(opts_seed,profile_seed=json.dumps(other))
            with self.assertRaisesRegex(ValueError,'already consumed'):
                build_runtime(different,path=path,token='test-token',http=FakeSupervisorHTTP(backend_states(t+60,native)),ws=FakeWS)
            check=build_runtime(dict(opts,legacy_bindings='{}'),path=path,token='test-token',http=FakeSupervisorHTTP(backend_states(t+120,native)),ws=FakeWS)
            try:
                self.assertTrue(check.d['local']['adaptive'])
                self.assertEqual(tuple(check.d['local']['profile_kw']),tuple(seed['hourly_mean_kw']))
            finally:check.stop()
    def test_configuration_requires_complete_inputs_and_verified_handover(self):
        t=stamp('2026-12-29T12:00:00+11:00')
        with self.assertRaises(ValueError): parse_options({'native_bindings':'{}'})
        opts,_,_=fixture_options(True); opts['ownership_handover_verified']=False
        with self.assertRaises(PermissionError): parse_options(opts)
        opts,native,_=fixture_options(False)
        partial=dict(native); partial.pop('fit')
        opts['native_bindings']=json.dumps(partial)
        with self.assertRaisesRegex(ValueError,r'missing \[fit\]'):
            parse_options(opts)
        def forbidden_http(*args, **kwargs):
            raise AssertionError('invalid aliases must fail before any Supervisor request')
        with self.assertRaisesRegex(ValueError,r'missing \[fit\]'):
            build_runtime(opts,path=':memory:',token='test-token',http=forbidden_http,ws=FakeWS)
        opts,native,control=fixture_options(True); control['backup']='number.other_backup'
        opts['control_bindings']=json.dumps(control)
        with self.assertRaisesRegex(ValueError,'same entity'): parse_options(opts)
        opts,native,_=fixture_options(False)
        opts['legacy_bindings']='{}'
        app=build_runtime(opts,path=':memory:',token='test-token',http=FakeSupervisorHTTP(backend_states(t,native)),ws=FakeWS)
        try:
            self.assertFalse(app.ctrl.armed)
            self.assertEqual(app.source.inputs.load_profile_complete_days,0)
            self.assertEqual(tuple(app.d['local']['profile_kw']),(0.0,)*24)
            self.assertFalse(app.d['local']['adaptive'])
            self.assertEqual(app.d['local']['migration_source'],'fresh_internal_defaults_v1')
        finally: app.stop()
        partial=dict(opts)
        legacy=dict(json.loads(partial['legacy_bindings']))
        legacy['glide']='input_boolean.example_glide'
        partial['legacy_bindings']=json.dumps(legacy)
        with self.assertRaisesRegex(ValueError,'legacy_bindings incomplete'):
            parse_options(partial)

    def test_optional_battery_power_proxy_binding_reaches_native_source(self):
        t=stamp('2026-12-29T12:00:00+11:00')
        opts,native,_=fixture_options(False)
        native['battery_power']='sensor.example_battery_power'
        opts['native_bindings']=json.dumps(native)
        app=build_runtime(opts,path=':memory:',token='test-token',
            http=FakeSupervisorHTTP(backend_states(t,native)),ws=FakeWS)
        try:
            self.assertEqual(app.peer.ids['battery_power'],native['battery_power'])
            self.assertIn('battery_power',app.source.ids)
            self.assertFalse(app.ctrl.armed)
        finally:app.stop()

    def test_observe_only_provider_reads_but_never_posts_or_reads_controls(self):
        t=stamp('2026-12-29T12:00:00+11:00'); opts,native,_=fixture_options(False)
        http=FakeSupervisorHTTP(backend_states(t,native))
        app=build_runtime(opts,path=':memory:',token='test-token',http=http,ws=FakeWS)
        try:
            run_once(app,FakeWS)
            self.assertFalse(app.control_enabled)
            self.assertFalse(app.ctrl.armed)
            self.assertEqual(NativeDashboardRuntime(app).capabilities(),[])
            with self.assertRaises(PermissionError): NativeDashboardRuntime(app).dispatch('arm',{})
            self.assertFalse([x for x in http.calls if '/services/select/' in x[1] or '/services/number/' in x[1]])
            self.assertTrue(all('/states/' in x[1] or x[1]=='/core/api/services/weather/get_forecasts?return_response' for x in http.calls))
        finally: app.stop()

    def test_handover_commissioning_uses_supervisor_safe_and_fresh_readback(self):
        t=stamp('2026-12-29T12:00:00+11:00'); opts,native,c=fixture_options(True)
        http=FakeSupervisorHTTP(backend_states(t,native,c))
        app=build_runtime(opts,path=':memory:',token='test-token',http=http,ws=FakeWS)
        try:
            run_once(app,FakeWS)
            self.assertTrue(app.control_enabled)
            self.assertFalse(app.ctrl.armed)
            self.assertEqual(app.ctrl.dev.read('mode'),'self')
            self.assertEqual(app.ctrl.dev.read('export'),0.0)
            writes=[x for x in http.calls if x[0]=='POST']
            self.assertTrue(writes)
            self.assertTrue(any('/select/select_option' in x[1] for x in writes))
            self.assertTrue(any('/number/set_value' in x[1] for x in writes))
        finally: app.stop()

    def test_commissioned_runtime_explicit_arm_and_release_use_same_gateway(self):
        t=stamp('2026-12-29T12:00:00+11:00'); opts,native,c=fixture_options(True)
        states=backend_states(t,native,c); http=FakeSupervisorHTTP(states)
        app=build_runtime(opts,path=':memory:',token='test-token',http=http,ws=FakeWS)
        try:
            for key,e in native.items():
                if key!='voltage': app.peer.states[eid(key)]=states[e]
            app.peer.states['sensor.voltage']=dict(row(t,230,'V'),entity_id='sensor.voltage')
            app.peer.t=t
            app.connect()
            self.assertFalse(app.ctrl.armed)
            app.ctrl.arm()
            self.assertTrue(app.ctrl.armed)
            app.ctrl.release()
            self.assertFalse(app.ctrl.armed)
            self.assertEqual(app.ctrl.dev.read('mode'),'self')
            self.assertEqual(app.ctrl.dev.read('export'),0.0)
        finally: app.stop()

    def test_first_start_migrates_settings_once_and_restart_never_restores_authority(self):
        t=stamp('2026-12-29T12:00:00+11:00'); opts,native,_=fixture_options(False)
        with tempfile.TemporaryDirectory() as td:
            path=os.path.join(td,'state.sqlite3')
            states=backend_states(t,native)
            first=build_runtime(opts,path=path,token='test-token',http=FakeSupervisorHTTP(states),ws=FakeWS)
            try:
                self.assertEqual(tuple(first.d['local']['profile_kw']),(.4,)*24)
                self.assertFalse(first.ctrl.armed)
                self.assertNotIn('manual_mode',first.d)
                self.assertFalse(first.d['local']['manual_heat'])
                self.assertFalse(first.d['local']['manual_cool'])
                self.assertTrue(first.d['local']['sustain'])
                self.assertEqual(first.d['local']['ev_target_soc'],80.)
                self.assertEqual(first.d['local']['ev_plan_method'],'energy')
                self.assertEqual(first.d['local']['elevated_event']['a'],1)
                state=NativeDashboardRuntime(first).state()
                form={x['key']:x['value'] for x in state['forms']['ev']}
                self.assertEqual(form['method'],'SOC')
                self.assertEqual(form['start_soc'],20.)
                self.assertEqual(form['target_soc'],80.)
                self.assertEqual(form['duration_hours'],3.)
                self.assertEqual(state['ev']['saved_plan_preferences']['energy_per_soc_kwh'],.65)
                self.assertEqual(first.j.db.execute('select count(*) from startup_migration').fetchone()[0],1)
                first.d['local']['adaptive']=True
                first.local.save()
            finally:first.stop()
            # Changed helper values cannot overwrite already committed learned
            # state at restart; all arm/manual/price state starts inert.
            states['input_boolean.example_adaptive']['state']='off'
            restart_opts=dict(opts,legacy_bindings='{}')
            restart_http=FakeSupervisorHTTP(backend_states(t,native))
            second=build_runtime(restart_opts,path=path,token='test-token',http=restart_http,ws=FakeWS)
            try:
                self.assertTrue(second.d['local']['adaptive'])
                self.assertTrue(second.d['local']['sustain'])
                self.assertEqual(second.d['local']['elevated_event']['a'],1)
                self.assertFalse(second.ctrl.armed)
                self.assertNotIn('manual_mode',second.d)
                self.assertEqual(second.j.db.execute('select count(*) from startup_migration').fetchone()[0],1)
                self.assertFalse(any('/input_' in x[1] for x in restart_http.calls))
            finally:second.stop()

    def test_optional_same_day_manual_ac_override_migrates_and_survives_restart_only_for_that_day(self):
        from unittest.mock import patch
        t=stamp('2026-12-29T12:00:00+11:00'); opts,native,_=fixture_options(False)
        legacy=json.loads(opts['legacy_bindings'])
        legacy['manual_heat']='input_boolean.example_manual_heat'
        legacy['manual_cool']='input_boolean.example_manual_cool'
        opts['legacy_bindings']=json.dumps(legacy)
        states=backend_states(t,native)
        states[legacy['manual_heat']]={'entity_id':legacy['manual_heat'],'state':'on',
            'last_changed':'2026-12-29T01:00:00+00:00','last_updated':'2026-12-29T01:00:00+00:00','attributes':{}}
        states[legacy['manual_cool']]={'entity_id':legacy['manual_cool'],'state':'off',
            'last_changed':'2026-12-28T23:00:00+00:00','last_updated':'2026-12-28T23:00:00+00:00','attributes':{}}
        with tempfile.TemporaryDirectory() as td:
            path=os.path.join(td,'state.sqlite3')
            with patch('ha_app.time.time',return_value=t):
                first=build_runtime(opts,path=path,token='test-token',http=FakeSupervisorHTTP(states),ws=FakeWS)
            try:
                local=first.d['local']
                self.assertTrue(local['manual_heat'])
                self.assertFalse(local['manual_cool'])
                self.assertEqual(local['manual_ac_day'],'2026-12-29')
                self.assertFalse(first.ctrl.armed)
                self.assertEqual(first.ctrl.dev.log,[])
            finally:first.stop()
            restart_opts=dict(opts,legacy_bindings='{}')
            with patch('ha_app.time.time',return_value=t+300):
                same_day=build_runtime(restart_opts,path=path,token='test-token',
                    http=FakeSupervisorHTTP(backend_states(t+300,native)),ws=FakeWS)
            try:
                self.assertTrue(same_day.d['local']['manual_heat'])
                self.assertEqual(same_day.d['local']['manual_ac_day'],'2026-12-29')
                self.assertFalse(same_day.ctrl.armed)
            finally:same_day.stop()
            with patch('ha_app.time.time',return_value=t+86400):
                next_day=build_runtime(restart_opts,path=path,token='test-token',
                    http=FakeSupervisorHTTP(backend_states(t+86400,native)),ws=FakeWS)
            try:
                self.assertFalse(next_day.d['local']['manual_heat'])
                self.assertFalse(next_day.d['local']['manual_cool'])
                self.assertIsNone(next_day.d['local']['manual_ac_day'])
                self.assertFalse(next_day.ctrl.armed)
            finally:next_day.stop()

    def test_legacy_ac_manual_override_uses_sydney_nine_to_nine_assessment_day(self):
        from unittest.mock import patch
        opts,native,_=fixture_options(False)
        legacy=json.loads(opts['legacy_bindings'])
        legacy['manual_heat']='input_boolean.example_manual_heat'
        legacy['manual_cool']='input_boolean.example_manual_cool'
        opts['legacy_bindings']=json.dumps(legacy)

        def state_at(changed):
            t=stamp(changed); states=backend_states(t,native)
            states[legacy['manual_heat']]={'entity_id':legacy['manual_heat'],'state':'on',
                'last_changed':changed,'last_updated':changed,'attributes':{}}
            states[legacy['manual_cool']]={'entity_id':legacy['manual_cool'],'state':'off',
                'last_changed':changed,'last_updated':changed,'attributes':{}}
            return t,states
        def build_at(options,path,now,states):
            with patch('ha_app.time.time',return_value=now):
                return build_runtime(options,path=path,token='test-token',
                    http=FakeSupervisorHTTP(states),ws=FakeWS)

        # An 08:00 change belongs to the previous 09:00 assessment day. It is
        # valid before reset, but importing it after 09:00 cannot revive it.
        changed='2026-12-29T08:00:00+11:00'
        t,states=state_at(changed)
        after_now=stamp('2026-12-29T10:00:00+11:00')
        after_states=backend_states(after_now,native)
        for key in ('manual_heat','manual_cool'):
            after_states[legacy[key]]={'entity_id':legacy[key],
                'state':'on' if key=='manual_heat' else 'off',
                'last_changed':changed,'last_updated':changed,'attributes':{}}
        with tempfile.TemporaryDirectory() as td:
            after=build_at(opts,os.path.join(td,'after.sqlite3'),after_now,after_states)
            try:
                self.assertFalse(after.d['local']['manual_heat'])
                self.assertIsNone(after.d['local']['manual_ac_day'])
            finally:after.stop()

        pre_t=stamp('2026-12-29T08:30:00+11:00')
        _,pre_states=state_at('2026-12-29T08:00:00+11:00')
        with tempfile.TemporaryDirectory() as td:
            path=os.path.join(td,'state.sqlite3')
            before=build_at(opts,path,pre_t,pre_states)
            try:
                self.assertTrue(before.d['local']['manual_heat'])
                self.assertEqual(before.d['local']['manual_ac_day'],'2026-12-28')
                self.assertEqual(before.d['local']['manual_ac_scope'],'sydney_09_assessment_v1')
            finally:before.stop()

            # A post-reset override remains valid through the following
            # midnight and survives an app restart until the next 09:00 reset.
            post_changed='2026-12-29T09:15:00+11:00'
            _,post_states=state_at(post_changed)
            now=stamp('2026-12-30T08:30:00+11:00')
            post_states.update(backend_states(now,native))
            post_states[legacy['manual_heat']]={'entity_id':legacy['manual_heat'],'state':'on',
                'last_changed':post_changed,'last_updated':post_changed,'attributes':{}}
            post_states[legacy['manual_cool']]={'entity_id':legacy['manual_cool'],'state':'off',
                'last_changed':post_changed,'last_updated':post_changed,'attributes':{}}
            post_path=os.path.join(td,'post.sqlite3')
            imported=build_at(opts,post_path,now,post_states)
            try:
                self.assertTrue(imported.d['local']['manual_heat'])
                self.assertEqual(imported.d['local']['manual_ac_day'],'2026-12-29')
            finally:imported.stop()
            restart_opts=dict(opts,legacy_bindings='{}')
            restart=build_at(restart_opts,post_path,now+60,backend_states(now+60,native))
            try:
                self.assertTrue(restart.d['local']['manual_heat'])
                t_reset=stamp('2026-12-30T09:00:00+11:00')
                with patch.object(restart.local,'weather',return_value=None):
                    restart.ac(t_reset,{})
                self.assertFalse(restart.d['local']['manual_heat'])
                self.assertIsNone(restart.d['local']['manual_ac_day'])
                self.assertIsNone(restart.d['local']['manual_ac_scope'])
                self.assertEqual(restart.source.inputs.ac_manual_override_until,0.)
            finally:restart.stop()

    def test_post_nine_ac_reset_preserves_latched_on_and_off_preferences_after_restart(self):
        from unittest.mock import patch
        from datetime import datetime, timedelta
        opts,native,_=fixture_options(False)
        legacy=json.loads(opts['legacy_bindings'])
        legacy['manual_heat']='input_boolean.example_manual_heat'
        legacy['manual_cool']='input_boolean.example_manual_cool'
        opts['legacy_bindings']=json.dumps(legacy)
        imported_at=stamp('2026-12-29T12:00:00+11:00')
        # A valid cold overnight weather sequence would turn heating on if the
        # imported manual OFF latch were lost at the first post-09 evaluation.
        start=datetime.fromisoformat('2026-12-29T23:00:00+11:00')
        weather_rows=[{'datetime':(start+timedelta(hours=n)).isoformat(),
                       'temperature':8.0,'humidity':40.0} for n in range(9)]
        cases=(
            ('on','on','off','off',True,False),
            ('on','off','on','off',False,False),
        )
        with tempfile.TemporaryDirectory() as td:
            for index,(manual_heat,heating,manual_cool,cooling,want_heat,want_cool) in enumerate(cases):
                states=backend_states(imported_at,native)
                for key,state in (('manual_heat',manual_heat),('manual_cool',manual_cool),
                                  ('heating',heating),('cooling',cooling)):
                    changed='2026-12-29T11:00:00+11:00'
                    states[legacy[key]]={'entity_id':legacy[key],'state':state,
                        'last_changed':changed,'last_updated':changed,'attributes':{}}
                path=os.path.join(td,f'assessment-{index}.sqlite3')
                with patch('ha_app.time.time',return_value=imported_at):
                    first=build_runtime(opts,path=path,token='test-token',
                        http=FakeSupervisorHTTP(states),ws=FakeWS)
                first.stop()

                restart_at=stamp('2026-12-29T12:01:00+11:00')
                restart_opts=dict(opts,legacy_bindings='{}')
                with patch('ha_app.time.time',return_value=restart_at):
                    app=build_runtime(restart_opts,path=path,token='test-token',
                        http=FakeSupervisorHTTP(backend_states(restart_at,native)),ws=FakeWS)
                try:
                    self.assertEqual(app.source.inputs.ac_heating_expected,want_heat)
                    self.assertEqual(app.source.inputs.ac_cooling_expected,want_cool)
                    with patch('services.acquire',return_value=weather_rows):
                        app.ac(restart_at,{})
                    self.assertEqual(app.source.inputs.ac_heating_expected,want_heat)
                    self.assertEqual(app.source.inputs.ac_cooling_expected,want_cool)
                    self.assertEqual(app.d['evening']['ac_heating_expected'],want_heat)
                    self.assertEqual(app.d['evening']['ac_cooling_expected'],want_cool)

                    expiry=stamp('2026-12-30T09:00:00+11:00')
                    with patch('services.acquire',return_value=[]):
                        app.ac(expiry,{})
                    self.assertFalse(app.d['local']['manual_heat'])
                    self.assertFalse(app.d['local']['manual_cool'])
                    self.assertIsNone(app.d['local']['manual_ac_day'])
                    self.assertFalse(app.source.inputs.ac_heating_expected)
                    self.assertFalse(app.source.inputs.ac_cooling_expected)
                finally:app.stop()

    def test_manual_ac_legacy_aliases_must_be_supplied_as_a_pair(self):
        opts,_,_=fixture_options(False)
        legacy=json.loads(opts['legacy_bindings'])
        legacy['manual_heat']='input_boolean.example_manual_heat'
        opts['legacy_bindings']=json.dumps(legacy)
        with self.assertRaisesRegex(ValueError,'both optional manual AC aliases together'):
            parse_options(opts)

    def test_active_ev_session_can_close_with_fresh_load_when_ac_is_stale(self):
        from migration import Session
        t=stamp('2026-12-29T12:00:00+11:00');opts,native,_=fixture_options(False)
        opts['legacy_bindings']='{}'
        app=build_runtime(opts,path=':memory:',token='test-token',
            http=FakeSupervisorHTTP(backend_states(t,native)),ws=FakeWS)
        try:
            app.peer.t=t
            app.source.cache['load']={'state':'5000','last_updated':iso(t),'last_reported':iso(t),
                'attributes':{'unit_of_measurement':'W'}}
            app.source.cache['ac']={'state':'2.0','last_updated':iso(t-400),'last_reported':iso(t-400),
                'attributes':{'unit_of_measurement':'kW'}}
            session=Session(active=True,pending=t-60,start=t-600,baseline=0.,last=t-60)
            app.source.sample_session(session,2.0,230.0,False,1.0)
            self.assertFalse(session.active)
            self.assertFalse(app.source.inputs.ev_active)
            self.assertEqual(app.source.inputs.ev_detected_kw,0.0)
        finally:app.stop()

    def test_stale_ac_cannot_start_a_new_ev_session(self):
        from migration import Session
        t=stamp('2026-12-29T12:00:00+11:00');opts,native,_=fixture_options(False)
        opts['legacy_bindings']='{}'
        app=build_runtime(opts,path=':memory:',token='test-token',
            http=FakeSupervisorHTTP(backend_states(t,native)),ws=FakeWS)
        try:
            app.peer.t=t
            app.source.cache['load']={'state':'8000','last_updated':iso(t),'last_reported':iso(t),
                'attributes':{'unit_of_measurement':'W'}}
            app.source.cache['ac']={'state':'0.0','last_updated':iso(t-400),'last_reported':iso(t-400),
                'attributes':{'unit_of_measurement':'kW'}}
            session=Session()
            app.source.sample_session(session,0.0,230.0,False,None)
            self.assertFalse(session.active)
            self.assertIsNone(session.pending)
            self.assertFalse(app.source.inputs.ev_active)
        finally:app.stop()

    def test_clean_fresh_start_persists_internal_defaults_without_legacy_entities(self):
        t=stamp('2026-12-29T12:00:00+11:00'); opts,native,_=fixture_options(False)
        opts['legacy_bindings']='{}'
        with tempfile.TemporaryDirectory() as td:
            path=os.path.join(td,'state.sqlite3')
            first_http=FakeSupervisorHTTP(backend_states(t,native))
            first=build_runtime(opts,path=path,token='test-token',http=first_http,ws=FakeWS)
            try:
                local=first.d['local']
                self.assertEqual(local['migration_source'],'fresh_internal_defaults_v1')
                self.assertEqual(tuple(local['profile_kw']),(0.0,)*24)
                self.assertEqual(first.source.inputs.load_profile_complete_days,0)
                self.assertFalse(local['shade']); self.assertFalse(local['adaptive'])
                self.assertEqual(local['raw'],{}); self.assertEqual(local['shaded'],{})
                self.assertEqual(local['charger_a'],26.0)
                self.assertEqual(local['kwh_per_soc'],1.25)
                self.assertFalse(first.ctrl.armed)
                self.assertFalse(first.control_enabled)
                self.assertEqual(first.j.db.execute('select count(*) from startup_migration').fetchone()[0],1)
                self.assertFalse(any('/input_' in call[1] for call in first_http.calls))
                dashboard=NativeDashboardRuntime(first).state()
                self.assertEqual(dashboard['mode'],'observe-only')
                self.assertEqual(dashboard['controller']['state'],'Disarmed')
                self.assertEqual(dashboard['health']['freshness'],'SOC freshness gate blocked decision')
                first.local.l['adaptive']=True
                first.local.save()
            finally: first.stop()
            restart_http=FakeSupervisorHTTP(backend_states(t+300,native))
            second=build_runtime(opts,path=path,token='test-token',http=restart_http,ws=FakeWS)
            try:
                self.assertTrue(second.d['local']['adaptive'])
                self.assertEqual(second.d['local']['migration_source'],'fresh_internal_defaults_v1')
                self.assertFalse(second.ctrl.armed)
                self.assertFalse(second.control_enabled)
                self.assertEqual(second.j.db.execute('select count(*) from startup_migration').fetchone()[0],1)
                self.assertFalse(any('/input_' in call[1] for call in restart_http.calls))
            finally: second.stop()

    def test_clean_upstream_start_accepts_absent_optional_weather_and_room_roles(self):
        t=stamp('2026-12-29T12:00:00+11:00'); opts,native,_=fixture_options(False)
        for key in ('fallback','dew','humidity','room'):
            native.pop(key)
        opts['native_bindings']=json.dumps(native)
        opts['legacy_bindings']='{}'
        http=FakeSupervisorHTTP(backend_states(t,native))
        app=build_runtime(opts,path=':memory:',token='test-token',http=http,ws=FakeWS)
        try:
            self.assertFalse(app.control_enabled)
            self.assertFalse(app.ctrl.armed)
            self.assertEqual(app.peer.ids,native)
            self.assertFalse(app.source.observe().ready)
            self.assertFalse(any('/services/' in call[1] for call in http.calls))
            self.assertFalse(any('/input_' in call[1] for call in http.calls))
        finally: app.stop()

    def test_invalid_migration_snapshot_fails_before_runtime_or_sample_fallback(self):
        t=stamp('2026-12-29T12:00:00+11:00'); opts,native,_=fixture_options(False)
        states=backend_states(t,native)
        states['input_text.example_profile']['state']='not-json'
        with self.assertRaises((ValueError,json.JSONDecodeError)):
            build_runtime(opts,path=':memory:',token='test-token',http=FakeSupervisorHTTP(states),ws=FakeWS)

    def test_actual_runtime_ev_report_and_notification_are_allowlisted_and_deduplicated(self):
        t=stamp('2026-12-29T12:00:00+11:00'); opts,native,c=fixture_options(True)
        opts.update(ev_reporting_enabled=True,legacy_notifications_retired=True,
                    notify_service='notify.example_target')
        http=FakeSupervisorHTTP(backend_states(t,native,c))
        app=build_runtime(opts,path=':memory:',token='test-token',http=http,ws=FakeWS)
        try:
            state=backend_states(t,native,c)
            state[native['load']]=dict(row(t,6800,'W'),entity_id=native['load'])
            state[native['ac']]=dict(row(t,.4,'kW'),entity_id=native['ac'])
            for key,entity in native.items():app.peer.states[eid(key)]=state[entity]
            app.peer.t=t
            app.source.inputs=__import__('dataclasses').replace(app.source.inputs,
                load_profile_kw=(.4,)*24,load_profile_complete_days=7)
            app.local.l['charger_a']=26.895
            app.local.l['factor']=.97
            app.peer.voltage=state[native['voltage']]
            app.connect()
            posts=[x for x in http.calls if x[0]=='POST' and '/mqtt/publish' in x[1]]
            self.assertEqual(len(posts),2)
            self.assertIn('homeassistant/sensor/tyn_ev_power/config',posts[0][2]['topic'])
            self.assertIn('tyn/ev/state',posts[-1][2]['topic'])
            self.assertEqual(json.loads(posts[-1][2]['payload'])['power_kw'],0.0)
            event={'kind':'start','at':t,'start':t,'kwh':0.,'elapsed':0.}
            app.d['events']=[event]
            app.wake({})
            app.wake({})
            notices=[x for x in http.calls if x[0]=='POST' and '/notify/send_message' in x[1]]
            self.assertEqual(len(notices),1)
            self.assertEqual(notices[0][2]['entity_id'],'notify.example_target')
        finally:app.stop()

    def test_no_notification_dispatch_while_legacy_owner_remains_active(self):
        t=stamp('2026-12-29T12:00:00+11:00'); opts,native,c=fixture_options(True)
        opts.update(ev_reporting_enabled=False,legacy_notifications_retired=False,notify_service='')
        app=build_runtime(opts,path=':memory:',token='test-token',
                          http=FakeSupervisorHTTP(backend_states(t,native,c)),ws=FakeWS)
        try:
            self.assertIsNone(app.notifier)
        finally:app.stop()

    def test_notification_dedupe_survives_app_restart(self):
        t=stamp('2026-12-29T12:00:00+11:00'); opts,native,c=fixture_options(True)
        opts.update(legacy_notifications_retired=True,notify_service='notify.example_target')
        with tempfile.TemporaryDirectory() as td:
            path=os.path.join(td,'state.sqlite3')
            first_http=FakeSupervisorHTTP(backend_states(t,native,c))
            first=build_runtime(opts,path=path,token='test-token',http=first_http,ws=FakeWS)
            event={'kind':'stop','at':t,'start':t-600,'kwh':1.,'elapsed':600.}
            try:first.notifier.deliver([event],t)
            finally:first.stop()
            second_http=FakeSupervisorHTTP(backend_states(t,native,c))
            second=build_runtime(opts,path=path,token='test-token',http=second_http,ws=FakeWS)
            try:
                self.assertEqual(second.notifier.deliver([event],t+15),[])
                self.assertFalse(any('/notify/send_message' in x[1] for x in second_http.calls))
            finally:second.stop()

    def test_ev_mqtt_report_restarts_without_kwh_entity_or_counter_reset(self):
        t=stamp('2026-12-29T12:00:00+11:00'); opts,native,_=fixture_options(True)
        opts.update(ev_reporting_enabled=True,legacy_notifications_retired=False,notify_service='')
        with tempfile.TemporaryDirectory() as td:
            path=os.path.join(td,'state.sqlite3')
            first_http=FakeSupervisorHTTP(backend_states(t,native))
            first=build_runtime(opts,path=path,token='test-token',http=first_http,ws=FakeWS)
            try:
                state=backend_states(t,native)
                for key,entity in native.items():first.peer.states[eid(key)]=state[entity]
                first.peer.t=t
                first.source.inputs=__import__('dataclasses').replace(first.source.inputs,
                    load_profile_kw=(.4,)*24,load_profile_complete_days=7)
                first.peer.voltage=dict(row(t,230,'V'),entity_id=native['voltage'])
                first.connect()
                first_posts=[x for x in first_http.calls if x[0]=='POST' and '/mqtt/publish' in x[1]]
                self.assertEqual(len(first_posts),2)
                config=json.loads(first_posts[0][2]['payload'])
                self.assertEqual(config['expire_after'],35)
                self.assertEqual(config['unique_id'],'tyn_ev_actual_power')
                self.assertEqual(json.loads(first_posts[-1][2]['payload'])['power_kw'],0.0)
                self.assertFalse(first.ctrl.armed)
            finally:first.stop()
            restart_opts=dict(opts,legacy_bindings='{}')
            second_http=FakeSupervisorHTTP(backend_states(t+15,native))
            second=build_runtime(restart_opts,path=path,token='test-token',http=second_http,ws=FakeWS)
            try:
                state=backend_states(t+15,native)
                for key,entity in native.items():second.peer.states[eid(key)]=state[entity]
                second.peer.t=t+15
                second.source.inputs=__import__('dataclasses').replace(second.source.inputs,
                    load_profile_kw=(.4,)*24,load_profile_complete_days=7)
                second.peer.voltage=dict(row(t+15,230,'V'),entity_id=native['voltage'])
                second.connect()
                posts=[x for x in second_http.calls if x[0]=='POST' and '/mqtt/publish' in x[1]]
                self.assertEqual(len(posts),2)
                self.assertEqual(json.loads(posts[0][2]['payload'])['unique_id'],config['unique_id'])
                self.assertEqual(json.loads(posts[-1][2]['payload'])['power_kw'],0.0)
                # TYN Power Controller publishes power only; it does not replace, reset or
                # publish an Integration kWh entity or call a counter service.
                self.assertFalse(any('energy' in x[2].get('topic','') for x in posts))
                self.assertFalse(any('/services/' in x[1] and '/mqtt/publish' not in x[1]
                                     for x in second_http.calls))
                self.assertFalse(second.ctrl.armed)
            finally:second.stop()

    def test_actual_ev_power_10_minutes_is_1kwh_and_stale_feed_expires(self):
        t=stamp('2026-12-29T12:00:00+11:00'); opts,native,c=fixture_options(True)
        opts.update(ev_reporting_enabled=True,legacy_notifications_retired=True,
                    notify_service='notify.example_target')
        states=backend_states(t,native,c)
        states[native['load']]=dict(row(t,6800,'W'),entity_id=native['load'])
        states[native['ac']]=dict(row(t,.4,'kW'),entity_id=native['ac'])
        http=FakeSupervisorHTTP(states)
        app=build_runtime(opts,path=':memory:',token='test-token',http=http,ws=FakeWS)
        try:
            # Preserve the established reporting equation: charger amps ×
            # calibration × fresh voltage, after the legacy load/AC detector.
            app.local.l['charger_a']=26.895
            app.local.l['factor']=.97
            app.source.inputs=__import__('dataclasses').replace(app.source.inputs,
                load_profile_kw=(.4,)*24,load_profile_complete_days=7)
            app.peer.t=t
            app.plan(t+180,t+300)
            for key,entity in native.items():app.peer.states[eid(key)]=states[entity]
            app.peer.t=t;app.connect()
            app.peer.voltage=dict(row(t,230,'V'),entity_id=native['voltage'])
            for n in range(1,46):
                now=t+15*n
                changes=[]
                for key,entity in native.items():
                    if key=='voltage':
                        app.peer.voltage=dict(row(now,230,'V'),entity_id=entity)
                        continue
                    if key=='grid_power':
                        # Ingest routes this optional chart-only source outside
                        # Runtime.step so it cannot enter the planning loop.
                        app.peer.grid_power=dict(row(now,0,'W'),entity_id=entity)
                        continue
                    old=app.peer.states[eid(key)]
                    fresh=dict(old,last_updated=__import__('runtime').iso(now),last_reported=__import__('runtime').iso(now))
                    if key=='load':fresh=dict(row(now,6800,'W'),entity_id=entity)
                    elif key=='ac':fresh=dict(row(now,.4,'kW'),entity_id=entity)
                    changes.append((key,fresh))
                app.step(now,changes)
            samples=[json.loads(x[2]['payload']) for x in http.calls
                     if x[0]=='POST' and x[1].endswith('/mqtt/publish') and x[2]['topic']=='tyn/ev/state']
            self.assertGreaterEqual(len(samples),40)
            active=[x for x in samples if x['power_kw']>5.5]
            self.assertGreaterEqual(len(active),40)
            self.assertTrue(all(abs(x['power_kw']-6.0)<.01 for x in active))
            # Ten minutes of established detected power integrates to 1 kWh.
            ten_minute=[x for x in active if x['observed_at']<=active[0]['observed_at']+600]
            energy=sum(b['power_kw']*(b['observed_at']-a['observed_at'])/3600
                       for a,b in zip(ten_minute,ten_minute[1:]))
            self.assertAlmostEqual(energy,1.0,places=2)
            notices=[x for x in http.calls if x[0]=='POST' and '/notify/send_message' in x[1]]
            titles=[x[2]['title'] for x in notices]
            self.assertIn('EV charging started',titles)
            self.assertIn('EV plan exceeded',titles)
            self.assertEqual(titles.count('EV charging started'),1)
            # A true actual stop is detected after the measured load residual
            # drops and produces one stop notification.
            for n in range(46,51):
                now=t+15*n;changes=[]
                for key,entity in native.items():
                    if key=='voltage':
                        app.peer.voltage=dict(row(now,230,'V'),entity_id=entity);continue
                    if key=='grid_power':
                        app.peer.grid_power=dict(row(now,0,'W'),entity_id=entity);continue
                    old=app.peer.states[eid(key)]
                    fresh=dict(old,last_updated=__import__('runtime').iso(now),last_reported=__import__('runtime').iso(now))
                    if key=='load':fresh=dict(row(now,800,'W'),entity_id=entity)
                    elif key=='ac':fresh=dict(row(now,.4,'kW'),entity_id=entity)
                    changes.append((key,fresh))
                app.step(now,changes)
            notices=[x for x in http.calls if x[0]=='POST' and '/notify/send_message' in x[1]]
            titles=[x[2]['title'] for x in notices]
            self.assertIn('EV charging stopped',titles)
            self.assertEqual(titles.count('EV charging stopped'),1)
            last_t=t+750
            stale_row=dict(row(last_t+60,6800,'W'),entity_id=native['load'])
            before_stale=[x for x in http.calls
                          if x[0]=='POST' and x[1].endswith('/mqtt/publish')
                          and x[2]['topic']=='tyn/ev/state']
            app.step(last_t+120,[('load',stale_row)])
            # No report is emitted when the native provider declares a role stale;
            # MQTT expire_after=35 makes the power entity unavailable.
            after=[json.loads(x[2]['payload']) for x in http.calls
                   if x[0]=='POST' and x[1].endswith('/mqtt/publish') and x[2]['topic']=='tyn/ev/state']
            # The accelerated step catches up two due samples before the stale
            # event; nothing is emitted once the source is over 35 seconds old.
            self.assertEqual(len(after),len(before_stale)+2)
            self.assertEqual(after[-1]['observed_at'],last_t+30)
        finally:app.stop()

if __name__=='__main__': unittest.main()
