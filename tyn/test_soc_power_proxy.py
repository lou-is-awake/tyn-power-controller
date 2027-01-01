"""Same-plant battery-power proxy tests through the native App composition."""
from unittest import TestCase
from native import fixture,synthetic_dispatch_settings
from runtime import eid,iso,row
from dashboard import NativeDashboardRuntime
from runtime_types import SOC_FRESHNESS_SECONDS
from test_native_qualification import BASE,install_initial_states
from test_independent_safety import active_runtime

class SocPowerProxy(TestCase):
    def cover_forward_sell_prices(self,app):
        """Give dispatch tests a synthetic, fully covered future FiT horizon."""
        for role,value in (('buy',.30),('fit',.20)):
            market=dict(app.source.cache[role])
            attrs=dict(market['attributes'])
            attrs['forecast']=[dict(time=iso(BASE+offset),value=value)
                               for offset in range(0,48*3600+1,300)]
            market['attributes']=attrs
            market['state']=str(value)
            app.source.cache[role]=market

    def setup_app(self,soc_age=0,power_age=None,power=-1250.,power_unit='W',soc='70'):
        endpoint,app=fixture(BASE,dispatch=synthetic_dispatch_settings(),synthetic_history=True)
        soc_key=app.peer.ids['soc']
        soc_row=dict(endpoint.states[soc_key],state=soc,
                     last_updated=iso(BASE-soc_age),last_reported=iso(BASE-soc_age))
        endpoint.states[soc_key]=soc_row
        if power_age is not None:
            power_key=app.peer.ids['battery_power']
            endpoint.states[power_key]=dict(row(BASE-power_age,power,power_unit),entity_id=power_key)
        install_initial_states(endpoint,app)
        self.addCleanup(lambda:None if app.closed else app.stop())
        app.connect(reconcile_safe=False)
        return endpoint,app,soc_row

    def test_native_gateway_proxy_keeps_idle_full_soc_qualified_and_expires(self):
        endpoint,app=fixture(BASE,dispatch=synthetic_dispatch_settings(),synthetic_history=True,soc_liveness=True)
        self.addCleanup(lambda:None if app.closed else app.stop())
        for role,age,state,unit in (('soc',1800,100,'%'),('battery_power',1800,0,'W'),
                                   ('soc_liveness',4,120,'ms')):
            key=app.peer.ids[role]
            endpoint.states[key]=dict(row(BASE-age,state,unit),entity_id=key)
        install_initial_states(endpoint,app)
        app.connect(reconcile_safe=False)
        plant=app.source.observe()
        self.assertTrue(plant.ready)
        self.assertEqual(plant.soc,1.0)
        self.assertEqual(plant.observed,BASE-1800)
        self.assertEqual(plant.soc_source,'plant_liveness_proxy')
        self.assertEqual(plant.soc_lease_until,BASE+116)
        wakes=[];checks=[]
        original_wake=app.wake
        app.wake=lambda manual:(wakes.append(manual),original_wake(manual))[1]
        app.safety_heartbeat.request_check=lambda:checks.append(True)
        app.step(BASE+5,[('soc_liveness',row(BASE+5,121,'ms'))])
        self.assertEqual(wakes,[])
        self.assertEqual(checks,[])
        self.assertTrue(app.source.observe().ready)
        app.step(BASE+6,[('soc_liveness',row(BASE+6,'unavailable','ms'))])
        self.assertFalse(app.source.observe().ready)
        self.assertEqual(len(checks),1)
        app.step(BASE+7,[('soc_liveness',row(BASE+7,120,'ms'))])
        self.assertTrue(app.source.observe().ready)
        app.step(BASE+8,[('soc',row(BASE+8,'unavailable','%'))])
        self.assertFalse(app.source.observe().ready)

    def test_direct_fresh_soc_needs_no_battery_power_proxy(self):
        _,app,soc_row=self.setup_app(soc_age=30,power_age=None)
        status=app.source.telemetry_status()['soc']
        self.assertTrue(status['dispatch_fresh'])
        self.assertEqual(status['freshness_source'],'ha_state')
        self.assertEqual(status['source_time'],soc_row['last_reported'])
        self.assertEqual(app.source.observe().soc_source,'ha_state')
        self.assertEqual(app.ctrl.dev.log,[])

    def test_unchanged_soc_is_qualified_by_fresh_signed_battery_power(self):
        _,app,soc_row=self.setup_app(soc_age=900,power_age=6,power=-2430.)
        status=app.source.telemetry_status()['soc']
        plant=app.source.observe()
        self.assertTrue(status['dispatch_fresh'])
        self.assertEqual(status['freshness_source'],'battery_power_proxy')
        self.assertEqual(status['source_time'],soc_row['last_reported'])
        self.assertGreater(status['age_seconds'],899)
        self.assertAlmostEqual(status['proxy_evidence_age_seconds'],6.)
        self.assertEqual(plant.soc_source,'battery_power_proxy')
        self.assertEqual(plant.observed,BASE-900)
        self.assertEqual(plant.soc_lease_until,BASE-6+120)
        self.assertTrue(plant.soc_fresh(BASE))
        self.assertEqual(NativeDashboardRuntime(app).state()['health']['freshness'],
                         'SOC qualified by battery-power proxy')
        self.assertEqual(app.ctrl.dev.log,[])

    def test_direct_soc_fallback_limit_remains_120_seconds(self):
        self.assertEqual(SOC_FRESHNESS_SECONDS,120.0)
        _,app,_=self.setup_app(soc_age=121,power_age=None)
        self.assertFalse(app.source.telemetry_status()['soc']['dispatch_fresh'])
        self.assertFalse(app.source.observe().ready)

    def test_stale_battery_power_cannot_qualify_old_soc(self):
        _,app,_=self.setup_app(soc_age=900,power_age=121)
        self.assertFalse(app.source.telemetry_status()['soc']['dispatch_fresh'])
        self.assertFalse(app.source.observe().ready)
        self.assertIsNone(app.source.snapshot(int(BASE//300)*300))

    def test_missing_or_invalid_power_cannot_qualify_old_soc(self):
        for power,unit in ((None,'W'),('unavailable','W'),(50001.,'W'),(-20.,'kW')):
            _,app,_=self.setup_app(soc_age=900,power_age=4,power=power,power_unit=unit)
            self.assertFalse(app.source.telemetry_status()['soc']['dispatch_fresh'],(power,unit))
            self.assertFalse(app.source.observe().ready,(power,unit))
            app.stop()

    def test_unavailable_or_invalid_soc_blocks_even_with_fresh_power(self):
        for soc in ('unavailable','unknown','101','NaN'):
            _,app,_=self.setup_app(soc_age=900,power_age=4,power=-1200.,soc=soc)
            self.assertFalse(app.source.telemetry_status()['soc']['dispatch_fresh'],soc)
            self.assertFalse(app.source.observe().ready,soc)
            app.stop()

    def test_other_fresh_inputs_do_not_stand_in_for_battery_power(self):
        endpoint,app,_=self.setup_app(soc_age=900,power_age=None)
        # The 27-role native contract includes Solcast power_now and fresh
        # household load; neither is battery power and neither renews SOC.
        self.assertEqual(app.source.cache['power_now']['attributes']['unit_of_measurement'],'W')
        self.assertTrue(app.source.telemetry_status()['load']['dispatch_fresh'])
        self.assertFalse(app.source.telemetry_status()['soc']['dispatch_fresh'])
        self.assertIsNone(app.source.cache['battery_power'].get('last_reported'))

    def test_routine_valid_proxy_refresh_does_not_wake_heartbeat_or_planner(self):
        _,app,_=self.setup_app(soc_age=900,power_age=4,power=-1350.)
        wakes=[];checks=[]
        original_wake=app.wake
        app.wake=lambda manual:(wakes.append(manual),original_wake(manual))[1]
        app.safety_heartbeat.request_check=lambda:checks.append('check')
        app.step(BASE+5,[('battery_power',row(BASE+5,-1320.,'W'))])
        self.assertEqual(wakes,[])
        self.assertEqual(checks,[])
        self.assertTrue(app.source.telemetry_status()['soc']['dispatch_fresh'])
        self.assertEqual(app.ctrl.dev.log,[])

    def test_proxy_loss_requests_immediate_safety_and_one_wake(self):
        _,app,_=self.setup_app(soc_age=900,power_age=4,power=-1350.)
        wakes=[];checks=[]
        original_wake=app.wake
        app.wake=lambda manual:(wakes.append(manual),original_wake(manual))[1]
        app.safety_heartbeat.request_check=lambda:checks.append('check')
        app.step(BASE+5,[('battery_power',row(BASE+5,'unavailable','W'))])
        self.assertEqual(len(checks),1)
        self.assertEqual(len(wakes),1)
        self.assertFalse(app.source.telemetry_status()['soc']['dispatch_fresh'])
        self.assertEqual(app.ctrl.dev.log,[])

    def test_native_binding_is_optional_and_example_uses_generic_alias(self):
        _,app=fixture(BASE)
        try:
            self.assertIn('battery_power',app.source.ids)
            self.assertEqual(app.source.ids['battery_power'],eid('battery_power'))
        finally:app.stop()
        with open('native_bindings.example.json') as f: text=f.read()
        self.assertIn('sensor.replace_with_battery_power',text)
        self.assertIn('"battery_power": "sensor.replace_with_battery_power"',text)

    def test_fresh_power_keeps_unchanged_soc_qualified_across_periods(self):
        _,app,soc_row=self.setup_app(soc_age=900,power_age=2,power=-1270.)
        actual_soc_time=soc_row['last_reported']
        for offset,watts in ((300,-2430.),(600,850.)):
            app.step(BASE+offset,[('battery_power',row(BASE+offset,watts,'W'))])
            status=app.source.telemetry_status()['soc']
            self.assertTrue(status['dispatch_fresh'])
            self.assertEqual(status['freshness_source'],'battery_power_proxy')
            self.assertEqual(status['source_time'],actual_soc_time)
            self.assertEqual(app.source.observe().observed,BASE-900)
        self.assertEqual(app.ctrl.dev.log,[])

    def test_armed_cycle_keeps_export_across_direct_to_proxy_and_back(self):
        endpoint,app,_=self.setup_app(soc_age=0,power_age=1,power=150.)
        self.cover_forward_sell_prices(app)
        app.ctrl.arm()
        app.step(BASE+15,())
        # This synthetic runtime uses the real Source -> HostForecast ->
        # ForecastProvider -> Vo/Va -> Fake gateway composition. Battery power
        # is delivered on its observed five-second cadence while SOC is unchanged.
        for offset in range(20,161,5):
            app.step(BASE+offset,[('battery_power',row(BASE+offset,150.,'W')),
                                  ('load',row(BASE+offset,1200.,'W'))])
        self.assertTrue(app.ctrl.armed)
        self.assertEqual(app.ctrl.reason,'VALUE_EXPORT')
        self.assertEqual(app.ctrl.last_intended_target.export,10.)
        status=app.source.telemetry_status()['soc']
        self.assertEqual(status['freshness_source'],'battery_power_proxy')
        self.assertEqual(status['source_time'],iso(BASE))
        snap=app.source.physical_snapshot(BASE//300*300)
        self.assertIsNotNone(snap)
        self.assertEqual(snap['measurements']['timestamp'],iso(BASE))
        self.assertEqual(snap['observed_at'],iso(BASE))
        first_sell=next(i for i,x in enumerate(app.ctrl.dev.log) if x==('export',10.))
        self.assertNotIn(('export',0.),app.ctrl.dev.log[first_sell+1:])

        # A genuine same-value SOC report restores direct qualification without
        # a forced release/rearm or changing the physical SOC timestamp before it.
        app.step(BASE+165,[('soc',row(BASE+165,70.,'%'))])
        self.assertTrue(app.ctrl.armed)
        self.assertEqual(app.ctrl.reason,'VALUE_EXPORT')
        self.assertEqual(app.ctrl.last_intended_target.export,10.)
        self.assertEqual(app.source.telemetry_status()['soc']['freshness_source'],'ha_state')
        self.assertNotIn(('export',0.),app.ctrl.dev.log[first_sell+1:])

    def test_real_proxy_expiry_fails_safe_and_fresh_proxy_recovery_rechecks(self):
        endpoint,app,_=self.setup_app(soc_age=0,power_age=0,power=150.)
        self.cover_forward_sell_prices(app)
        app.ctrl.arm();app.step(BASE+15,())
        # Keep the existing same-plant proxy alive through the direct-SOC
        # boundary, then stop only that source while routine load stays fresh.
        for offset in range(20,146,5):
            app.step(BASE+offset,[('battery_power',row(BASE+offset,150.,'W')),
                                  ('load',row(BASE+offset,1200.,'W'))])
        self.assertTrue(app.ctrl.armed)
        first_sell=next(i for i,x in enumerate(app.ctrl.dev.log) if x==('export',10.))
        for offset in range(150,276,5):
            app.step(BASE+offset,[('load',row(BASE+offset,1200.,'W'))])
        self.assertFalse(app.source.telemetry_status()['soc']['dispatch_fresh'])
        self.assertFalse(app.ctrl.armed)
        self.assertTrue(app.arm_requested)
        self.assertEqual(app.ctrl.last_intended_target.export,0.)
        self.assertIn(('export',0.),app.ctrl.dev.log[first_sell+1:])

        # A newly received same-plant power sample qualifies the still-valid
        # SOC value. Recovery runs through SAFE and fresh native preflight.
        app.step(BASE+280,[('battery_power',row(BASE+280,150.,'W')),
                           ('load',row(BASE+280,1200.,'W'))])
        self.assertTrue(app.source.telemetry_status()['soc']['dispatch_fresh'])
        self.assertTrue(app.ctrl.armed)
        self.assertEqual(app.ctrl.reason,'VALUE_EXPORT')
        self.assertEqual(app.ctrl.last_intended_target.export,10.)

    def _armed_sell(self):
        endpoint,app=active_runtime()
        app.safety_heartbeat.stop()
        self.addCleanup(lambda:None if app.closed else app.stop())
        self.assertEqual(app.ctrl.last_intended_target.mode,'sell')
        return endpoint,app

    def test_heartbeat_renews_only_soc_lease_across_120s_with_battery_proxy(self):
        _,app=self._armed_sell()
        c=app.ctrl
        auth=c.authorization
        start_t=app.peer.t
        start_mono=auth.created_monotonic
        hard_deadline=auth.expires_monotonic
        old_lease=c.intent_deadline_mono
        self.assertLess(old_lease,hard_deadline)
        writes=list(c.dev.log)
        generation=c.generation

        # SOC itself is unchanged and its direct 120s freshness has elapsed.
        # A fresh report from the same plant battery-power source supplies a
        # renewable qualification lease; heartbeat must preserve this exact
        # verified target without planning, writes, or a generation change.
        refresh_t=BASE+121
        app.peer.t=refresh_t
        app.source.cache['battery_power']=row(refresh_t,150.,'W')
        app.peer.states[app.peer.ids['battery_power']]=app.source.cache['battery_power']
        sim_mono=start_mono+(refresh_t-start_t)
        c.last_runtime_progress_mono=sim_mono
        self.assertTrue(c.heartbeat_check(sim_mono))
        self.assertTrue(c.armed)
        self.assertFalse(c.safety_pending)
        self.assertEqual(c.generation,generation)
        self.assertEqual(c.authorization.command_id,auth.command_id)
        self.assertEqual(c.last_intended_target,auth.target)
        self.assertEqual(c.dev.log,writes)
        self.assertEqual(c.intent_hard_deadline_mono,hard_deadline)
        self.assertGreater(c.intent_deadline_mono,old_lease)

        # A second valid same-plant report carries the unchanged SOC lease past
        # the old 120s expiry while the original market hard deadline remains.
        refresh_t=BASE+239
        app.peer.t=refresh_t
        app.source.cache['battery_power']=row(refresh_t,175.,'W')
        app.peer.states[app.peer.ids['battery_power']]=app.source.cache['battery_power']
        sim_mono=start_mono+(refresh_t-start_t)
        c.last_runtime_progress_mono=sim_mono
        self.assertTrue(c.heartbeat_check(sim_mono))
        self.assertTrue(c.armed)
        self.assertEqual(c.dev.log,writes)
        self.assertEqual(c.authorization.expires_monotonic,hard_deadline)
        self.assertGreater(c.intent_deadline_mono,sim_mono)

    def test_heartbeat_safes_when_renewed_battery_proxy_expires(self):
        _,app=self._armed_sell()
        c=app.ctrl;auth=c.authorization;start_t=app.peer.t;start_mono=auth.created_monotonic
        app.peer.t=BASE+121
        app.source.cache['battery_power']=row(BASE+121,150.,'W')
        sim_mono=start_mono+(BASE+121-start_t)
        c.last_runtime_progress_mono=sim_mono
        self.assertTrue(c.heartbeat_check(sim_mono))
        self.assertTrue(c.armed)
        # No later battery-power report: its source-owned lease reaches expiry.
        app.peer.t=BASE+242
        sim_mono=start_mono+(BASE+242-start_t)
        c.last_runtime_progress_mono=sim_mono
        self.assertTrue(c.heartbeat_check(sim_mono))
        self.assertFalse(c.armed)
        self.assertFalse(c.safety_pending)
        self.assertEqual(c.last_intended_target.export,0.)
        self.assertEqual(c.dev.read('mode'),'self')

    def test_confirmed_price_boundary_stays_safe_until_new_pair(self):
        _,app=self._armed_sell()
        c=app.ctrl;auth=c.authorization;start_t=app.peer.t
        slot=BASE//300*300+300
        app.peer.t=slot+1
        # Both current-period legs are polling estimates, not a confirmed pair.
        points=[dict(time=iso(slot),value=.30),dict(time=iso(slot+300),value=.04),
                dict(time=iso(slot+1800),value=.04)]
        for key,price in (('buy',.40),('fit',.04)):
            app.source.cache[key]=row(slot+1,price,'$/kWh',start_time=iso(slot),
                end_time=iso(slot+300),estimate=True,data_source='polling',forecast=points)
        # Keep the unchanged SOC legitimately qualified so this case isolates
        # the immutable Amber boundary rather than a simultaneous SOC timeout.
        app.source.cache['battery_power']=row(slot+1,150.,'W')
        sim_mono=auth.created_monotonic+(slot+1-start_t)
        c.last_runtime_progress_mono=sim_mono
        self.assertTrue(c.heartbeat_check(sim_mono))
        self.assertEqual(c.dev.read('mode'),'self')
        self.assertEqual(c.dev.read('export'),0.)
        # Rollover SAFE preserves only the pre-existing arm request. No old
        # target can run until the new confirmed pair reaches the executor.
        self.assertTrue(c.armed)
        self.assertEqual(c.last_intended_target.export,0.)
        self.assertEqual(c.reason,'SAFE_VERIFIED')

    def test_manual_expiry_is_an_immutable_authority_deadline(self):
        _,app=self._armed_sell()
        c=app.ctrl
        app.d['manual_mode']='export_pv'
        app.d['manual_until']=BASE+90
        app.peer.t=BASE+20
        app.source.cache['load']=row(BASE+20,420.,'W')
        c.tick()
        self.assertEqual(c.reason,'manual export')
        auth=c.authorization
        self.assertAlmostEqual(auth.manual_expiry,BASE+90)
        hard=auth.expires_monotonic
        start_t=app.peer.t
        sim_mono=auth.created_monotonic+(BASE+90-start_t)
        self.assertAlmostEqual(c.intent_hard_deadline_mono,hard)
        c.last_runtime_progress_mono=sim_mono
        app.peer.t=BASE+90
        self.assertTrue(c.heartbeat_check(sim_mono))
        self.assertFalse(c.armed)
        self.assertEqual(c.dev.read('mode'),'self')
        self.assertEqual(c.dev.read('export'),0.)

    def test_fresh_soc_below_protective_floor_forces_safe_despite_live_proxy(self):
        _,app=self._armed_sell()
        c=app.ctrl;auth=c.authorization;start_t=app.peer.t
        app.peer.t=BASE+30
        app.source.cache['soc']=row(BASE+30,5.,'%')
        sim_mono=auth.created_monotonic+(BASE+30-start_t)
        c.last_runtime_progress_mono=sim_mono
        self.assertTrue(c.heartbeat_check(sim_mono))
        self.assertFalse(c.armed)
        self.assertEqual(c.last_safety_cause,'protective SOC boundary reached')
        self.assertEqual(c.dev.read('mode'),'self')
        self.assertEqual(c.dev.read('export'),0.)
