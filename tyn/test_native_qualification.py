"""Synthetic qualification of the fake native lifecycle, executor and guards."""
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, main
from unittest.mock import patch

import executor as executor_module
from engine import Decision, Intent
from executor import Controller, DispatchSettings
from forecaster import ForecastInputs, ForecastProvider
from native import fixture, synthetic_dispatch_settings
from runtime import eid, row, stamp, dt
from runtime_types import Fake, HA, Journal, MODES, Plant, Signal, Target

BASE = int(stamp('2026-12-04T12:00:00+11:00'))
ISO = lambda t: datetime.fromtimestamp(t, timezone.utc).isoformat()


def install_initial_states(endpoint, app):
    for role, entity in app.peer.ids.items():
        if role == 'voltage':
            app.peer.voltage = endpoint.states[entity]
        else:
            app.peer.states[eid(role)] = endpoint.states[entity]


def synthetic_snapshot(slot, p, *, pv=2.0, load=.4, fit=.08, buy=.30):
    values = [pv, 0.0, 0.0, 2.0, 2.0, 0.0, 0.0]
    slots = [dict(start=ISO(slot+i*300), duration_hours=5/60,
                  pv_dc_kw=x, load_ac_kw=load, reserve_soc=.15)
             for i, x in enumerate(values)]
    prices = [dict(start=ISO(slot+i*300), end=ISO(slot+(i+1)*300),
                   import_aud_kwh=buy, export_aud_kwh=fit) for i in range(7)]
    return dict(as_of=ISO(slot),
        forecast_metadata=dict(pv_boundary='NET_AC', pv_measurement_boundary='NET_AC',
                               amber_intervals=prices),
        measurements=dict(soc=p.soc, load_ac_kw=load, pv_dc_kw=pv), slots=slots)


def direct_controller(*, fit=.08, buy=.30, threshold=.01, manual='auto',
                      manual_until=0., observed_offset=10, issued_offset=10,
                      ready=True, soc=.70):
    slot = BASE//300*300
    now = slot + 15
    clock = [now]
    signal = Signal(slot, buy, fit, confirmed=True, polling=True,
                    issued=slot+issued_offset)
    plant = Plant(slot+observed_offset, soc, .10, .20, signal, ready=ready,
                  remote=True, grid='on', healthy=True, glide_enabled=True,
                  schedule_valid=True, manual=manual, manual_until=manual_until,
                  spike_authorised=True, spike=1.0, spike_floor=.15)
    settings = DispatchSettings(32.24,16.8,19.2,12,12,10,.98,.98,
                                .9934693877551021,91.4,threshold)
    forecast = SimpleNamespace(snapshot=lambda s: synthetic_snapshot(s, plant, fit=fit, buy=buy))
    c = Controller(Fake(), Journal(':memory:'), lambda:clock[0], lambda:plant,
                   forecast, settings)
    return c, plant, clock, slot


