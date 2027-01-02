"""Dashboard-only Va projection and synchronized chart regressions."""
import json
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace

from dashboard import NativeDashboardRuntime, dashboard_html, va_status_projection
from native import fixture, synthetic_dispatch_settings
from runtime import iso, stamp, row
from test_native_qualification import install_initial_states

BASE = int(stamp('2026-12-04T12:00:00+11:00'))
ZONE = __import__('zoneinfo').ZoneInfo('Australia/Sydney')


def signal(slot, *, confirmed=True, fault=False, polling=True):
    return SimpleNamespace(slot=slot, duration=300, confirmed=confirmed,
                           fault=fault, polling=polling)


def timing(slot, status='vova_complete', *, read_only=False):
    return {'slot_start': iso(slot), 'completed_at': iso(slot+0.008),
            'status': status, 'read_only': read_only}


class DashboardTwoChartTests(unittest.TestCase):
    def test_soc_fill_anchors_at_measured_now_and_forecasts_only_to_right(self):
        html=dashboard_html('a'*32).decode()
        self.assertIn("{at_epoch:now,soc_percent:anchorSoc,src:'Measured now'}",html)
        self.assertIn('x.start_epoch>now',html)
        self.assertIn('s.battery?.soc_percent',html)
        self.assertIn("measuredPath(soc,'soc_percent',d1,d1.ys,1,'#c5a4ec')",html)
        self.assertIn('const anchorSoc=Number.isFinite(currentSoc)?currentSoc:null',html)
        self.assertIn('aligned.get(bucket)[key]=value',html)
        self.assertIn("const complete=['pv_kw','load_kw','ess_kw','grid_kw'].every(key=>Number.isFinite(sample[key]))",html)
        self.assertIn('complete ? .92 : .56',html)
        self.assertIn('data-balance-incomplete="true"',html)
        self.assertIn('if(!complete)',html)
        self.assertIn('current=Number.isFinite(currentReserve)?currentReserve:prior?.reserve_percent',html)
        self.assertIn('Number.isFinite(currentReserve)',html)
        self.assertNotIn('span:nth-child(',html)
        self.assertIn("['Q4','Battery available to sell'",html)
        self.assertNotIn("'+k+' · '",html)
        record={'decision':{'intent':'self_consume'},'q4_kwh':None,
                'q4_status':'unavailable','q4_reason':'synthetic incomplete horizon',
                'deadlines':{}}
        quantities=NativeDashboardRuntime._decision_fields(None,record)['quantities']
        self.assertEqual(quantities['Q4']['kwh'],None)
        self.assertEqual(quantities['Q4']['status'],'unavailable')
        self.assertEqual(quantities['Q4']['reason'],'synthetic incomplete horizon')

    def test_va_projection_current_neutral_is_evaluated_not_unavailable(self):
        slot = BASE//300*300
        record = {'decision': {'intent': 'self_consume',
                               'reason_code': 'neutral_no_supported_economic_action'},
                  'va': {'status': 'ineligible'}}
        result = va_status_projection(record, timing(slot), signal(slot), {},
                                      slot+2, ZONE)
        self.assertEqual(result['status'], 'evaluated')
        self.assertTrue(result['current'])
        self.assertEqual(result['label'], 'Neutral self-consumption')
        self.assertEqual(result['action'], 'self_consume')
        self.assertEqual(result['slot_end'], datetime.fromtimestamp(slot+300, ZONE).isoformat())

    def test_va_projection_distinguishes_pending_price_pending_eval_blocked_and_exception(self):
        slot = BASE//300*300
        missing_pair = va_status_projection(None, {},
            signal(slot, confirmed=False), {'status': 'physical_only', 'kind': 'vo_only'},
            slot+1, ZONE)
        self.assertEqual(missing_pair['status'], 'pending_price')
        pair_before_evaluation = va_status_projection(None, timing(slot-300),
            signal(slot), {}, slot+1, ZONE)
        self.assertEqual(pair_before_evaluation['status'], 'pending_evaluation')
        self.assertIsNone(pair_before_evaluation['action'])
        blocked = va_status_projection(None, timing(slot, 'blocked_before_vova'),
            signal(slot), {}, slot+1, ZONE)
        self.assertEqual(blocked['status'], 'blocked')
        exception = va_status_projection(None, timing(slot, 'exception_or_guard'),
            signal(slot), {}, slot+1, ZONE)
        self.assertEqual(exception['status'], 'not_applicable')
        preview_exception = va_status_projection(None, timing(slot, 'blocked_before_vova', read_only=True),
            signal(slot), {'status': 'available', 'kind': 'exception', 'reason': 'negative'},
            slot+1, ZONE)
        self.assertEqual(preview_exception['status'], 'not_applicable')
        missing = va_status_projection(None, {}, signal(slot, confirmed=False, fault=True),
            {'status': 'unavailable', 'reason': 'forecast missing'}, slot+1, ZONE)
        self.assertEqual(missing['status'], 'blocked')

    def test_va_projection_shows_timestamped_previous_without_promoting_it(self):
        slot = BASE//300*300
        record = {'decision': {'intent': 'sell', 'reason_code': 'prior slot'}}
        result = va_status_projection(record, timing(slot-300),
            signal(slot, confirmed=False), {'status': 'unavailable'}, slot+1, ZONE)
        self.assertEqual(result['status'], 'pending_price')
        self.assertFalse(result['current'])
        self.assertEqual(result['previous']['slot_start'], iso(slot-300))

    def test_real_dashboard_state_keeps_completed_va_over_vo_only_preview(self):
        endpoint, app = fixture(BASE, dispatch=synthetic_dispatch_settings(),
                                synthetic_history=True)
        install_initial_states(endpoint, app)
        app.connect(reconcile_safe=False)
        self.addCleanup(lambda: None if app.closed else app.stop())
        slot = int(app.peer.t//300)*300
        app.ctrl.last_decision_record = {
            'decision': {'intent': 'self_consume',
                         'reason_code': 'neutral_no_supported_economic_action',
                         'explanation': 'No supported economic sale in this slot.',
                         'quantity_kwh': 0.0, 'deadline': None},
            'q1_kwh': 0.0, 'q2_kwh': 0.0, 'q3_kwh': 0.0, 'q4_kwh': 0.0,
            'va': {'status': 'ineligible'}, 'vo': {'status': 'complete'}}
        app.ctrl.timing['va_resolve'] = timing(slot)
        app.preview = {'status': 'physical_only', 'kind': 'vo_only',
                       'reason': 'Physical Vo available pending pair',
                       'read_only': True, 'valid_until': slot+120,
                       'vo_va': {'q1_kwh': 1.2, 'q2_kwh': 0.0,
                                 'q3_kwh': 0.0, 'q4_kwh': 0.0}}
        app.preview_key = None
        state = NativeDashboardRuntime(app).state()
        self.assertEqual(state['va_assessment']['status'], 'evaluated')
        self.assertEqual(state['va_assessment']['label'], 'Neutral self-consumption')
        self.assertEqual(state['va']['action'], 'self_consume')
        self.assertTrue(state['decision']['current_for_market'])
        self.assertEqual(state['execution']['stage'], 'observe_only')
        self.assertEqual(app.ctrl.dev.log, [])
        json.dumps(state, allow_nan=False)

    def test_real_dashboard_does_not_promote_old_neutral_during_current_unresolved_slot(self):
        endpoint, app = fixture(BASE, dispatch=synthetic_dispatch_settings(),
                                synthetic_history=True)
        install_initial_states(endpoint, app)
        app.connect(reconcile_safe=False)
        self.addCleanup(lambda: None if app.closed else app.stop())
        adapter = NativeDashboardRuntime(app)
        slot = int(app.peer.t//300)*300
        old = slot-300
        app.ctrl.last_decision_record = {
            'decision': {'intent': 'self_consume',
                         'reason_code': 'neutral_no_supported_economic_action',
                         'explanation': 'Prior neutral decision.',
                         'quantity_kwh': 0.0, 'deadline': None},
            'q1_kwh': 0.0, 'q2_kwh': 0.0, 'q3_kwh': 0.0, 'q4_kwh': 0.0,
            'va': {'status': 'ineligible'}, 'vo': {'status': 'complete'}}
        # First expose the completed old-slot result so the dashboard can
        # retain its actual timestamp, then make a current confirmed pair
        # visible while the new resolver has not completed.
        app.ctrl.timing['va_resolve'] = timing(old)
        first = adapter.state()
        self.assertEqual(first['va_assessment']['status'], 'pending_evaluation')
        app.ctrl.timing['va_resolve'] = {
            'slot_start': iso(slot), 'completed_at': iso(slot+0.02),
            'duration_ms': 0.2, 'status': 'not_resolved_for_current_slot',
            'read_only': False}
        current = adapter.state()
        self.assertEqual(current['va_assessment']['status'], 'pending_evaluation')
        self.assertFalse(current['va_assessment']['current'])
        self.assertIn('pending', current['decision']['action'].lower())
        self.assertFalse(current['decision']['current_for_market'])
        self.assertEqual(current['va_assessment']['previous']['action'], 'self_consume')
        self.assertEqual(current['va_assessment']['previous']['slot_start'], iso(old))
        self.assertEqual(current['execution']['stage'], 'observe_only')
        self.assertEqual(app.ctrl.dev.log, [])
        json.dumps(current, allow_nan=False)

    def test_unresolved_new_slot_never_borrows_its_timestamp_for_previous_decision(self):
        slot = BASE//300*300
        record = {'decision': {'intent': 'self_consume',
                               'reason_code': 'neutral_no_supported_economic_action'}}
        current_timing = {'slot_start': iso(slot), 'completed_at': iso(slot+0.02),
                          'status': 'not_resolved_for_current_slot'}
        result = va_status_projection(record, current_timing, signal(slot), {},
                                      slot+2, ZONE)
        self.assertEqual(result['status'], 'pending_evaluation')
        self.assertIsNone(result['action'])
        self.assertEqual(result['previous']['action'], 'self_consume')
        self.assertIsNone(result['previous']['evaluated_at'])
        self.assertTrue(result['previous']['timestamp_unavailable'])

    def test_current_read_only_preview_is_not_promoted_to_completed_controller_va(self):
        slot = BASE//300*300
        record = {'decision': {'intent': 'self_consume',
                               'reason_code': 'neutral_no_supported_economic_action'}}
        result = va_status_projection(record,
            {**timing(slot), 'read_only': True}, signal(slot), {}, slot+2, ZONE)
        self.assertEqual(result['status'], 'pending_evaluation')
        self.assertFalse(result['current'])
        self.assertIsNone(result['action'])

    def test_chart_preserves_partial_measured_bins_without_fabricating_balance(self):
        html=dashboard_html('a'*32).decode()
        # Grid is optional to the other measured series. The common minute bin
        # keeps every finite role and marks a missing stream instead of filling it.
        self.assertIn("for(const [rows,key] of [[pv,'pv_kw'],[load,'load_kw'],[ess,'ess_kw'],[grid,'grid_kw']])",html)
        self.assertIn("const bucket=Math.round(at/60)*60",html)
        self.assertIn("aligned.get(bucket)[key]=value",html)
        self.assertIn("data-balance-incomplete=\"true\"",html)
        self.assertIn("q.grid_kw===0",html)
        self.assertIn("Measured zero grid flow · line",html)
        self.assertIn("Forecast SOC · shaded %",html)
        self.assertIn("Measured SOC · solid line",html)
        self.assertIn("const complete=['pv_kw','load_kw','ess_kw','grid_kw'].every",html)
        self.assertIn("complete ? .92 : .56",html)

    def test_grid_meter_zero_and_signed_power_are_chart_only(self):
        endpoint, app = fixture(BASE, dispatch=synthetic_dispatch_settings(),
                                synthetic_history=True)
        install_initial_states(endpoint, app)
        app.connect(reconcile_safe=False)
        self.addCleanup(lambda: None if app.closed else app.stop())
        before = app.ctrl.last_decision_snapshot()
        minute = int(app.peer.t//60)*60
        app.peer.t = minute
        app.peer.grid_power = row(minute, 1000, 'W')
        app.peer._queue_grid_chart_sample(minute)
        app.peer.t = minute+30
        app.peer.grid_power = row(minute+30, -1000, 'W')
        app.peer._queue_grid_chart_sample(minute+30)
        # Individual display events stay in memory; they do not write or
        # commit SQLite, and preserve their time-weighted signed mean.
        self.assertEqual(app.j.db.execute("SELECT COUNT(*) FROM chart_samples WHERE role='grid_power'").fetchone()[0],0)
        app.peer.t = minute+60
        app.peer.record(app)
        mean = app.j.db.execute("SELECT source_at,value FROM chart_samples WHERE role='grid_power'").fetchone()
        self.assertEqual(mean,(float(minute+30),0.0))
        state = NativeDashboardRuntime(app).state()
        self.assertEqual(state['history']['grid'],[{'at_epoch':float(minute+30),
            'start_epoch':float(minute),'end_epoch':float(minute+60),'grid_kw':0.0}])
        self.assertEqual(state['grid']['power_kw'],-1.0)
        self.assertEqual(state['grid']['power_status'],'fresh')
        # A stale/missing interval is not filled with zero or carried forward.
        app.peer.t = minute+240
        app.peer.grid_power = {}
        app.peer._queue_grid_chart_sample(app.peer.t)
        app.peer.record(app)
        rows=app.j.db.execute("SELECT source_at,value FROM chart_samples WHERE role='grid_power' ORDER BY source_at").fetchall()
        self.assertEqual(rows,[(float(minute+30),0.0),(float(minute+90),-1000.0)])
        self.assertEqual(app.ctrl.last_decision_snapshot(), before)
        self.assertEqual(app.ctrl.dev.log, [])

    def test_chart_reconstructs_held_pv_zero_from_existing_valid_observations(self):
        endpoint,app=fixture(BASE,dispatch=synthetic_dispatch_settings(),synthetic_history=True)
        install_initial_states(endpoint,app);app.connect(reconcile_safe=False)
        self.addCleanup(lambda:None if app.closed else app.stop())
        db=app.j.db;minute=int(app.peer.t//60)*60;app.peer.t=minute+240
        db.execute("DELETE FROM chart_samples WHERE role='pv' AND source_at>=?",(minute,))
        # Full four quarter-minute observations, agreeing at zero, are held
        # HA history. A missing quarter and explicit unavailable sample differ.
        for bucket,quarters in ((minute,(0,15,30,45)),(minute+60,(0,15,45)),(minute+120,(0,15,30,45))):
            for offset in quarters:
                t=bucket+offset;available=not(bucket==minute+120 and offset==30)
                db.execute('INSERT OR REPLACE INTO telemetry(t,pv) VALUES(?,?)',(t,0. if available else None))
                db.execute('INSERT OR REPLACE INTO telemetry_quality VALUES(?,?,?,?,?,?)',(t,0,0,int(available),0,0))
        # Other measured streams present, including legitimate zero grid flow.
        for role,value in (('load',1000.),('battery_power',-1000.),('grid_power',0.)):
            db.execute('INSERT OR REPLACE INTO chart_samples VALUES(?,?,?)',(role,minute+30.,value))
        count=db.execute('SELECT COUNT(*) FROM chart_samples').fetchone()[0];before=list(app.ctrl.dev.log)
        s=NativeDashboardRuntime(app).state();pv=s['history']['pv']
        held=[x for x in pv if x.get('basis')=='held_ha_state']
        self.assertEqual(held,[{'at_epoch':float(minute+30),'pv_kw':0.0,'basis':'held_ha_state'}])
        self.assertEqual(db.execute('SELECT COUNT(*) FROM chart_samples').fetchone()[0],count)
        self.assertEqual(app.ctrl.dev.log,before)

    def test_neutral_va_display_uses_not_applicable_without_erasing_blocked_states(self):
        html=dashboard_html('a'*32).decode()
        self.assertIn("const neutral=assessed&&va.action==='self_consume'&&va.reason_code==='neutral_no_supported_economic_action'",html)
        self.assertIn("Va wait comparison",html)
        self.assertIn("Current confirmed prices",html)
        self.assertIn("market.confirmed===true&&count(market.import_aud_kwh)&&count(market.export_aud_kwh)",html)
        self.assertIn("fmtPrice(market.import_aud_kwh)",html)
        self.assertNotIn("Why now",html)
        self.assertIn("toFixed(2)} kWh",html)
        self.assertIn("neutral?'Not applicable':'Unavailable · no comparison recorded'",html)
        self.assertIn("Raw decision rationale",html)
        self.assertIn("Raw decision rationale",html)
        self.assertIn('metric-label',html)
        self.assertIn('metric-value',html)
        self.assertNotIn("no price re-ranking",html)
        # A missing/blocked assessment is still not presented as a neutral
        # economic comparison.
        slot=BASE//300*300
        blocked=va_status_projection(None,timing(slot,'blocked_before_vova'),signal(slot),{},slot+1,ZONE)
        missing=va_status_projection(None,{},signal(slot,confirmed=False),{},slot+1,ZONE)
        self.assertEqual(blocked['status'],'blocked')
        self.assertEqual(missing['status'],'pending_price')

    def test_synchronized_chart_state_has_synthetic_history_and_covered_vo_baseline(self):
        endpoint,app=fixture(BASE,dispatch=synthetic_dispatch_settings(),synthetic_history=True)
        install_initial_states(endpoint,app)
        app.connect(reconcile_safe=False)
        self.addCleanup(lambda:None if app.closed else app.stop())
        now=app.peer.t
        slot=int(now//300)*300
        app.ctrl.precompute_vo(slot,dispatch_override=app.preview_dispatch)
        for n in range(72,0,-1):
            at=now-n*300
            values={'pv':1500.0+n*5,'load':700.0+n,'battery_power':350.0 if n%2 else -250.0,
                    'grid_power':500.0 if n%3 else -400.0,'soc':68.0+n/36.0}
            for role,value in values.items():
                app.j.db.execute('INSERT OR REPLACE INTO chart_samples(role,source_at,value) VALUES(?,?,?)',
                                 (role,at,value))
            app.j.db.execute('INSERT OR REPLACE INTO chart_prices(slot,start_at,end_at,buy,fit,source_at) VALUES(?,?,?,?,?,?)',
                             (at,at,at+300,.27+(n%4)*.01,.07+(n%3)*.005,at))
        app.j.db.commit()
        state=NativeDashboardRuntime(app).state()
        self.assertGreaterEqual(len(state['timeline']),120)
        self.assertLessEqual(state['timeline'][0]['start_epoch'],now)
        self.assertGreaterEqual(state['timeline'][-1]['end_epoch'],now+24*3600)
        self.assertTrue(all(x['pv_kw'] is not None and x['load_kw'] is not None for x in state['timeline']))
        self.assertTrue(any(x['grid_kw'] is not None and x['ess_kw'] is not None and x['soc_percent'] is not None
                            for x in state['timeline']))
        for role in ('pv','load','ess','grid','soc','prices'):
            self.assertGreaterEqual(len(state['history'][role]),60,role)
        self.assertTrue(any(x['grid_kw']<0 for x in state['history']['grid']))
        self.assertTrue(any(x['grid_kw']>0 for x in state['history']['grid']))
        self.assertTrue(all(x['import_aud_kwh'] is not None and x['export_aud_kwh'] is not None
                            for x in state['history']['prices']))
        self.assertIn('not a Va command schedule',state['chart_projection'])

    def test_two_chart_markup_has_distinct_axes_and_accurate_interval_contract(self):
        html = dashboard_html('a'*32).decode()
        for expected in ('id="chart-balance"', 'id="chart-market"',
                         'fixed ±14', 'Price · ¢/kWh', 'NOW',
                         'Forecast SOC · shaded %',
                         'forecast physical grid flow (not scheduled trades)',
                         'A true zero remains visible; unavailable intervals remain gaps.',
                         'Vo physical baseline', 'row.start_epoch', 'row.end_epoch',
                         'const width=Math.max(.5,x2-x1)'):
            self.assertIn(expected, html)
        self.assertIn("q.grid_kw>0?'#b699e9':q.grid_kw<0?'#d9ca55'", html)
        self.assertNotIn('chart-tooltip',html)
        self.assertNotIn('onpointermove',html)
        self.assertIn('if(q.grid_kw===0)',html)
        self.assertIn('fill-opacity=".16"',html)
        self.assertIn("row.grid_kw", html)
        self.assertIn("key==='load_kw'?-Math.abs(raw):raw", html)
        self.assertIn("window.matchMedia('(max-width:640px)')", html)

    def test_vo_display_projection_persists_past_authority_precompute_window(self):
        endpoint,app=fixture(BASE,dispatch=synthetic_dispatch_settings(),synthetic_history=True)
        install_initial_states(endpoint,app)
        app.connect(reconcile_safe=False)
        self.addCleanup(lambda:None if app.closed else app.stop())
        slot=int(app.peer.t//300)*300
        self.assertTrue(app.ctrl.precompute_vo(slot,dispatch_override=app.preview_dispatch))
        adapter=NativeDashboardRuntime(app)
        first=adapter.state()
        self.assertTrue(any(x['ess_kw'] is not None for x in first['timeline']))
        # The executor cache is intentionally discarded after its short
        # pre-boundary window; the dashboard's copy remains display-only.
        app.peer.t=slot+301
        app.ctrl.precomputed_vo=None
        second=adapter.state()
        self.assertTrue(any(x['ess_kw'] is not None for x in second['timeline']))
        self.assertIn('not a Va command schedule',second['chart_projection'])
        self.assertIn('no future signed grid-flow schedule',second['chart_projection'])
        self.assertTrue(all(x['vo_projection_age_seconds']>=0 for x in second['timeline'] if x['vo_projection_at'] is not None))
        self.assertEqual(app.ctrl.dev.log,[])

    def test_current_confirmed_va_grid_exchange_is_distinct_from_vo_projection(self):
        endpoint,app=fixture(BASE,dispatch=synthetic_dispatch_settings(),synthetic_history=True)
        install_initial_states(endpoint,app)
        slot=int(BASE//300)*300
        points=[dict(time=iso(slot),value=.30),dict(time=iso(slot+300),value=.05),
                dict(time=iso(slot+600),value=.05)]
        for key,value in (('buy',.30),('fit',.08)):
            app.peer.states['sensor.'+key]=row(BASE,value,'$/kWh',start_time=iso(slot),
                end_time=iso(slot+300),estimate=False,data_source='polling',forecast=points)
        app.connect(reconcile_safe=False)
        self.addCleanup(lambda:None if app.closed else app.stop())
        # A current computed economic record is displayable while operator ARM
        # is requested, without claiming actual actuation from the chart.
        app.arm_requested=True
        app.ctrl.last_decision_record={'decision':{'intent':'sell','grid_kw':1.25,
            'ess_kw':0.0,'quantity_kwh':1.25,'deadline':None,'explanation':'Current confirmed sale.'},
            'q1_kwh':0,'q2_kwh':1.25,'q3_kwh':0,'q4_kwh':0,'va':{'status':'eligible'}}
        app.ctrl.timing['va_resolve']=timing(slot)
        state=NativeDashboardRuntime(app).state()
        self.assertEqual(state['va_current_grid']['kw'],1.25)
        self.assertEqual(state['va_current_grid']['slot_start'],datetime.fromtimestamp(slot,ZONE).isoformat())
        self.assertEqual(next(x for x in state['timeline'] if x['start_epoch']==slot)['va_grid_kw'],1.25)
        self.assertIn('no future signed grid-flow schedule',state['chart_projection'])
        # The same cached record after DISARM is historical, not a current
        # executor grid exchange.
        app.arm_requested=False
        disarmed=NativeDashboardRuntime(app).state()
        self.assertIsNone(disarmed['va_current_grid']['kw'])
        self.assertIsNone(next(x for x in disarmed['timeline'] if x['start_epoch']==slot)['va_grid_kw'])
        self.assertEqual(app.ctrl.dev.log,[])


if __name__ == '__main__':
    unittest.main()
