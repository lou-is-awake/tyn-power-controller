"""Native-runtime regression tests for disarmed preview and recorder diagnosis."""
import sqlite3
import json
import copy
import tempfile
from dataclasses import replace
from datetime import datetime,timezone
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.request import urlopen
from unittest import TestCase
from unittest.mock import patch

from native import fixture, synthetic_dispatch_settings
from runtime import iso, stamp, eid, dt, row
from test_native_qualification import install_initial_states
from test_ha_app import (backend_states, fixture_options,
                         valid_profile_seed, FakeSupervisorHTTP, FakeWS)
from dashboard import NativeDashboardRuntime, dashboard_html,make_handler,SUPERVISOR_INGRESS_PEER
import executor

BASE=int(stamp('2026-12-04T12:00:00+11:00'))

class ObservePreviewAndTransactions(TestCase):
    def cover_forward_sell_prices(self,app):
        for role,value in (('buy',.30),('fit',.20)):
            market=dict(app.source.cache[role])
            attrs=dict(market['attributes'])
            attrs['forecast']=[dict(time=iso(BASE+offset),value=value)
                               for offset in range(0,48*3600+1,300)]
            market['attributes']=attrs
            market['state']=str(value)
            app.source.cache[role]=market
        app._refresh_read_only_preview(app.peer.t)

    def make_app(self):
        endpoint,app=fixture(BASE,dispatch=None,synthetic_history=True)
        install_initial_states(endpoint,app)
        app.preview_dispatch=synthetic_dispatch_settings()
        app.control_enabled=False
        self.addCleanup(lambda: None if app.closed else app.stop())
        return endpoint,app

    def test_real_native_provider_disarmed_runtime_publishes_pure_vova_preview(self):
        _,app=self.make_app()
        app.connect(reconcile_safe=False)
        self.cover_forward_sell_prices(app)
        ui=NativeDashboardRuntime(app).state()
        json.dumps(ui,allow_nan=False)
        self.assertIn('vo_precompute',ui['timing'])
        self.assertIn('va_resolve',ui['timing'])
        self.assertIn('advisory_published',ui['timing'])
        preview=ui['read_only_preview']
        self.assertEqual(preview['status'],'available')
        self.assertTrue(preview['read_only'])
        self.assertIsNotNone(preview['vo_va']['decision']['deadline'])
        self.assertTrue(preview['vo_va']['decision']['deadline'].endswith('+00:00'))
        self.assertIn('decision',preview['vo_va'])
        self.assertIn('q1_kwh',preview['vo_va'])
        self.assertIn('q4_kwh',preview['vo_va'])
        self.assertFalse(app.ctrl.armed)
        self.assertIsNone(app.ctrl.last_decision_snapshot())
        self.assertEqual(app.ctrl.dev.log,[])
        self.assertTrue(ui['market']['confirmed'])
        self.assertIsNotNone(ui['market']['import_aud_kwh'])
        self.assertIsNotNone(ui['market']['export_aud_kwh'])
        html=dashboard_html('a'*32).decode()
        self.assertIn('FiT',html)
        self.assertIn('Price · ¢/kWh below $1, dollars otherwise',html)
        self.assertIn('Power · kW · fixed ±14',html)

    def test_dashboard_separates_plant_gate_from_incomplete_learning(self):
        endpoint,app=self.make_app()
        app.connect(reconcile_safe=False)
        app.source.inputs=replace(app.source.inputs,load_profile_complete_days=0)
        app.local.l['profile_as_of']=None
        ui=NativeDashboardRuntime(app).state()
        self.assertEqual(ui['health']['status'],'Plant inputs ready')
        self.assertEqual(ui['forecast_readiness']['status'],'Available · load profile unqualified')
        self.assertGreater(ui['forecast_readiness']['interval_count'],0)
        self.assertIn('0/7 days',ui['forecast_readiness']['detail'])
        html=dashboard_html('a'*32).decode()
        self.assertIn('Plant input status',html)
        self.assertIn('Forecast readiness',html)
        self.assertIn('data-panel=\"overview\"',html)
        self.assertIn('data-panel=\"health\"',html)
        self.assertIn('Source quality, forecast readiness',html)
        json.dumps(ui,allow_nan=False)

    def test_dashboard_history_includes_only_ingested_confirmed_price_intervals(self):
        _,app=self.make_app()
        app.connect(reconcile_safe=False)
        app.peer.record(app)
        ui=NativeDashboardRuntime(app).state()
        self.assertTrue(ui['history']['prices'])
        price=ui['history']['prices'][-1]
        self.assertEqual(price['start_epoch'],float(app.source.confirmed.slot))
        self.assertEqual(price['end_epoch'],float(app.source.confirmed.slot+app.source.confirmed.duration))
        self.assertAlmostEqual(price['import_aud_kwh'],app.source.confirmed.buy)
        self.assertAlmostEqual(price['export_aud_kwh'],app.source.confirmed.fit)
        self.assertIn('A true zero remains visible; unavailable intervals remain gaps.',dashboard_html('a'*32).decode())
        self.assertIn('Price history coverage',dashboard_html('a'*32).decode())

    def test_next_action_api_uses_active_reserve_schedule_without_overview_banner(self):
        _,app=self.make_app()
        app.connect(reconcile_safe=False)
        ui=NativeDashboardRuntime(app).state()
        transition=ui['next_action']['reserve_transition']
        self.assertIsNotNone(transition)
        self.assertEqual(transition['basis'],'active persisted reserve schedule')
        self.assertEqual(transition['reserve_percent'],10)
        self.assertEqual(transition['at'],'2026-12-04T23:00:00+11:00')
        html=dashboard_html('a'*32).decode()
        self.assertNotIn('Next change from active persisted reserve schedule',html)
        self.assertNotIn('id="next-plan"',html)
        self.assertNotIn('Up next',html)

    def test_history_absence_stays_unavailable_when_pair_is_unconfirmed(self):
        _,app=self.make_app()
        app.connect(reconcile_safe=False)
        fit=dict(app.source.cache['fit']);fit['attributes']=dict(fit['attributes'],estimate=True)
        app.source.cache['fit']=fit;app.source.confirmed=None
        app.j.db.execute('DELETE FROM chart_prices')
        app.peer.record(app)
        ui=NativeDashboardRuntime(app).state()
        self.assertEqual(ui['history']['prices'],[])
        self.assertIsNone(ui['market']['export_aud_kwh'])

    def test_observe_only_dashboard_does_not_claim_device_mode_and_expired_preview_is_not_up_next(self):
        _,app=self.make_app()
        app.connect(reconcile_safe=False)
        ui=NativeDashboardRuntime(app).state()
        self.assertEqual(ui['dispatch']['readback'],'Not enabled (observe-only)')
        self.assertIn('No device readback',ui['dispatch']['detail'])
        self.assertIn('No command sent',ui['controller']['authority_note'])
        app.preview={'status':'available','kind':'vova','valid_until':BASE-1,'read_only':True,
                     'target':{'mode':'sell','export_limit_kw':10},'vo_va':{}}
        stale=NativeDashboardRuntime(app).state()
        self.assertEqual(stale['read_only_preview']['status'],'unavailable')
        self.assertIsNone(stale['next_action']['preview_valid_until'])
        html=dashboard_html('a'*32).decode()
        self.assertIn('Refresh failed',html)
        self.assertIn('data-panel="overview"',html)
        self.assertIn('data-panel="plans"',html)
        self.assertIn('data-panel="reserve"',html)
        self.assertIn('data-panel="health"',html)
        self.assertIn('No current recommendation',html)

    def test_dashboard_exposes_anonymized_imported_pv_state_and_source_times(self):
        endpoint,app=self.make_app()
        app.connect(reconcile_safe=False)
        now=float(app.peer.t);slot=int(now//300)*300
        issue=stamp(app.source.cache['poll']['state'])
        app.local.l['shade']=True;app.local.l['adaptive']=True;app.source.restore_forecast(app.local.l)
        app.local.l['shaded']={'t':slot,'p':issue,'m':.7,'h':180,'s':0,'f':0.,'a':0.,'r':0,
            'q':1,'u':1,'g':now,'l':slot-300,'why':'usable','aW':700.0}
        ui=NativeDashboardRuntime(app).state()
        state=ui['forecast_model']['adaptive_state']
        self.assertEqual(state['selected_model'],'shaded')
        self.assertEqual(state['source_issue_at'],datetime.fromtimestamp(issue,app.source.zone).isoformat())
        self.assertEqual(state['state_at'],datetime.fromtimestamp(slot,app.source.zone).isoformat())
        self.assertEqual(state['generated_at'],datetime.fromtimestamp(now,app.source.zone).isoformat())
        self.assertEqual(state['correction_percent'],70.0)
        self.assertEqual(state['persistence_minutes'],180.0)
        self.assertEqual(state['source_reason'],'usable')
        self.assertTrue(ui['forecast_model']['pv_adjustment']['adaptive_qualified'])
        self.assertEqual(ui['forecast_model']['pv_adjustment']['adaptive_reduction'],.7)
        json.dumps(ui,allow_nan=False)
        app.local.l['shaded']['g']=now-421
        stale=NativeDashboardRuntime(app).state()['forecast_model']['adaptive_state']
        self.assertEqual(stale['qualification'],'learner generation outside 420-second validity')
        self.assertEqual(stale['correction_percent'],70.0)

    def test_recorder_replay_correction_applies_to_current_snapshot_and_diagnostics(self):
        from recorder_recovery import replay
        from test_recorder_recovery import RecorderRecovery,state
        from types import SimpleNamespace
        _,app=self.make_app()
        app.connect(reconcile_safe=False)
        now=float(app.peer.t);slot=int(now//300)*300
        base=slot-1200
        issue=base-240
        app.source.cache['poll']=dict(app.source.cache['poll'],state=iso(issue))
        app.local.l['shade']=False
        app.local.l['adaptive']=True
        app.source.restore_forecast(app.local.l)
        prior=dict(t=base,e=base,p=issue,q=0,u=1,g=base+45,m=0.,h=90,s=0,f=0.,a=0.,r=0)
        app.local.l['raw']=dict(prior)
        app.local.l['shaded']=dict(prior,q=1)
        older=app.source.physical_snapshot(slot)
        self.assertIsNotNone(older)
        self.assertEqual(older['forecast_metadata']['pv_adjustment']['adaptive_reduction'],0.)
        # The dashboard's intentionally frozen chart is from a prior solve;
        # its metadata must not be paired with the newly recovered local model.
        app.ctrl.precomputed_vo=dict(slot=slot,at=now,
            dispatch=app.preview_dispatch,snapshot=older,plan=SimpleNamespace(flows=[]))
        history=RecorderRecovery().fixture(base)
        recovered=replay(app.source,app.local.l,history,now)
        self.assertIsNotNone(recovered)
        app.local.l.update({k:recovered[k] for k in ('raw','shaded')})
        fresh=app.source.physical_snapshot(slot)
        adjustment=fresh['forecast_metadata']['pv_adjustment']
        self.assertTrue(adjustment['adaptive_qualified'])
        self.assertGreater(adjustment['adaptive_reduction'],0)
        self.assertAlmostEqual(adjustment['effective_pv_kw'],
            adjustment['raw_p50_kw']*(1-adjustment['adaptive_reduction']),places=5)
        ui=NativeDashboardRuntime(app).state()['forecast_model']
        self.assertEqual(ui['pv_adjustment'],adjustment)
        self.assertEqual(ui['adaptive_state']['qualification'],'qualified')
        self.assertGreater(ui['adaptive_state']['correction_percent'],0)
        self.assertIsNotNone(ui['adaptive_state']['last_accepted_bin_at'])
        self.assertEqual(ui['adaptive_state']['sample_power_w'],2100.)
        self.assertEqual(app.ctrl.dev.log,[])

    def test_connect_starts_off_lock_recorder_recovery_without_actuator_work(self):
        from threading import Event
        from recorder_recovery import ROLES
        from test_recorder_recovery import RecorderRecovery
        import time
        _,app=self.make_app()
        now=float(app.peer.t);slot=int(now//300)*300
        base=slot-1200
        issue=base-240
        app.peer.states[eid('poll')]=dict(app.peer.states[eid('poll')],state=iso(issue))
        app.local.l['shade']=False
        app.local.l['adaptive']=True
        app.source.restore_forecast(app.local.l)
        prior=dict(t=base,e=base,p=issue,q=0,u=1,g=base+45,m=0.,h=90,s=0,f=0.,a=0.,r=0)
        app.local.l['raw']=dict(prior)
        app.local.l['shaded']=dict(prior,q=1)
        started=Event();release=Event();calls=[]
        self.addCleanup(release.set)
        def read(roles,start,end):
            calls.append((roles,start,end))
            started.set()
            if not release.wait(2):raise TimeoutError
            return RecorderRecovery().fixture(base)
        app.peer.core.history_enabled=True
        app.peer.recorder_history=read
        app.connect(reconcile_safe=False)
        self.assertTrue(started.wait(1))
        self.assertTrue(app.online)
        self.assertEqual(app.local.l['raw']['m'],0.)
        self.assertEqual(calls,[(ROLES,base-360,slot-300+45)])
        self.assertEqual(app.ctrl.dev.log,[])
        release.set()
        limit=time.monotonic()+2
        while app.history_recovery_result is None and time.monotonic()<limit:time.sleep(.01)
        self.assertIsNotNone(app.history_recovery_result)
        app.wake('auto')
        self.assertGreater(app.local.l['raw']['m'],0)
        self.assertEqual(app.ctrl.dev.log,[])

    def test_forecast_timeline_pairs_raw_and_adjusted_pv_at_each_native_timestamp(self):
        _,app=self.make_app()
        app.connect(reconcile_safe=False)
        ui=NativeDashboardRuntime(app).state()
        from forecaster import Forecast
        raw=app.source.inputs.raw_pv_points
        self.assertTrue(ui['timeline'])
        for item in ui['timeline']:
            expected=Forecast._at(raw,item['start_epoch'],None)
            if expected is None:
                self.assertIsNone(item['raw_pv_kw'])
            else:
                self.assertAlmostEqual(item['raw_pv_kw'],expected,places=8)
            self.assertIsNotNone(item['pv_kw'])
            self.assertIsNotNone(item['load_kw'])
        self.assertIn('Signed power balance',dashboard_html('a'*32).decode())
        self.assertIn('Forecast SOC · shaded %',dashboard_html('a'*32).decode())
        self.assertIn('A true zero remains visible; unavailable intervals remain gaps.',dashboard_html('a'*32).decode())

    def test_chart_does_not_render_expired_or_previous_slot_ess_soc_plan(self):
        _,app=self.make_app()
        app.connect(reconcile_safe=False)
        current_slot=int(app.peer.t//300)*300
        app.ctrl.precomputed_vo={"slot":current_slot-300,"at":app.peer.t-1,
            "dispatch":app.ctrl.dispatch,"snapshot":{"slots":[]},"plan":None}
        ui=NativeDashboardRuntime(app).state()
        self.assertTrue(ui['timeline'])
        self.assertTrue(all(x['ess_kw'] is None and x['soc_percent'] is None for x in ui['timeline']))

    def test_dashboard_soc_units_ev_selectors_grouping_and_price_format_contract(self):
        _,app=self.make_app()
        app.connect(reconcile_safe=False)
        ui=NativeDashboardRuntime(app).state()
        forms={x['key']:x for x in ui['forms']['ev']}
        self.assertEqual(forms['method']['type'],'radio')
        self.assertEqual(forms['start_iso']['type'],'select')
        self.assertGreaterEqual(len(forms['start_iso']['options']),90)
        self.assertTrue(all('Australia/Sydney' not in x['label'] for x in forms['start_iso']['options']))
        self.assertEqual((forms['start_soc']['min'],forms['start_soc']['max'],forms['start_soc']['step']),(0,100,1))
        self.assertEqual((forms['duration_hours']['min'],forms['duration_hours']['max'],forms['duration_hours']['step']),(.5,24,.5))
        self.assertEqual(ui['settings']['sell_cutoff_percent'],round(app.source.policy.cutoff*100))
        self.assertEqual(ui['ac']['cutoff_minutes'],450)
        self.assertEqual(ui['ac']['cutoff_local'],'07:30')
        self.assertTrue(all(isinstance(x['reserve_soc'],int) for x in ui['settings']['reserve_blocks']))
        self.assertEqual(NativeDashboardRuntime._blocks_parse(ui['settings']['reserve_blocks']),app.source.policy.blocks)
        html=dashboard_html('a'*32).decode()
        for text in ('Math.abs(n)<1','Price · ¢/kWh below $1, dollars otherwise','Australia/Sydney','actual history and covered forecast','Grid needed',
                     'EV settings','AC settings','Three scheduled reserve blocks'):
            self.assertIn(text,html)
        self.assertEqual(ui['ac']['cutoff_local'],'07:30')
        self.assertIn("Object.is(c,-0)",html)
        self.assertIn("Math.abs(n)<1",html)
        self.assertIn('A true zero remains visible; unavailable intervals remain gaps.',html)
        adapter=NativeDashboardRuntime(app)
        if adapter.draft_policy.cutoff != .02:
            adapter._dispatch('sell_cutoff',{'soc':2,'draft_token':adapter.draft_token})
            self.assertEqual(adapter.draft_policy.cutoff,.02)
        with self.assertRaises(ValueError):
            adapter._stage_ev({'method':'Duration','start_iso':datetime.fromtimestamp(app.peer.t+900,app.source.zone).isoformat(),
                               'duration_hours':.75,'start_soc':None,'target_soc':None})

    def test_cutoff_ui_keeps_persisted_twenty_percent_but_accepts_two_percent_edit(self):
        _,app=self.make_app()
        app.connect(reconcile_safe=False)
        app.source.policy=replace(app.source.policy,cutoff=.20)
        adapter=NativeDashboardRuntime(app)
        self.assertEqual(adapter.state()['settings']['sell_cutoff_percent'],20)
        adapter._dispatch('sell_cutoff',{'soc':2,'draft_token':adapter.draft_token})
        self.assertEqual(adapter.draft_policy.cutoff,.02)
        self.assertEqual(app.source.policy.cutoff,.20)

    def test_amber_pair_trace_uses_second_matching_state_changed_event(self):
        endpoint,app=self.make_app()
        app.connect(reconcile_safe=False)
        next_slot=BASE//300*300+300
        fit_points=[dict(time=iso(next_slot+n*300),value=.08) for n in range(12)]
        buy_points=[dict(time=iso(next_slot+n*300),value=.30) for n in range(12)]
        def leg(now,value,points):
            return row(now,value,'$/kWh',start_time=iso(next_slot),
                end_time=iso(next_slot+300),estimate=False,
                data_source='polling',forecast=points)
        first=next_slot+36.6;second=next_slot+36.68
        source_ids=app.source.ids
        endpoint.frames=[(first,source_ids['buy'],leg(first,.30,buy_points)),
                         (second,source_ids['fit'],leg(second,.08,fit_points))]
        class EventSource:
            def state(self,entity):
                role=next(k for k,v in source_ids.items() if v==entity)
                return app.source.cache[role]
            def events(self,initial,subscribe):
                initial()
                for at,entity,value in endpoint.frames:
                    endpoint.t=at;app.peer.t=at
                    yield entity,dict(value,entity_id=entity)
        app.source.ha=EventSource()
        try:app.source.listen(lambda:app.source.observe())
        except EOFError:pass
        trace=app.source.timing['confirmed_pair']
        self.assertTrue(trace['event_pair_complete'])
        self.assertEqual(trace['interval_start'],iso(next_slot))
        self.assertEqual(trace['last_leg_received_at'],iso(second))
        self.assertEqual(trace['pair_observed_at'],iso(second))

    def test_production_composition_root_keeps_seeded_observe_only_preview_read_only(self):
        from ha_app import build_runtime
        import json, tempfile, os, time
        t=time.time();opts,native,_=fixture_options(False)
        opts['legacy_bindings']='{}'
        opts['profile_seed']=json.dumps(valid_profile_seed(t))
        states=backend_states(t,native)
        # Supply a physically plausible synthetic day/night forecast from the
        # normal upstream fields; the generic HA test fixture's flat PV curve
        # deliberately has no cycle boundary and cannot satisfy Vo's bridge.
        for j,key in enumerate(('today','tomorrow','third')):
            points=[]
            for n in range(48):
                start=t-600+(j*48+n)*1800
                hour=dt(start+900).hour
                points.append(dict(period_start=iso(start),pv_estimate=2.5 if 7<=hour<18 else 0.0))
            states[native[key]]['attributes']['detailedForecast']=points
        http=FakeSupervisorHTTP(states)
        with tempfile.TemporaryDirectory() as td:
            app=build_runtime(opts,path=os.path.join(td,'state.sqlite3'),token='test-token',http=http,ws=FakeWS)
            try:
                # Match native.Ingest.run's real startup path: fetch each
                # configured entity through the read-only Supervisor client,
                # then connect the single Runtime without ending its stream.
                for role,entity in app.peer.ids.items():
                    current=app.peer.core.state(entity)
                    if role=='voltage':app.peer.voltage=current
                    else:app.peer.states[eid(role)]=current
                app.connect(reconcile_safe=False)
                app.step(app.peer.t+15)
                app.step(app.peer.t+15)
                ui=NativeDashboardRuntime(app).state()
                self.assertEqual(ui['mode'],'observe-only')
                self.assertEqual(ui['controller']['state'],'Disarmed')
                self.assertTrue(ui['learning']['profile_seeded'])
                self.assertEqual(ui['learning']['profile_complete_days'],7)
                self.assertIn(ui['read_only_preview']['status'],('available','physical_only'))
                self.assertTrue(ui['read_only_preview']['read_only'])
                self.assertIn('valid_until_local',ui['read_only_preview'])
                if ui['read_only_preview']['status']=='physical_only':
                    self.assertEqual(ui['read_only_preview']['kind'],'vo_only')
                    self.assertEqual(ui['read_only_preview']['vo_va']['va']['status'],'unavailable')
                    self.assertEqual(ui['vo']['quantities']['Q1']['kwh'],ui['read_only_preview']['vo_va']['q1_kwh'])
                    self.assertIn('Waiting for confirmed Amber pair',ui['va']['action'])
                else:
                    self.assertIn('Read-only preview:',ui['va']['action'])
                self.assertIn('start_local',ui['timeline'][0])
                self.assertIn('duration_hours',ui['timeline'][0])
                html=dashboard_html('test-token').decode()
                self.assertNotIn('Number(x.pv_kw)||0',html)
                self.assertIn('Price · ¢/kWh below $1, dollars otherwise',html)
                self.assertIn('FiT',html)
                self.assertNotIn('recorder',app.errors)
                self.assertEqual(app.j.db.execute('SELECT typeof(t) FROM climate LIMIT 1').fetchone()[0],'integer')
                self.assertGreaterEqual(ui['learning']['stored_observation_count'],3)
                self.assertEqual(ui['dispatch']['readback'],'Not enabled (observe-only)')
                self.assertEqual(app.ctrl.dev.log,[])
                self.assertFalse(any('/select_option' in p or '/set_value' in p or '/mqtt/publish' in p or '/notify/' in p
                                     for _,p,_ in http.calls))
            finally:app.stop()

    def test_disarmed_preview_is_unavailable_on_stale_soc_without_zero_fabrication(self):
        endpoint,app=self.make_app()
        stale=dict(endpoint.states[app.peer.ids['soc']])
        stale['last_updated']=iso(BASE-121);stale['last_reported']=iso(BASE-121)
        endpoint.states[app.peer.ids['soc']]=stale
        app.peer.states[eid('soc')]=stale
        app.connect(reconcile_safe=False)
        ui=NativeDashboardRuntime(app).state()
        self.assertEqual(ui['read_only_preview']['status'],'unavailable')
        self.assertEqual(ui['battery']['soc_percent'],70.)
        self.assertFalse(app.ctrl.armed)
        self.assertEqual(app.ctrl.dev.log,[])
        # Other fresh roles continue to enter the recorder independently.
        q=app.j.db.execute('SELECT home,ac,pv,soc,ev FROM telemetry_quality WHERE t=?',(BASE,)).fetchone()
        self.assertEqual(q,(1,1,1,1,0))

    def test_stale_pv_forecast_is_used_consistently_by_preview_and_active_resolver(self):
        endpoint,app=self.make_app()
        stale=dict(endpoint.states[app.peer.ids['pv']])
        stale['last_updated']=iso(BASE-121);stale['last_reported']=iso(BASE-121)
        endpoint.states[app.peer.ids['pv']]=stale
        app.peer.states[eid('pv')]=stale
        app.connect(reconcile_safe=False)
        self.assertTrue(app.source.observe().ready)
        self.assertIsNone(app.source.snapshot(BASE//300*300)['measurements']['pv_dc_kw'])
        self.assertEqual(app.preview['status'],'available')
        self.assertIn('current PV forecast (measured PV unavailable)',
                      app.preview['vo_va']['basis_notes'])
        p=app.source.observe()
        slot=BASE//300*300
        preview_target,preview_label,_=app.ctrl.resolve(p,BASE,slot,
            dispatch_override=app.preview_dispatch,record=False)
        active_target,active_label,_=app.ctrl.resolve(p,BASE,slot,
            dispatch_override=app.preview_dispatch,record=True)
        self.assertEqual((active_target,active_label),(preview_target,preview_label))
        self.assertIn('current PV forecast (measured PV unavailable)',
                      app.ctrl.last_decision_record['basis_notes'])
        self.assertFalse(app.ctrl.armed)
        self.assertEqual(app.ctrl.last_decision_snapshot()['vo']['status'],'complete')
        self.assertEqual(app.ctrl.dev.log,[])

    def test_vo_completes_without_confirmed_amber_while_va_and_dispatch_stay_blocked(self):
        _,app=self.make_app()
        app.connect(reconcile_safe=False)
        fit=dict(app.source.cache['fit'])
        fit['attributes']=dict(fit['attributes'],estimate=True)
        app.source.cache['fit']=fit
        plant=app.source.observe()
        self.assertTrue(plant.ready)
        self.assertFalse(plant.signal.confirmed)
        physical=app.source.physical_snapshot(BASE//300*300)
        current=physical['forecast_metadata']['amber_intervals'][0]
        self.assertIsNone(current['import_aud_kwh'])
        self.assertIsNone(current['export_aud_kwh'])
        target,label,_=app.ctrl.resolve(plant,BASE,BASE//300*300,
                                        dispatch_override=app.preview_dispatch,record=True)
        self.assertEqual(target.mode,'self')
        self.assertEqual(target.export,0.0)
        self.assertEqual(label,'safe')
        details=app.ctrl.last_decision_record
        self.assertEqual(details['vo']['status'],'complete')
        self.assertEqual(details['va']['status'],'unavailable')
        self.assertIsNone(details['decision'])
        self.assertTrue(all(isinstance(details[k],(int,float)) for k in
                            ('q1_kwh','q2_kwh','q3_kwh','q4_kwh')))
        self.assertIn('q1_first_deficit',details)
        self.assertIn('q1_obligations',details)
        self.assertIsInstance(details['q1_obligations'],list)
        app._refresh_read_only_preview(BASE)
        ui=NativeDashboardRuntime(app).state()
        self.assertEqual(ui['read_only_preview']['status'],'physical_only')
        self.assertEqual(ui['vo']['quantities']['Q1']['kwh'],details['q1_kwh'])
        self.assertEqual(ui['vo']['quantities']['Q1']['first_deficit'],details['q1_first_deficit'])
        self.assertEqual(ui['vo']['quantities']['Q1']['obligations'],details['q1_obligations'])
        self.assertIn('confirmed Amber',ui['va']['action'])
        self.assertEqual(app.ctrl.dev.log,[])

    def test_precomputed_vo_is_consumed_when_new_confirmed_amber_arrives(self):
        _,app=self.make_app()
        app.connect(reconcile_safe=False)
        precompute_at=BASE+270
        next_slot=BASE+300
        app.peer.t=precompute_at
        soc=row(precompute_at,70,'%')
        app.peer.states[eid('soc')]=soc
        app.source.cache['soc']=soc
        app.next=precompute_at
        calls=[];physical_snapshot=app.source.physical_snapshot
        def counted(slot):
            calls.append(slot)
            return physical_snapshot(slot)
        app.source.physical_snapshot=counted
        app.step(precompute_at)
        self.assertIsNotNone(app.ctrl.precomputed_vo)
        self.assertEqual(calls,[next_slot])
        self.assertEqual(app.ctrl.precomputed_vo['slot'],next_slot)
        preboundary=NativeDashboardRuntime(app).state()
        next_plan_row=next((x for x in preboundary['timeline'] if x['start_epoch']==next_slot),None)
        self.assertIsNotNone(next_plan_row)
        self.assertIsNotNone(next_plan_row['soc_percent'])
        old_plan=app.ctrl.precomputed_vo['plan']
        buy_points=[dict(x,value=.30) for x in app.source.cache['buy']['attributes']['forecast']]
        fit_points=[dict(x,value=.08) for x in app.source.cache['fit']['attributes']['forecast']]
        def leg(value,points):
            prior=dict(app.source.cache['buy'])
            prior.update(state=str(value),last_updated=iso(next_slot),last_reported=iso(next_slot))
            prior['attributes']=dict(prior['attributes'],start_time=iso(next_slot),
                end_time=iso(next_slot+300),estimate=False,data_source='polling',forecast=points)
            return prior
        app.peer.t=next_slot
        # The physical Vo snapshot was prepared before this update. When the
        # current pair confirms, both future Amber estimates have since changed.
        app.source.cache['buy']=leg(.30,buy_points)
        app.source.cache['fit']=leg(.08,fit_points)
        app.source.cache['buy']['attributes']['forecast']=[dict(x,value=.75) for x in buy_points]
        app.source.cache['fit']['attributes']['forecast']=[dict(x,value=.12) for x in fit_points]
        plant=app.source.observe()
        self.assertTrue(plant.signal.confirmed)
        seen=[];original_va=executor.va
        def capture(physical,slots,plan):
            seen.extend(slots)
            return original_va(physical,slots,plan)
        with patch.object(executor,'va',capture):
            target,label,_=app.ctrl.resolve(plant,next_slot,next_slot,
                dispatch_override=app.preview_dispatch,record=True)
        self.assertEqual(calls,[next_slot])
        self.assertIs(app.ctrl.precomputed_vo['plan'],old_plan)
        future=next(x for x in seen if x.start.timestamp()>next_slot)
        self.assertEqual(future.import_c_kwh,75.0)
        self.assertEqual(future.fit_c_kwh,12.0)
        self.assertIn('physical Vo precomputed before the Amber boundary',
                      app.ctrl.last_decision_record['basis_notes'])
        self.assertEqual(app.ctrl.last_decision_record['vo']['status'],'complete')
        self.assertNotEqual(label,'safe')
        self.assertEqual(app.ctrl.timing['vo_precompute']['status'],'ready')
        self.assertEqual(app.ctrl.timing['va_resolve']['status'],'vova_complete')
        self.assertEqual(app.ctrl.dev.log,[])

    def test_expired_preview_is_suppressed_by_dashboard_clock(self):
        _,app=self.make_app()
        app.connect(reconcile_safe=False)
        app.preview={'status':'available','kind':'vova','valid_until':BASE-1,
            'read_only':True,'target':{'mode':'sell','export_limit_kw':10},
            'vo_va':{'q1_kwh':0.0,'q2_kwh':1.0,'q3_kwh':0.0,'q4_kwh':0.0}}
        ui=NativeDashboardRuntime(app).state()
        self.assertEqual(ui['read_only_preview']['status'],'unavailable')
        self.assertIn('expired',ui['read_only_preview']['reason'].lower())
        self.assertNotIn('target',ui['read_only_preview'])
        html=dashboard_html('a'*32).decode()
        self.assertIn('id="browser-rendered"',html)
        self.assertIn('requestAnimationFrame',html)

    def test_dashboard_inline_script_uses_unique_lexical_bindings(self):
        # Catch the duplicate const declaration that stopped browser rendering.
        html=dashboard_html('a'*32).decode()
        self.assertEqual(html.count('const va='),1)
        self.assertIn('vaTiming=tr.va_resolve||{}',html)

    def test_confirmed_market_and_completed_controller_decision_reach_dashboard(self):
        _,app=self.make_app()
        app.connect(reconcile_safe=False)
        p=app.source.observe();slot=BASE//300*300
        target,label,_=app.ctrl.resolve(p,BASE,slot,
            dispatch_override=app.preview_dispatch,record=True)
        self.assertNotEqual(label,'safe')
        ui=NativeDashboardRuntime(app).state()
        self.assertTrue(ui['market']['confirmed'])
        self.assertAlmostEqual(ui['market']['import_aud_kwh'],p.signal.buy)
        self.assertAlmostEqual(ui['market']['export_aud_kwh'],p.signal.fit)
        self.assertTrue(ui['decision']['current_for_market'])
        self.assertIn(ui['va']['action'],ui['decision']['action'])
        self.assertEqual(ui['vo']['quantities']['Q1']['kwh'],app.ctrl.last_decision_record['q1_kwh'])
        self.assertEqual(ui['vo']['quantities']['Q1']['first_deficit'],
                         app.ctrl.last_decision_record['q1_first_deficit'])
        self.assertEqual(ui['vo']['quantities']['Q1']['obligations'],
                         app.ctrl.last_decision_record['q1_obligations'])
        self.assertEqual(ui['selected_intent']['source'],'read_only_preview')
        self.assertFalse(ui['selected_intent']['authorized'])
        self.assertEqual(ui['selected_intent']['intent'],ui['read_only_preview']['vo_va']['decision']['intent'].value)
        self.assertEqual(ui['selected_intent']['quantities']['Q1']['kwh'],ui['read_only_preview']['vo_va']['q1_kwh'])
        self.assertEqual(ui['execution']['stage'],'observe_only')
        self.assertIn('device readback',ui['execution']['readback'].lower())
        self.assertEqual(app.ctrl.dev.log,[])

    def test_dashboard_operational_cycle_log_is_bounded_and_not_per_wake(self):
        _,app=self.make_app()
        app.connect(reconcile_safe=False)
        app._last_cycle_log_signature=None
        with self.assertLogs('tyn.runtime',level='INFO') as captured:
            app._log_confirmed_cycle()
            app._log_confirmed_cycle()
        rows=[x for x in captured.output if 'confirmed_cycle ' in x]
        self.assertEqual(len(rows),1)
        self.assertIn('slot_utc=',rows[0])
        self.assertIn('import_aud_kwh=',rows[0])
        self.assertIn('fit_aud_kwh=',rows[0])
        self.assertIn('va_compute_ms=',rows[0])
        self.assertIn('profile=',rows[0])
        self.assertNotIn('sensor.',rows[0])

    def test_commissioning_state_contract_exposes_actual_va_and_readback_separately(self):
        endpoint,app=fixture(BASE,dispatch=synthetic_dispatch_settings(),synthetic_history=True)
        install_initial_states(endpoint,app)
        app.control_enabled=True
        app.preview_dispatch=synthetic_dispatch_settings()
        self.addCleanup(lambda:None if app.closed else app.stop())
        app.connect(reconcile_safe=False)
        p=app.source.observe();slot=BASE//300*300
        target,label,_=app.ctrl.resolve(p,BASE,slot,dispatch_override=app.preview_dispatch,record=True)
        self.assertNotEqual(label,'safe')
        ui=NativeDashboardRuntime(app).state()
        self.assertEqual(ui['mode'],'commissioning')
        self.assertEqual(ui['decision']['action'],ui['va']['action'])
        # Commissioned DISARM now publishes advisory-only state: a manually
        # recorded same-slot executor resolve is historical, not current.
        self.assertFalse(ui['decision']['current_for_market'])
        self.assertEqual(ui['selected_intent']['source'],'read_only_preview')
        self.assertFalse(ui['selected_intent']['authorized'])
        self.assertEqual(ui['timing']['execution_stage'],'disarmed')
        self.assertEqual(ui['execution']['stage'],'disarmed')
        self.assertEqual(ui['execution']['readback'],'No economic command is authorized; device SAFE is not claimed.')
        self.assertEqual(ui['dispatch']['readback_snapshot']['fields'],{})
        self.assertEqual(app.ctrl.dev.log,[])
        token='commissioning-test-csrf-token-0123456789abcd'
        server=ThreadingHTTPServer(('127.0.0.1',0),make_handler(
            lambda:NativeDashboardRuntime(app).state(),lambda _a,_p:'unused',token))
        server._tyn_test_peer_override=SUPERVISOR_INGRESS_PEER
        worker=Thread(target=server.serve_forever,daemon=True);worker.start()
        try:
            with urlopen(f'http://127.0.0.1:{server.server_port}/api/state',timeout=2) as response:
                payload=json.loads(response.read())
            self.assertEqual(payload['mode'],'commissioning')
            self.assertEqual(payload['decision']['action'],payload['va']['action'])
            self.assertFalse(payload['decision']['current_for_market'])
            self.assertEqual(payload['selected_intent']['source'],'read_only_preview')
            self.assertEqual(payload['execution']['stage'],'disarmed')
            self.assertEqual(payload['timing']['execution_stage'],'disarmed')
            self.assertEqual(app.ctrl.dev.log,[])
        finally:
            server.shutdown();worker.join(timeout=2);server.server_close()

    def test_dashboard_mobile_layout_collapses_cards_and_form_fields(self):
        html=dashboard_html('a'*32).decode()
        self.assertIn('@media(max-width:640px)',html)
        self.assertIn('.grid{grid-template-columns:minmax(0,1fr);gap:8px}',html)
        self.assertIn('.formgrid{grid-template-columns:minmax(0,1fr)}',html)

    def test_confirmed_exception_preview_does_not_fabricate_vova_quantities(self):
        _,app=self.make_app()
        app.connect(reconcile_safe=False)
        app.source.policy=replace(app.source.policy,negative=.5)
        buy=dict(app.source.cache['buy']);fit=dict(app.source.cache['fit'])
        buy['state']='0.01';fit['state']='0.005'
        app.source.cache['buy']=buy;app.source.cache['fit']=fit
        app._refresh_read_only_preview(app.peer.t)
        self.assertEqual(app.preview['status'],'available')
        self.assertEqual(app.preview['kind'],'exception')
        self.assertEqual(app.preview['reason'],'negative')
        self.assertIsNone(app.preview['vo_va'])
        ui=NativeDashboardRuntime(app).state()
        self.assertEqual(ui['read_only_preview']['kind'],'exception')
        html=dashboard_html('test-token').decode()
        self.assertEqual(ui['va_assessment']['status'],'not_applicable')
        self.assertEqual(ui['va_assessment']['label'],'Exception-only preview · Va not applicable')
        self.assertIn('Vo/Va quantities unavailable',html)
        self.assertNotIn('Number(vd.q1_kwh||0)',html)

    def test_rejected_contiguous_pv_bin_preserves_last_qualified_model(self):
        # An unusable Recorder bin blocks only that bin. It must not count as
        # fresh evidence, decay, or erase the prior qualified correction.
        endpoint,app=self.make_app()
        self.addCleanup(lambda:None if app.closed else app.stop())
        app.connect(reconcile_safe=False)
        tick=int(app.peer.t//300)*300
        t=tick+50
        app.peer.t=t
        app.source.clock=lambda:t
        poll=stamp(app.source.cache['poll']['state'])
        app.d['obs']={'t':tick-300,'p':poll,'j':t-45,'w':2500,'k':.97,
                      'q':1,'u':1,'v':True,'g':t-10,'pc':10}
        app.local.l['adaptive']=True
        app.local.l['shaded']={'t':tick-300,'p':poll,'m':.7,'h':180,
                               's':0,'f':0.,'a':0.,'r':0,'q':1,'u':1}
        app.peer.stats=lambda *args: (_ for _ in ()).throw(ValueError('missing recorder bin'))
        app.learn(t)
        self.assertAlmostEqual(app.local.l['shaded']['m'],.7)
        self.assertEqual(app.local.l['shaded']['h'],180)
        self.assertEqual(app.local.l['shaded']['t'],tick-300)
        self.assertEqual(app.local.l['shaded']['e'],tick)
        self.assertNotEqual(app.errors.get('learning'),'usable')

    def test_profile_recalibration_is_once_daily_and_preserves_last_valid_values(self):
        endpoint,app=self.make_app()
        self.addCleanup(lambda:None if app.closed else app.stop())
        app.connect(reconcile_safe=False)
        day=int(app.peer.t//86400)*86400
        from datetime import datetime,timezone
        local=dt(day).replace(hour=5,minute=0,second=0,microsecond=0)
        t=local.timestamp()
        previous=list(app.local.l['profile_kw'])
        app.local.l['profile_window_end']=local.timestamp()-86400
        calls=[]
        def missing(*args):
            calls.append(args)
            raise ValueError('missing settled recorder bucket')
        app.peer.stats=missing
        app.d.pop('profile_attempt_day',None)
        app.profile(t)
        app.profile(t+300)
        self.assertEqual(len(calls),1)
        self.assertEqual(app.local.l['profile_kw'],previous)
        self.assertEqual(app.d['profile_attempt_day'],local.date().isoformat())

    def test_profile_query_is_not_repeated_after_later_wake_rollback(self):
        # The daily Recorder query is part of a larger observation transaction.
        # A later failure rolls back its durable marker, so keep a process-local
        # day throttle across that rollback rather than querying seven days again
        # on each 15-second wake.
        endpoint,app=self.make_app()
        local=dt(BASE).replace(hour=5,minute=0,second=0,microsecond=0)
        t=local.timestamp()
        app.local.l['profile_window_end']=local.timestamp()-86400
        previous=list(app.local.l['profile_kw'])
        calls=[]
        def missing(*args):
            calls.append(args)
            raise ValueError('incomplete Recorder aggregate')
        app.peer.stats=missing
        app.d.pop('profile_attempt_day',None)
        saved=copy.deepcopy(app.d)
        app.local.batch=True
        app.j.db.execute('BEGIN IMMEDIATE')
        app.profile(t)
        self.assertEqual(len(calls),1)
        app.j.db.rollback()
        # Match Runtime.wake()'s state restoration after a downstream stage fails.
        app.d=saved
        app.local.d=app.d
        app.local.l=app.d['local']
        app.local.batch=False
        app.profile(t+300)
        self.assertEqual(len(calls),1)
        self.assertEqual(app.local.l['profile_kw'],previous)
        self.assertEqual(app.profile_attempt_day,local.date().isoformat())

    def test_profile_daily_throttle_survives_restart_after_committed_incomplete_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=tmp+'/state.sqlite'
            endpoint,app=fixture(BASE,path=path,dispatch=None,synthetic_history=True)
            local=dt(BASE).replace(hour=5,minute=0,second=0,microsecond=0)
            t=local.timestamp()
            app.local.l['profile_window_end']=local.timestamp()-86400
            calls=[]
            def missing(*args):
                calls.append(args)
                raise ValueError('incomplete Recorder aggregate')
            app.peer.stats=missing
            app.profile(t)
            self.assertEqual(len(calls),1)
            previous=list(app.local.l['profile_kw'])
            app.stop()

            endpoint2,app2=fixture(BASE+300,path=path,dispatch=None,synthetic_history=True)
            app2.peer.stats=missing
            app2.profile(t+300)
            self.assertEqual(len(calls),1)
            self.assertEqual(app2.local.l['profile_kw'],previous)
            self.assertEqual(app2.d['profile_attempt_day'],local.date().isoformat())
            app2.stop()

    def test_real_sell_preview_deadline_serializes_through_ingress(self):
        from dataclasses import asdict
        from datetime import timedelta
        from engine import Intent,Slot,va,vo
        from test_engine import T0,plant
        t=BASE+73  # Deliberately not on a five-minute boundary.
        decision_start=T0+timedelta(seconds=73)
        endpoint,app=self.make_app()
        self.addCleanup(lambda:None if app.closed else app.stop())
        app.connect(reconcile_safe=False)
        plant_state=plant(soc_kwh=15,reserve_kwh=5,normal_sell_cutoff_pct=20,
            eta_charge=1,eta_discharge=1,eta_grid_charge=1)
        slots=[Slot(decision_start,5,0,0,100,65,True),
               Slot(decision_start+timedelta(minutes=5),60,0,20,30,20,True)]
        plan=vo(plant_state,slots,next_pv_start=2,next_pv_end=2)
        engine_decision=va(plant_state,slots,plan)
        self.assertEqual(engine_decision.intent,Intent.SELL)
        self.assertIsNotNone(engine_decision.deadline)
        expected=engine_decision.deadline.isoformat()
        # Exercise the genuine engine Decision schema produced by resolve();
        # the native dashboard preview is read-only and has no command effect.
        app.preview={'status':'available','kind':'vova','reason':'test sale preview',
            'read_only':True,'valid_until':app.peer.t+300,
            'target':{'mode':'sell','export_limit_kw':10.0},
            'vo_va':{'decision':asdict(engine_decision),'q1_kwh':plan.q1_firm_need.kwh,
                'q2_kwh':plan.q2_saleable_kwh,'q3_kwh':plan.q3_surplus_pv_kwh,
                'q4_kwh':plan.q4_next_cycle_saleable_kwh,'issues':list(plan.issues)}}
        adapter=NativeDashboardRuntime(app)
        handler=make_handler(adapter.state,adapter.dispatch,'offline-test-csrf-token-0123456789abcd')
        server=ThreadingHTTPServer(('127.0.0.1',0),handler)
        server._tyn_test_peer_override=SUPERVISOR_INGRESS_PEER
        worker=Thread(target=server.serve_forever,daemon=True);worker.start()
        try:
            payload=json.loads(urlopen(f'http://127.0.0.1:{server.server_port}/api/state',timeout=2).read())
            deadline=payload['read_only_preview']['vo_va']['decision']['deadline']
            self.assertEqual(deadline,expected)
            self.assertIsNotNone(datetime.fromisoformat(deadline).utcoffset())
            self.assertFalse(app.ctrl.armed)
            self.assertEqual(app.ctrl.dev.log,[])
        finally:
            server.shutdown();worker.join(timeout=2);server.server_close()

    def test_recorder_failure_reports_safe_stage_then_next_tick_commits_observations(self):
        _,app=self.make_app()
        app.connect(reconcile_safe=False)
        self.assertEqual(app.preview['status'],'available')
        original=app.peer.elevated_buckets
        def fail_once():
            app.peer.elevated_buckets=original
            raise sqlite3.OperationalError('synthetic private detail must not be exposed')
        app.peer.elevated_buckets=fail_once
        app.peer.t=BASE+15
        app.wake({})
        self.assertEqual(app.errors['recorder'],'observation rolled back')
        self.assertEqual(app.preview['status'],'unavailable')
        self.assertIsNone(app.preview_key)
        detail=app.errors['recorder_detail']
        self.assertEqual(detail['type'],'OperationalError')
        self.assertEqual(detail['stage'],'elevated_bucket_read')
        self.assertNotIn('synthetic private detail',str(detail))
        self.assertEqual(app.j.db.execute('SELECT home,ac,pv,soc,ev FROM telemetry_quality WHERE t=?',(BASE+15,)).fetchone(),(0,0,0,0,0))
        app.peer.t=BASE+30
        app.wake({})
        self.assertNotIn('recorder',app.errors)
        self.assertNotIn('recorder_detail',app.errors)
        self.assertEqual(app.j.db.execute('SELECT COUNT(*) FROM telemetry WHERE t=?',(BASE+30,)).fetchone()[0],1)
        self.assertEqual(app.preview['status'],'available')
        self.assertFalse(app.ctrl.armed)
        self.assertEqual(app.ctrl.dev.log,[])

    def test_dashboard_exposes_only_redacted_sqlite_diagnostic_fields(self):
        _,app=self.make_app()
        app.errors['recorder']='observation rolled back'
        app.errors['recorder_detail']={'type':'OperationalError','name':'SQLITE_BUSY','code':5,
            'stage':'native_observation'}
        ui=NativeDashboardRuntime(app).state()
        row=next(x for x in ui['diagnostics'] if x['name']=='Observation transaction')
        self.assertEqual(row['state'],'observation rolled back')
        self.assertIn('SQLITE_BUSY',row['detail'])
        self.assertNotIn('SQL',row['detail'].upper().replace('SQLITE_BUSY',''))
        self.assertNotIn('SQLITE_BUSY',str(app.j.db))

if __name__=='__main__':
    import unittest
    unittest.main()