class Qualification(TestCase):

    def test_real_provider_preserves_current_price_row_and_engine_minutes(self):
        """EV timestamps affect integrated load, never split authority rows."""
        for active in (False,True):
            with self.subTest(active=active):
                c,p,clock,slot=direct_controller(observed_offset=10.25)
                prices=((slot,slot+300,.30),(slot+300,slot+1800,.25))
                source=ForecastInputs(observed_at=slot+10.25,soc=p.soc,pv_net_ac_kw=2.,
                    raw_pv_points=tuple((slot+900+n*1800,2.) for n in range(49)),
                    pv_issued_at=slot,pv_forecast_valid_until=slot+30*3600,
                    base_load_kw=.4,load_profile_kw=(.4,)*24,load_profile_as_of=slot-3600,
                    load_profile_complete_days=7,load_profile_excludes_ev=True,
                    load_profile_excludes_ac=True,physical_factor=1.,
                    physical_factor_as_of=slot-3600,
                    import_price_intervals=prices,export_price_intervals=prices,
                    ev_active=active,ev_active_until=slot+900,
                    ev_plan_committed=True,ev_plan_start=slot+900,
                    ev_plan_end=slot+1800,ev_plan_kw=6.,
                    ev_plan_expires_at=slot+1800,
                    ev_power_kw=6. if active else 0.)
                c.forecast=ForecastProvider(source,clock=lambda:clock[0])
                captured=[];original=executor_module.decide
                def capture(plant,slots,**kwargs):
                    captured.extend(slots)
                    return original(plant,slots,**kwargs)
                dawn=datetime.fromtimestamp(slot+1800,timezone.utc)
                dusk=datetime.fromtimestamp(slot+3600,timezone.utc)
                with patch.object(Controller,'_cycle',return_value=(dawn,dusk)), \
                     patch.object(executor_module,'decide',side_effect=capture):
                    c.resolve(p,clock[0],slot,record=False)
                self.assertGreater(len(captured),2)
                first=captured[0]
                self.assertEqual(first.start.timestamp(),slot)
                self.assertEqual(first.minutes,5)
                self.assertTrue(first.current_interval)
                self.assertTrue(first.confirmed)
                self.assertEqual(first.import_c_kwh,30.)
                self.assertEqual(first.fit_c_kwh,8.)
                # The current row uses the separately observed plant load;
                # future provider rows carry EV power-time averages.
                self.assertAlmostEqual(first.load_kw,.4914,places=6)
                future=next(x for x in captured if x.start.timestamp()==slot+900)
                self.assertEqual(future.minutes,15)
                self.assertFalse(future.current_interval)
                self.assertAlmostEqual(future.load_kw,6.4914,places=7)

    def test_resolver_marks_only_first_timestamped_reserve_as_current_floor(self):
        c, p, clock, slot = direct_controller()
        snapshot = synthetic_snapshot(slot, p)
        reserves = (.15, .10, .05)
        for row_data, value in zip(snapshot['slots'], reserves):
            row_data['reserve_soc'] = value
        c.forecast.snapshot = lambda requested: snapshot
        captured = []
        original = executor_module.decide

        def capture(plant, slots, **kwargs):
            captured.extend(slots)
            return original(plant, slots, **kwargs)

        with patch.object(executor_module, 'decide', side_effect=capture):
            c.resolve(p, clock[0], slot, record=False)
        self.assertGreaterEqual(len(captured), 3)
        self.assertTrue(captured[0].current_interval)
        self.assertTrue(all(x.current_interval is False for x in captured[1:]))
        self.assertEqual([round(x.reserve_kwh/c.dispatch.capacity_kwh, 2)
                          for x in captured[:3]], list(reserves))

    def test_real_provider_accepts_overnight_solcast_issue_and_crosses_midnight(self):
        start=int(datetime(2026,12,4,23,55,tzinfo=__import__('zoneinfo').ZoneInfo('Australia/Sydney')).timestamp())
        endpoint,app=fixture(start,dispatch=synthetic_dispatch_settings(),synthetic_history=True)
        self.addCleanup(lambda: None if app.closed else app.stop())
        install_initial_states(endpoint,app)
        app.connect()
        slot=start//300*300
        now=slot+15
        app.source.clock=lambda:now
        app.peer.t=now
        original_issue=now-13*3600
        app.source.cache['poll']=row(now,ISO(original_issue))
        app.source.cache['field']=row(now,'estimate')
        snap=app.source.snapshot(slot)
        self.assertIsNotNone(snap)
        self.assertEqual(snap['forecast_metadata']['pv_issued_at'],ISO(original_issue))
        self.assertEqual(snap['forecast_metadata']['solcast_polled_at'],ISO(original_issue))
        self.assertEqual(snap['forecast_metadata']['pv_profile_generated_at'],ISO(now))
        self.assertTrue(snap['forecast_metadata']['refill_horizon_complete'])
        self.assertGreater(datetime.fromisoformat(snap['slots'][-1]['start']).timestamp(),slot+24*3600)
        # A future poll and invalid source marker are rejected. Missing later
        # days cap the physical bridge; they do not erase valid earlier rows.
        app.source.cache['poll']=row(now,ISO(now+1))
        self.assertIsNone(app.source.snapshot(slot))
        app.source.cache['poll']=row(now,ISO(original_issue))
        app.source.cache['field']=row(now,'actual')
        self.assertIsNone(app.source.snapshot(slot))
        app.source.cache['field']=row(now,'estimate')
        saved_tomorrow=app.source.cache['tomorrow']['attributes']['detailedForecast']
        saved_third=app.source.cache['third']['attributes']['detailedForecast']
        app.source.cache['tomorrow']['attributes']['detailedForecast']=saved_tomorrow[:4]
        app.source.cache['third']['attributes']['detailedForecast']=[]
        partial=app.source.snapshot(slot)
        self.assertIsNotNone(partial)
        self.assertLess(datetime.fromisoformat(partial['forecast_metadata']['physical_horizon_end']).timestamp(),slot+72*3600)
        app.source.cache['tomorrow']['attributes']['detailedForecast']=saved_tomorrow
        app.source.cache['third']['attributes']['detailedForecast']=saved_third
        app.source.cache['third']['attributes']['dataCorrect']=False
        partial=app.source.snapshot(slot)
        self.assertIsNotNone(partial)
        self.assertLess(datetime.fromisoformat(partial['forecast_metadata']['physical_horizon_end']).timestamp(),slot+72*3600)

    def test_native_runtime_actual_forecast_provider_drives_sale_and_release(self):
        endpoint, app = fixture(BASE, dispatch=synthetic_dispatch_settings(),
                                synthetic_history=True)
        self.addCleanup(lambda: None if app.closed else app.stop())
        install_initial_states(endpoint, app)
        app.connect()
        self.assertTrue(app.source.observe().ready)
        self.assertEqual(app.source.inputs.load_profile_complete_days,7)
        snapshot_impl = app.source.snapshot.__func__
        slot = BASE//300*300
        # Feed raw synthetic Solcast and Amber attributes; do not replace snapshot().
        for key in ('today','tomorrow','third'):
            for point in app.source.cache[key]['attributes']['detailedForecast']:
                hour = dt(stamp(point['period_start'])+900).hour
                point['pv_estimate'] = 2.5 if 7 <= hour < 16 else 0.0
        tariff_points = [dict(time=ISO(slot),value=.08),
                         dict(time=ISO(slot+300),value=.03)]
        tariff_points.extend(dict(time=ISO(slot+300+n*1800),value=.03)
                             for n in range(1,61))
        for key,price in (('buy',.30),('fit',.08)):
            app.source.cache[key] = row(BASE,price,'$/kWh',
                start_time=ISO(slot),end_time=ISO(slot+300),estimate=False,
                data_source='polling',forecast=tariff_points)
        app.ctrl.arm()
        app.step(BASE+15,[('pv',row(BASE+15,2000,'W')),
                          ('load',row(BASE+15,400,'W'))])
        self.assertIs(app.source.snapshot.__func__,snapshot_impl)
        snap = app.source.snapshot(slot)
        self.assertIsNotNone(snap)
        self.assertEqual(snap['forecast_metadata']['pv_boundary'],'NET_AC')
        self.assertTrue(snap['forecast_metadata']['refill_horizon_complete'])
        self.assertEqual(app.ctrl.reason,'VALUE_EXPORT')
        self.assertEqual(app.ctrl.last_decision_record['decision']['intent'],Intent.SELL)
        self.assertAlmostEqual(app.ctrl.last_decision_record['decision']['quantity_kwh'],5/6)
        self.assertEqual(app.ctrl.dev.values['mode'],'sell')
        self.assertEqual(app.ctrl.dev.values['export'],10.0)
        self.assertEqual(app.ctrl.dev.values['discharge'],19.2)
        self.assertEqual(app.ctrl.readback_snapshot()['fields']['mode'],'sell')
        app.stop()
        self.assertFalse(app.ctrl.armed)
        self.assertEqual(app.ctrl.dev.read('mode'),'self')
        self.assertEqual(app.ctrl.dev.read('export'),0.0)

    def test_native_runtime_startup_clean_decision_manual_and_readback(self):
        endpoint, app = fixture(BASE, dispatch=synthetic_dispatch_settings(),
                                synthetic_history=True)
        self.addCleanup(lambda: None if app.closed else app.stop())
        install_initial_states(endpoint, app)
        # The fixture includes a complete seven-day profile and timestamped 5m learning rows.
        app.connect()
        self.assertTrue(app.online)
        self.assertTrue(app.source.observe().ready)
        self.assertEqual(app.source.inputs.load_profile_complete_days, 7)
        self.assertFalse(app.ctrl.armed)
        self.assertEqual(app.ctrl.dev.log, [])
        app.source.snapshot = lambda s: synthetic_snapshot(s, app.source.observe(), pv=2, load=.4)
        app.ctrl.arm()  # explicit operator action after read-only reconciliation
        app.step(BASE+15, [('pv',row(BASE+15,2000,'W')),
                           ('load',row(BASE+15,400,'W'))])
        self.assertEqual(app.ctrl.reason, 'VALUE_EXPORT')
        self.assertEqual(app.ctrl.dev.values['mode'], 'sell')
        self.assertEqual(app.ctrl.dev.values['export'], 10.0)
        self.assertEqual(app.ctrl.readback_snapshot()['fields']['mode'], 'sell')
        self.assertIn(('mode','sell'), app.ctrl.dev.log)
        app.manual_dispatch('charge_pv')
        self.assertEqual(app.ctrl.reason, 'manual charge')
        self.assertEqual(app.ctrl.dev.values['mode'], 'buy')
        self.assertEqual(app.ctrl.dev.values['export'], 0.0)
        self.assertGreater(app.d['manual_until'], BASE+15)
        # Learning is supplied by the synthetic recorder rows, not omitted or fabricated by forecast code.
        app.peer.t = BASE+45
        app.source.cache['pv'] = row(BASE+45,2000,'W')
        app.source.cache['load'] = row(BASE+45,400,'W')
        app.source.cache['soc'] = row(BASE+45,70,'%')
        app.wake({})
        self.assertEqual(app.d['assessment']['reason'], 'usable')
        # Shutdown drains the forced profile, verifies readback, and disarms.
        app.stop()
        self.assertFalse(app.ctrl.armed)
        self.assertEqual(app.ctrl.dev.values['mode'], 'self')
        self.assertEqual(app.ctrl.dev.values['export'], 0.0)
        self.assertEqual(app.ctrl.dev.read('mode'), 'self')
        self.assertEqual(app.ctrl.dev.read('export'), 0.0)


    def test_native_runtime_manual_timer_expires_back_to_automatic(self):
        endpoint, app = fixture(BASE, dispatch=synthetic_dispatch_settings(),
                                synthetic_history=True)
        self.addCleanup(lambda: None if app.closed else app.stop())
        install_initial_states(endpoint, app)
        app.connect()
        app.source.snapshot = lambda s: synthetic_snapshot(s, app.source.observe())
        app.ctrl.arm()
        until = app.manual_dispatch('charge_pv')
        self.assertEqual(app.ctrl.dev.values['mode'], 'buy')
        now = int(until + 15)
        slot = now//300*300
        app.peer.t = now
        for key, val, unit in (('pv',2000,'W'),('load',400,'W'),
                               ('soc',70,'%'),('ac',0,'kW')):
            app.source.cache[key] = row(now,val,unit)
        def leg(value):
            return row(now,value,'$/kWh',start_time=ISO(slot),end_time=ISO(slot+300),
                       estimate=False,data_source='polling',
                       forecast=[dict(time=ISO(slot+j),value=value)
                                 for j in (0,300,600,2400,4200)])
        app.source.cache['buy'] = leg(.30)
        app.source.cache['fit'] = leg(.08)
        app.source.snapshot = lambda s: synthetic_snapshot(s, app.source.observe())
        # Deterministically cover the race where the independent heartbeat
        # observes the timer expiry just before the ordinary runtime wake.
        # SAFE must remain a full boundary for this wake; auto dispatch may
        # resume on a later wake from the current confirmed pair.
        self.assertTrue(app.ctrl.heartbeat_check())
        self.assertEqual(app.ctrl.reason,'SAFE_VERIFIED')
        app.wake({})
        self.assertEqual(app.d.get('manual_mode'),'auto')
        self.assertNotIn('manual_until',app.d)
        self.assertEqual(app.ctrl.reason,'SAFE_VERIFIED')
        self.assertEqual(app.ctrl.dev.values['mode'],'self')
        self.assertTrue(app.arm_requested)
        # Automatic dispatch resumes on a later wake after this SAFE boundary,
        # using the still-current confirmed price pair from the synthetic
        # snapshot rather than the expired manual authority.
        later=now+15
        app.peer.t=later
        for key,val,unit in (('pv',2000,'W'),('load',400,'W'),
                             ('soc',70,'%'),('ac',0,'kW')):
            app.source.cache[key]=row(later,val,unit)
        app.wake({})
        self.assertEqual(app.ctrl.reason,'VALUE_EXPORT')
        self.assertEqual(app.ctrl.dev.values['mode'],'sell')
        app.stop()
        self.assertEqual(app.ctrl.dev.read('mode'),'self')

    def test_native_runtime_wake_detects_manual_expiry_without_heartbeat(self):
        endpoint,app=fixture(BASE,dispatch=synthetic_dispatch_settings(),
                             synthetic_history=True)
        self.addCleanup(lambda:None if app.closed else app.stop())
        install_initial_states(endpoint,app)
        app.connect()
        app.safety_heartbeat.stop()
        app.source.snapshot=lambda s:synthetic_snapshot(s,app.source.observe())
        app.ctrl.arm()
        until=app.manual_dispatch('charge_pv')
        now=int(until+15);slot=now//300*300
        app.peer.t=now
        for key,val,unit in (('pv',2000,'W'),('load',400,'W'),
                             ('soc',70,'%'),('ac',0,'kW')):
            app.source.cache[key]=row(now,val,unit)
        def leg(value):
            return row(now,value,'$/kWh',start_time=ISO(slot),end_time=ISO(slot+300),
                       estimate=False,data_source='polling',
                       forecast=[dict(time=ISO(slot+j),value=value)
                                 for j in (0,300,600,2400,4200)])
        app.source.cache['buy']=leg(.30)
        app.source.cache['fit']=leg(.08)
        app.wake({})
        self.assertEqual(app.d.get('manual_mode'),'auto')
        self.assertEqual(app.ctrl.reason,'SAFE_VERIFIED')
        self.assertEqual(app.ctrl.dev.values['mode'],'self')
        self.assertTrue(app.arm_requested)

    def test_curtailment_threshold_units_and_neutral_caps(self):
        low, _, _, slot = direct_controller(fit=.005, threshold=.01)
        low_target, _, _ = low.resolve(low.observe(), slot+15, slot)
        self.assertEqual(low_target.export, 0.0)  # 0.5c < configured 1.0c
        at, _, _, slot = direct_controller(fit=.01, threshold=.01)
        at_target, _, _ = at.resolve(at.observe(), slot+15, slot)
        self.assertEqual(at_target.export, 10.0)  # 1.0c is inclusive
        # The native bridge gives rationing a 10 kW permission. Executor must still clamp it.
        q1 = SimpleNamespace(q1_firm_need=SimpleNamespace(kwh=1),
            q2_saleable_kwh=0,q3_surplus_pv_kwh=0,q4_next_cycle_saleable_kwh=0,issues=())
        ration = Decision(Intent.RATION_ESS,-1,0,1,None,'grid supports load',
                          'chronological_grid_to_load_ration',10,0)
        low2, _, _, slot = direct_controller(fit=.005, threshold=.01)
        with patch('executor.decide', return_value=(q1,ration)):
            target, reason, _ = low2.resolve(low2.observe(),slot+15,slot)
        self.assertEqual(reason,'RATION_ESS')
        self.assertEqual(target.export,0.0)

    def test_sale_export_tranche_is_not_total_discharge_ceiling(self):
        # Reproduce the sub-kW sale, then increase household load to include
        # EV charging and approach the PCS ceiling. The dispatch authority uses
        # separate limits: no stale load snapshot can throttle local discharge.
        # Fake gateway checks commands/readback; it is not an inverter simulator.
        for pv, load, export, ess, discharge, pcs in (
            (0., .65, .24, .24, 19.2, 12.),
            (0., 6.65, .24, .24, 19.2, 12.),
            (0., 11.9, .24, .24, 19.2, 12.),
            (2., .65, 1.59, .24, 7., 8.),
            (2., .65, 1.35, 0., 7., 8.),
            (0., .65, 0., 0., 7., 8.),
        ):
            with self.subTest(pv=pv, load=load, export=export, ess=ess,
                              discharge=discharge, pcs=pcs):
                c, p, _, slot = direct_controller(fit=.125, buy=.486)
                c.dispatch = replace(c.dispatch, discharge_kw=discharge, pcs_kw=pcs)
                c.forecast.snapshot = lambda s: synthetic_snapshot(
                    s, p, pv=pv, load=load, fit=.125, buy=.486)
                plan = SimpleNamespace(q1_firm_need=SimpleNamespace(kwh=0),
                    q2_saleable_kwh=1, q3_surplus_pv_kwh=0,
                    q4_next_cycle_saleable_kwh=0, issues=())
                sale = Decision(Intent.SELL, export, ess, export/12, None,
                                'fixture', 'sale tranche', export, 0)
                with patch('executor.decide', return_value=(plan,sale)):
                    target, reason, _ = c.resolve(p, slot+15, slot)
                self.assertEqual(reason, 'VALUE_EXPORT')
                self.assertEqual((target.mode, target.export, target.discharge, target.pcs),
                                 ('sell', export, discharge, pcs))
                c._apply(target, lambda: True)
                self.assertEqual(c.dev.values['export'], export)
                self.assertEqual(c.dev.values['discharge'], discharge)
                self.assertEqual(c.dev.values['pcs'], pcs)
                self.assertTrue(c._actual_matches_target(target))

    def test_manual_export_spike_ration_and_curtailment_keep_distinct_limits(self):
        slot = BASE//300*300
        for kwargs, expected_reason in ((dict(manual='export_pv', manual_until=slot+60),
                                         'manual export'),
                                        (dict(buy=1.5, fit=1.2), 'spike')):
            with self.subTest(expected_reason=expected_reason):
                c, p, _, slot = direct_controller(**kwargs)
                target, reason, _ = c.resolve(p, slot+15, slot)
                self.assertEqual((reason, target.mode, target.export, target.discharge),
                                 (expected_reason, 'sell', 10., 19.2))
        c, p, _, slot = direct_controller(fit=.005)
        plan = SimpleNamespace(q1_firm_need=SimpleNamespace(kwh=1),
            q2_saleable_kwh=0, q3_surplus_pv_kwh=0,
            q4_next_cycle_saleable_kwh=0, issues=())
        ration = Decision(Intent.RATION_ESS, -1, 0, 1, None,
                          'fixture', 'ration', 10, 0)
        with patch('executor.decide', return_value=(plan,ration)):
            target, reason, _ = c.resolve(p, slot+15, slot)
        self.assertEqual((reason, target.mode, target.export, target.discharge),
                         ('RATION_ESS', 'self', 0., 0.))

    def test_confirmed_price_exceptions_stale_and_contradictory_inputs(self):
        neg, p, _, slot = direct_controller(buy=-.10,fit=-.20)
        target, reason, _ = neg.resolve(p,slot+15,slot)
        self.assertEqual((reason,target.mode,target.export),('negative','grid',0.0))
        spike,p,_,slot=direct_controller(buy=1.5,fit=1.2)
        target,reason,_=spike.resolve(p,slot+15,slot)
        self.assertEqual((reason,target.mode,target.export),('spike','sell',10.0))
        bad,p,_,slot=direct_controller(buy=.10,fit=.20)
        target,reason,_=bad.resolve(p,slot+15,slot)
        self.assertEqual((reason,target.mode,target.export),('safe','self',0.0))
        stale,p,_,slot=direct_controller(issued_offset=-500)
        target,reason,_=stale.resolve(p,slot+15,slot)
        self.assertEqual((reason,target.mode,target.export),('safe','self',0.0))
        missing,p,_,slot=direct_controller(ready=False)
        target,reason,_=missing.resolve(p,slot+15,slot)
        self.assertEqual((reason,target.mode,target.export),('safe','self',0.0))

    def test_manual_expiry_restarts_automatic_selection(self):
        slot=BASE//300*300
        c,p,clock,_=direct_controller(manual='charge_pv',manual_until=slot+60)
        target,reason,_=c.resolve(p,slot+15,slot)
        self.assertEqual((reason,target.mode,target.export),('charge PV','buy',0.0))
        clock[0]=slot+60
        target,reason,_=c.resolve(p,clock[0],slot)
        self.assertEqual(reason,'VALUE_EXPORT')
        self.assertEqual(target.mode,'sell')

    def test_native_ha_gateway_exact_service_and_verified_readback(self):
        values=dict(mode='self',export=0.,pcs=12.,charge=16.8,discharge=19.2,backup=15.)
        bindings={k:('select.' if k=='mode' else 'number.')+'synthetic_'+k for k in values}
        calls=[]
        def request(method,path,data):
            calls.append((method,path,data))
            if method=='GET':
                k=next(k for k,e in bindings.items() if e==path.split('/')[-1])
                unit='%' if k=='backup' else 'kW'
                state=MODES[values[k]] if k=='mode' else str(values[k])
                return {'entity_id':bindings[k],'state':state,
                        'attributes':{'unit_of_measurement':unit}}
            k=next(k for k,e in bindings.items() if e==data['entity_id'])
            values[k]=({v:key for key,v in MODES.items()}[data['option']]
                       if k=='mode' else data['value'])
            return {}
        gateway=HA(request,bindings,MODES)
        c=Controller(gateway,Journal(':memory:'),lambda:BASE+15,
                     lambda:Plant(BASE+10,.7,.15,.2,Signal(BASE,.3,.08,issued=BASE+10)),
                     SimpleNamespace(snapshot=lambda s:None),synthetic_dispatch_settings())
        c._apply(Target('sell',10,12,16.8,8.5),lambda:True)
        self.assertEqual(values['mode'],'sell')
        self.assertEqual(values['export'],10)
        self.assertEqual(values['discharge'],8.5)
        writes=[(path,data) for method,path,data in calls if method=='POST']
        self.assertEqual(writes,[('/services/number/set_value',{'entity_id':bindings['discharge'],'value':8.5}),
                                 ('/services/select/select_option',{'entity_id':bindings['mode'],'option':MODES['sell']}),
                                 ('/services/number/set_value',{'entity_id':bindings['export'],'value':10})])
        self.assertEqual(c.readback_snapshot()['fields']['mode'],'sell')

    def test_dirty_restart_starts_disarmed_and_releases(self):
        with TemporaryDirectory() as td:
            path=str(Path(td)/'state.sqlite3')
            endpoint,app=fixture(BASE, path, synthetic_dispatch_settings(), synthetic_history=True)
            install_initial_states(endpoint,app)
            app.connect()
            app.j.mark(True,'simulated crash pending')
            # Simulate process loss: close durable state/lock without Controller.stop().
            app.j.db.close()
            app.lease.close()
            endpoint2, restarted=fixture(BASE+30,path,synthetic_dispatch_settings(),synthetic_history=True)
            install_initial_states(endpoint2,restarted)
            restarted.connect()
            try:
                self.assertFalse(restarted.ctrl.armed)
                self.assertFalse(restarted.j.dirty())
                self.assertEqual(restarted.ctrl.dev.values['mode'],'self')
                self.assertTrue(restarted.ctrl.dev.values['export'] <= 10.0)
                self.assertNotIn('manual_mode',restarted.d)
            finally:
                restarted.stop()

if __name__ == '__main__': main()
