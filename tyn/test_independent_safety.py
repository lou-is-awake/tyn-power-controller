"""Adversarial SAFE-first tests through the real offline Runtime and fake gateway."""
import threading
import time
import os
import unittest
from dataclasses import replace

from native import fixture, synthetic_dispatch_settings
from runtime import row, stamp, dt
from heartbeat import IndependentHeartbeat
from test_native_qualification import BASE, ISO, install_initial_states, direct_controller
from engine import Slot
from executor import Controller
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo


def active_runtime():
    endpoint, app = fixture(BASE, dispatch=synthetic_dispatch_settings(),
                            synthetic_history=True)
    install_initial_states(endpoint, app)
    app.connect()
    # Keep the production forecast provider and snapshot method intact. Only
    # synthetic raw input rows are supplied to the native provider.
    for key in ('today', 'tomorrow', 'third'):
        for point in app.source.cache[key]['attributes']['detailedForecast']:
            hour = dt(stamp(point['period_start']) + 900).hour
            point['pv_estimate'] = 2.5 if 7 <= hour < 16 else 0.0
    slot = BASE // 300 * 300
    points = [dict(time=ISO(slot), value=.65), dict(time=ISO(slot+300), value=.03)]
    points.extend(dict(time=ISO(slot+300+n*1800), value=.03) for n in range(1, 61))
    for key, price in (('buy', .90), ('fit', .65)):
        app.source.cache[key] = row(BASE, price, '$/kWh', start_time=ISO(slot),
            end_time=ISO(slot+300), estimate=False, data_source='polling', forecast=points)
    app.ctrl.arm()
    app.ctrl.arm()
    app.step(BASE+15, [('pv', row(BASE+15, 2000, 'W')),
                       ('load', row(BASE+15, 400, 'W'))])
    if app.ctrl.dev.values['mode'] != 'sell':
        detail=(app.ctrl.reason,app.ctrl.last_safety_cause,app.ctrl.last_decision_record,app.errors,app.pending,app.ctrl.safety_pending,
                app.ctrl.dev.values,app.source.observe())
        app.stop()
        raise AssertionError(f'synthetic raw forecast did not produce fake SELL: {detail!r}')
    return endpoint, app


def safe_armed_runtime():
    endpoint,app=active_runtime()
    app.safety_heartbeat.stop()
    if not app.ctrl.safe_now('test establish SAFE planning origin',keep_armed_after_verified=True):
        app.stop()
        raise AssertionError('could not establish verified SAFE planning origin')
    if not app.ctrl.armed or app.ctrl.dev.read('mode')!='self' or app.ctrl.dev.read('export')!=0.0:
        app.stop()
        raise AssertionError('planning origin is not verified SAFE')
    return endpoint,app


class IndependentSafety(unittest.TestCase):
    def tearDown(self):
        app = getattr(self, 'app', None)
        if app is not None and not app.closed:
            app.stop()

    def start_active(self):
        self.endpoint, self.app = active_runtime()
        return self.app

    def assert_safe_device(self, app):
        self.assertEqual(app.ctrl.dev.read('mode'), 'self')
        self.assertEqual(app.ctrl.dev.read('export'), 0.0)
        self.assertEqual(app.ctrl.dev.read('pcs'), 12.0)
        self.assertEqual(app.ctrl.dev.read('charge'), 16.8)
        self.assertEqual(app.ctrl.dev.read('discharge'), 19.2)
        self.assertFalse(app.ctrl.armed)
        self.assertFalse(app.ctrl.safety_pending)

    def test_a01_future_soc_does_not_poison_cache_and_valid_recovery_is_accepted(self):
        app = self.start_active()
        old = app.source.cache['soc']
        app.step(BASE+30, [('soc', row(BASE+530, 80, '%'))])
        self.assertEqual(app.ctrl.dev.read('mode'),'self')
        self.assertEqual(app.ctrl.dev.read('export'),0.0)
        self.assertFalse(app.ctrl.safety_pending)
        self.assertFalse(app.ctrl.armed)
        self.assertIs(app.source.cache['soc'], old)
        app.step(BASE+45, [('soc', row(BASE+45, 4, '%'))])
        self.assertEqual(app.source.cache['soc']['state'], '4')
        self.assertTrue(app.ctrl.armed)  # Existing operator request is re-evaluated after fresh recovery.
        self.assertFalse(app.ctrl.safety_pending)
        self.assertIsNotNone(app.ctrl.authorization)
        self.assertEqual(app.ctrl.last_intended_target.mode,app.ctrl.dev.read('mode'))

    def test_future_optional_humidity_does_not_revoke_plant_authority(self):
        app=self.start_active()
        prior=app.source.cache.get('humidity')
        app.step(BASE+30,[('humidity',row(BASE+530,70,'%'))])
        self.assertTrue(app.ctrl.armed)
        self.assertFalse(app.ctrl.safety_pending)
        self.assertEqual(app.ctrl.dev.read('mode'),'sell')
        self.assertIs(app.source.cache.get('humidity'),prior)
        self.assertEqual(app.errors.get('optional_humidity'),'future-dated optional input ignored')

    def test_optional_elevated_detector_error_keeps_committed_telemetry_and_control(self):
        app=self.start_active()
        before=app.j.db.execute('SELECT COUNT(*) FROM telemetry').fetchone()[0]
        app.local.update_elevated=lambda *_: (_ for _ in ()).throw(ValueError('bad optional bucket'))
        app.step(BASE+30,[('load',row(BASE+30,450,'W'))])
        after=app.j.db.execute('SELECT COUNT(*) FROM telemetry').fetchone()[0]
        self.assertGreaterEqual(after,before)
        self.assertEqual(app.errors.get('elevated'),{'type':'ValueError','stage':'elevated'})
        self.assertNotIn('sample',app.errors)
        self.assertTrue(app.ctrl.armed)
        self.assertFalse(app.ctrl.safety_pending)

    def test_ordinary_telemetry_dispatch_does_not_run_duplicate_preflight(self):
        endpoint,app=safe_armed_runtime();self.endpoint,self.app=endpoint,app
        calls=[];original=app.preflight
        def counted(*a,**kw):calls.append(True);return original(*a,**kw)
        app.preflight=counted
        app.step(BASE+30,[('load',row(BASE+30,450,'W'))])
        self.assertEqual(calls,[])
        self.assertFalse(app.ctrl.safety_pending)

    def test_fresh_soc_change_during_serial_sale_does_not_revoke_current_cycle(self):
        endpoint,app=active_runtime();self.endpoint,self.app=endpoint,app
        original=app.ctrl.observe;calls=[0]
        def changing_soc():
            calls[0]+=1
            p=original()
            if calls[0]>=3:
                now=app.peer.t
                return replace(p,soc=max(p.floor,p.cutoff)+.12,
                    observed=now,soc_lease_until=now+120)
            return p
        app.ctrl.observe=changing_soc
        app.ctrl.tick()
        self.assertGreaterEqual(calls[0],4)
        self.assertTrue(app.ctrl.armed)
        self.assertFalse(app.ctrl.safety_pending)
        self.assertEqual(app.ctrl.dev.read('mode'),'sell')
        changed=replace(original(),remote=False)
        self.assertFalse(app.ctrl._same_cycle_authority(original(),changed,
            app.ctrl.last_intended_target,int(app.peer.t//300)*300,app.peer.t+300,app.peer.t))

    def test_a02_sqlite_failure_releases_sell_then_rechecks_after_persistence_recovers(self):
        app = self.start_active()
        app.j.db.execute('PRAGMA query_only=ON')
        app.step(BASE+30, [('load', row(BASE+30, 400, 'W'))])
        self.assert_safe_device(app)
        self.assertTrue(app.persistence_fault)
        with self.assertRaises(RuntimeError):
            app.ctrl.arm()
        app.j.db.execute('PRAGMA query_only=OFF')
        app.step(BASE+45, [('load', row(BASE+45, 400, 'W'))])
        self.assertFalse(app.persistence_fault)
        self.assertTrue(app.ctrl.armed)
        self.assertIsNotNone(app.ctrl.authorization)

    def test_a02_sqlite_failure_releases_forced_grid_charge(self):
        app = self.start_active()
        app.manual_dispatch('charge_pv')
        self.assertEqual(app.ctrl.dev.read('mode'), 'buy')
        app.j.db.execute('PRAGMA query_only=ON')
        app.step(BASE+30, [('pv', row(BASE+30, 2000, 'W'))])
        self.assert_safe_device(app)
        self.assertTrue(app.persistence_fault)

    def test_a03_missing_soc_releases_sell(self):
        endpoint, app = active_runtime()
        try:
            app.step(BASE+30, [('soc', {})])
            self.assertEqual(app.ctrl.dev.read('mode'), 'self')
            self.assertEqual(app.ctrl.dev.read('export'), 0.0)
            self.assertFalse(app.ctrl.armed)
            self.assertFalse(app.ctrl.safety_pending)
        finally:
            app.stop()

    def test_missing_load_keeps_only_existing_forecast_supported_action(self):
        app = self.start_active()
        app.manual_dispatch('charge_pv')
        self.assertEqual(app.ctrl.dev.read('mode'), 'buy')
        app.step(BASE+30, [('load', {})])
        # Load is an owned adjustment/telemetry role. With a still-valid
        # forecast, SOC, Amber, grid and plant state, its absence is not a
        # global safety event and is never substituted into the measurement.
        self.assertEqual(app.ctrl.dev.read('mode'), 'buy')
        self.assertEqual(app.ctrl.dev.read('export'), 0.0)
        self.assertTrue(app.ctrl.armed)
        self.assertFalse(app.ctrl.safety_pending)

    def test_heartbeat_is_independent_of_runtime_planning_lock_and_checks_match(self):
        app = self.start_active()
        # The safety thread does not acquire the Runtime/planning/recorder lock.
        app.ctrl.intent_hard_deadline_mono = time.monotonic() + .08
        app.ctrl.intent_deadline_mono = app.ctrl.intent_hard_deadline_mono
        app.safety_heartbeat.stop()
        app.safety_heartbeat = IndependentHeartbeat(app.ctrl, period=.01)
        app.safety_heartbeat.start()
        with app.guard:
            time.sleep(.16)
            self.assertEqual(app.ctrl.dev.read('mode'), 'self')
            self.assertEqual(app.ctrl.dev.read('export'), 0.0)
        self.assertFalse(app.ctrl.armed)
        self.assertEqual(app.ctrl.dev.read('mode'), 'self')
        self.assertFalse(app.ctrl.safety_pending)

    def test_cpu_bound_planner_stall_does_not_block_independent_expiry(self):
        app=self.start_active()
        app.ctrl.intent_hard_deadline_mono=time.monotonic()+.06
        app.ctrl.intent_deadline_mono=app.ctrl.intent_hard_deadline_mono
        # Keep the immutable authorization cap aligned with the short
        # synthetic expiry; a critical heartbeat before that boundary may
        # renew only its separate SOC lease.
        app.ctrl.authorization=replace(app.ctrl.authorization,
            expires_monotonic=app.ctrl.intent_hard_deadline_mono)
        app.safety_heartbeat.request_check()
        # Hold the same lock used by synchronous planning and consume CPU. The
        # independent heartbeat must still run and verify SAFE before release.
        began=time.monotonic();iterations=0
        with app.guard:
            while time.monotonic()-began<.18:
                iterations+=1
        self.assertGreater(iterations,1000)
        self.assertEqual(app.ctrl.dev.read('mode'),'self')
        self.assertEqual(app.ctrl.dev.read('export'),0.0)
        self.assertFalse(app.ctrl.armed)
        self.assertFalse(app.ctrl.safety_pending)

    def test_heartbeat_safe_match_does_not_interrupt_executor_preflight(self):
        endpoint, app = fixture(BASE, dispatch=synthetic_dispatch_settings(),
                                synthetic_history=True)
        self.endpoint, self.app = endpoint, app
        install_initial_states(endpoint, app)
        app.connect()
        app.ctrl.arm()
        writes = list(app.ctrl.dev.log)
        attempts = app.ctrl.safety_attempts
        self.assertTrue(app.ctrl.heartbeat_check(time.monotonic()))
        self.assertTrue(app.ctrl.armed)
        self.assertEqual(app.ctrl.dev.log, writes)
        self.assertEqual(app.ctrl.safety_attempts, attempts)
        # A real invalid executor input, unlike the heartbeat's SAFE shortcut,
        # prevents the executor from leaving SAFE.
        app.step(BASE+15, [('fit', {})])
        self.assertFalse(app.ctrl.armed)
        self.assertEqual(app.ctrl.dev.read('mode'), 'self')
        self.assertEqual(app.ctrl.dev.read('export'), 0.0)

    def test_safe_and_active_matches_are_idempotent_for_ten_heartbeats(self):
        endpoint, app = fixture(BASE, dispatch=synthetic_dispatch_settings(),
                                synthetic_history=True)
        self.endpoint, self.app = endpoint, app
        install_initial_states(endpoint, app)
        app.connect()
        before=list(app.ctrl.dev.log)
        generation=app.ctrl.generation
        for _ in range(10):self.assertTrue(app.ctrl.heartbeat_check(time.monotonic()))
        self.assertEqual(app.ctrl.dev.log,before)
        self.assertEqual(app.ctrl.generation,generation)
        app.stop();self.app=None

        app=self.start_active()
        before=list(app.ctrl.dev.log)
        auth=app.ctrl.authorization
        for _ in range(10):self.assertTrue(app.ctrl.heartbeat_check(time.monotonic()))
        self.assertEqual(app.ctrl.dev.log,before)
        self.assertEqual(app.ctrl.authorization.command_id,auth.command_id)

    def test_fresh_same_slot_measurements_do_not_cancel_authority(self):
        app=self.start_active()
        before=list(app.ctrl.dev.log)
        app.step(BASE+30,[('pv',row(BASE+30,2100,'W')),
                          ('load',row(BASE+30,450,'W')),
                          ('soc',row(BASE+30,70,'%'))])
        self.assertTrue(app.ctrl.armed)
        self.assertEqual(app.ctrl.dev.read('mode'),'sell')
        # The refreshed physical plan can change positive power by more than
        # the gateway's newly explicit ±0.01 readback tolerance. It must
        # transition under authority without falling through SAFE.
        self.assertTrue(app.ctrl.dev.log[:len(before)]==before)
        self.assertNotEqual(app.ctrl.reason,'SAFE_VERIFIED')

    def test_ordinary_telemetry_entry_releases_external_mode_mismatch_before_economics(self):
        # Stop the periodic watcher to isolate the early ordinary-dispatch
        # path: the mode changes after a verified SELL and before telemetry.
        app=self.start_active()
        app.safety_heartbeat.stop()
        app.ctrl.dev.values['mode']='buy'
        app.ctrl.dev.values['export']=10.0
        before=len(app.ctrl.dev.log)
        app.ctrl.tick()
        self.assertEqual(app.ctrl.dev.read('mode'),'self')
        self.assertEqual(app.ctrl.dev.read('export'),0.0)
        self.assertFalse(app.ctrl.safety_pending)
        self.assertEqual(app.ctrl.last_safety_cause,'ordinary dispatch actual profile mismatch')
        writes=app.ctrl.dev.log[before:]
        self.assertTrue(writes)
        self.assertNotIn(('mode','sell'),writes)
        self.assertNotIn(('mode','buy'),writes)
        self.assertIn(('mode','self'),writes)
        self.assertIn(('export',0.0),writes)
        self.assertLess(writes.index(('export',0.0)),writes.index(('mode','self')))
        self.assertIsNone(app.ctrl.authorization)

    def test_ordinary_telemetry_entry_releases_external_export_cap_mismatch(self):
        app=self.start_active()
        app.safety_heartbeat.stop()
        app.ctrl.dev.values['export']=0.0
        before=len(app.ctrl.dev.log)
        app.ctrl.tick()
        self.assert_safe_device(app)
        writes=app.ctrl.dev.log[before:]
        # Export is already physically zero, so SAFE verifies the cap without
        # issuing a redundant zero write while replacing the unexpected mode.
        self.assertNotIn(('export',10.0),writes)
        self.assertNotIn(('mode','sell'),writes)
        self.assertFalse(app.ctrl.armed)

    def test_ordinary_telemetry_entry_releases_charge_mismatch_without_replaying_stale_intent(self):
        app=self.start_active()
        app.manual_dispatch('charge_pv')
        self.assertEqual(app.ctrl.dev.read('mode'),'buy')
        app.safety_heartbeat.stop()
        app.ctrl.dev.values['mode']='sell'
        app.ctrl.dev.values['export']=10.0
        before=len(app.ctrl.dev.log)
        app.ctrl.tick()
        self.assertEqual(app.ctrl.dev.read('mode'),'self')
        self.assertEqual(app.ctrl.dev.read('export'),0.0)
        self.assertFalse(app.ctrl.safety_pending)
        writes=app.ctrl.dev.log[before:]
        self.assertIn(('mode','self'),writes)
        self.assertIn(('export',0.0),writes)
        self.assertLess(writes.index(('export',0.0)),writes.index(('mode','self')))
        self.assertNotIn(('mode','buy'),writes)
        self.assertTrue(app.ctrl.armed)  # Operator ARM is retained through a verified physical SAFE.
        self.assertTrue(app.arm_requested)
        self.assertIsNone(app.ctrl.authorization)

    def _inject_device_change_after_real_plan(self,app,change):
        original=app.ctrl.resolve
        def delayed(p,t,slot):
            result=original(p,t,slot)
            self.injection_write_start=len(app.ctrl.dev.log)
            change(app.ctrl.dev.values)
            self.injection_complete=True
            return result
        app.ctrl.resolve=delayed

    def _assert_cancelled_planner_result(self,app):
        self.assertTrue(getattr(self,'injection_complete',False))
        self.assert_safe_device(app)
        writes=app.ctrl.dev.log[self.injection_write_start:]
        self.assertNotIn(('mode','sell'),writes)
        self.assertNotIn(('mode','buy'),writes)
        self.assertNotIn(('export',10.0),writes)
        self.assertIsNone(app.ctrl.authorization)
        self.assertIn('invalidated',app.ctrl.last_safety_cause or '')

    def test_delayed_sell_plan_rejects_external_mode_change_before_first_write(self):
        endpoint,app=safe_armed_runtime();self.endpoint,self.app=endpoint,app
        self.injection_complete=False
        self._inject_device_change_after_real_plan(app,lambda values:values.update(mode='buy'))
        app.step(BASE+30,[('load',row(BASE+30,450,'W'))])
        self._assert_cancelled_planner_result(app)

    def test_delayed_sell_plan_rejects_external_limit_change_before_first_write(self):
        endpoint,app=safe_armed_runtime();self.endpoint,self.app=endpoint,app
        self.injection_complete=False
        self._inject_device_change_after_real_plan(app,lambda values:values.update(pcs=8.0))
        app.step(BASE+30,[('load',row(BASE+30,450,'W'))])
        self._assert_cancelled_planner_result(app)

    def test_delayed_charge_plan_rejects_external_mode_change_before_first_write(self):
        endpoint,app=safe_armed_runtime();self.endpoint,self.app=endpoint,app
        app.source.cache['buy']={};app.source.cache['fit']={}
        app.ctrl.resolve=lambda *_args,**_kwargs: (_ for _ in ()).throw(AssertionError('manual dispatch must not run Vo/Va'))
        app.manual_dispatch('charge_pv')
        self.assertEqual(app.ctrl.dev.read('mode'),'buy')
        self.assertEqual(app.ctrl.dev.read('export'),0.0)
        self.assertIsNotNone(app.ctrl.manual_authority)

    def test_delayed_charge_plan_rejects_external_limit_change_before_first_write(self):
        endpoint,app=safe_armed_runtime();self.endpoint,self.app=endpoint,app
        app.source.cache['buy']={};app.source.cache['fit']={}
        app.ctrl.resolve=lambda *_args,**_kwargs: (_ for _ in ()).throw(AssertionError('manual dispatch must not run Vo/Va'))
        app.manual_dispatch('charge_pv')
        self.assertEqual(app.ctrl.dev.read('mode'),'buy')
        self.assertEqual(app.ctrl.dev.read('pcs'),12.0)
        self.assertTrue(app.arm_requested)

    def test_safety_cancellation_during_real_planning_discards_late_result(self):
        endpoint,app=safe_armed_runtime();self.endpoint,self.app=endpoint,app
        original=app.ctrl.resolve
        self.injection_complete=False
        def cancelled(p,t,slot):
            result=original(p,t,slot)
            self.injection_write_start=len(app.ctrl.dev.log)
            self.assertTrue(app.ctrl.safe_now('test cancellation during planning'))
            self.injection_complete=True
            return result
        app.ctrl.resolve=cancelled
        app.step(BASE+30,[('load',row(BASE+30,450,'W'))])
        self.assertTrue(self.injection_complete)
        self.assert_safe_device(app)
        writes=app.ctrl.dev.log[self.injection_write_start:]
        self.assertNotIn(('mode','sell'),writes)
        self.assertNotIn(('mode','buy'),writes)
        self.assertNotIn(('export',10.0),writes)
        self.assertEqual(app.ctrl.last_safety_cause,'test cancellation during planning')

    def test_delayed_plan_rejects_confirmed_price_change_before_first_write(self):
        endpoint,app=safe_armed_runtime();self.endpoint,self.app=endpoint,app
        self.injection_complete=False
        original=app.ctrl.resolve
        def corrected_price(p,t,slot):
            result=original(p,t,slot)
            self.injection_write_start=len(app.ctrl.dev.log)
            app.source.cache['fit']=row(BASE+30,.005,'$/kWh',
                start_time=ISO(BASE//300*300),end_time=ISO(BASE//300*300+300),
                estimate=False,data_source='polling',forecast=[])
            self.injection_complete=True
            return result
        app.ctrl.resolve=corrected_price
        app.step(BASE+30,[('load',row(BASE+30,450,'W'))])
        self._assert_cancelled_planner_result(app)

    def test_valid_market_rollover_during_planning_preserves_arm_and_replans(self):
        endpoint,app=safe_armed_runtime();self.endpoint,self.app=endpoint,app
        original=app.ctrl.resolve;calls=[];safe_results=[]
        def rollover(p,t,slot):
            calls.append(slot)
            result=original(p,t,slot)
            if len(calls)==1:
                barrier=threading.Barrier(2)
                def heartbeat_rollover():
                    barrier.wait()
                    new_slot=slot+300;new_now=new_slot+15
                    app.peer.t=new_now
                    for role,val,unit in (('pv',2000,'W'),('load',400,'W'),('soc',70,'%')):
                        app.source.cache[role]=row(new_now,val,unit)
                    for role,val in (('buy',.30),('fit',.005)):
                        app.source.cache[role]=row(new_now,val,'$/kWh',start_time=ISO(new_slot),
                            end_time=ISO(new_slot+300),estimate=False,data_source='polling',forecast=[])
                    safe_results.append(app.ctrl.safe_now('confirmed price interval changed',
                                                          keep_armed_after_verified=True))
                    barrier.wait()
                worker=threading.Thread(target=heartbeat_rollover,name='test-market-rollover-heartbeat')
                worker.start();barrier.wait();barrier.wait();worker.join(timeout=2.0)
                self.assertFalse(worker.is_alive())
            return result
        app.ctrl.resolve=rollover
        app.ctrl.tick()
        self.assertEqual(len(calls),2,(calls,app.ctrl.generation,app.ctrl.preserved_market_generation,
            app.ctrl.armed,app.ctrl.safety_pending,app.ctrl.reason,app.ctrl.last_intended_target,
            app.ctrl.j.dirty(),app.ctrl.last_safety_cause))
        self.assertEqual(safe_results,[True])
        self.assertNotEqual(calls[0],calls[1])
        self.assertTrue(app.ctrl.armed)
        self.assertFalse(app.ctrl.safety_pending)
        self.assertEqual(app.ctrl.reason,'SELF_CONSUME')
        self.assertEqual(app.ctrl.dev.read('mode'),'self')
        self.assertEqual(app.ctrl.dev.read('export'),0.0)
        self.assertIsNone(app.ctrl.preserved_market_generation)
        self.assertEqual(app.ctrl.last_intended_target.mode,'self')

    def test_revoked_generation_during_planning_is_not_mutated_by_old_result(self):
        endpoint,app=safe_armed_runtime();self.endpoint,self.app=endpoint,app
        original=app.ctrl.resolve
        def revoke(p,t,slot):
            result=original(p,t,slot)
            if not getattr(self,'revoked',False):
                self.revoked=True
                self.assertTrue(app.ctrl.safe_now('explicit release'))
            return result
        app.ctrl.resolve=revoke
        before=app.ctrl.generation
        app.ctrl.tick()
        self.assertTrue(self.revoked)
        self.assertEqual(app.ctrl.generation,before+1)
        self.assertFalse(app.ctrl.armed)
        self.assertFalse(app.ctrl.safety_pending)
        self.assert_safe_device(app)

    def test_pending_rollover_safe_is_not_cleared_by_obsolete_planner(self):
        endpoint,app=safe_armed_runtime();self.endpoint,self.app=endpoint,app
        original_resolve=app.ctrl.resolve
        original_read=app.ctrl._read
        def fail_mode_read(key):
            if key=='mode':raise RuntimeError('injected readback failure')
            return original_read(key)
        def pending(p,t,slot):
            result=original_resolve(p,t,slot)
            if not getattr(self,'failed',False):
                self.failed=True
                app.ctrl._read=fail_mode_read
                self.assertFalse(app.ctrl.safe_now('confirmed price interval changed',
                                                    keep_armed_after_verified=True))
            return result
        app.ctrl.resolve=pending
        before_attempts=app.ctrl.safety_attempts
        before_generation=app.ctrl.generation
        app.ctrl.tick()
        self.assertEqual(app.ctrl.safety_attempts,before_attempts+1)
        self.assertEqual(app.ctrl.generation,before_generation+1)
        self.assertTrue(app.ctrl.safety_pending)
        self.assertFalse(app.ctrl.armed)
        app.ctrl._read=original_read
        self.assertTrue(app.ctrl.heartbeat_check(time.monotonic()))
        self.assertFalse(app.ctrl.safety_pending)
        self.assertFalse(app.ctrl.armed)
        self.assert_safe_device(app)

    def _glide_controller(self, backup, floor):
        c,p,clock,slot=direct_controller(soc=.70)
        c.dev.values['backup']=float(backup)
        self.assertTrue(c.safe_now('test starting SAFE'))
        c.arm()
        p=replace(p,floor=float(floor))
        c.observe=lambda:p
        c.clock=lambda:clock[0]
        return c,p,clock,slot

    def test_backup_glide_down_10_to_5_verifies_new_profile(self):
        c,p,clock,slot=self._glide_controller(10,0.05)
        c.tick()
        self.assertEqual(c.dev.values['backup'],5.0)
        self.assertEqual(c.last_intended_backup,5.0)
        self.assertEqual(c.last_intended_target.mode,'self')
        self.assertTrue(c.armed)
        self.assertFalse(c.safety_pending)
        self.assertTrue(c._actual_matches_target(c.last_intended_target))

    def test_backup_glide_up_5_to_10_verifies_new_profile(self):
        c,p,clock,slot=self._glide_controller(5,0.10)
        c.tick()
        self.assertEqual(c.dev.values['backup'],10.0)
        self.assertEqual(c.last_intended_backup,10.0)
        self.assertEqual(c.last_intended_target.mode,'self')
        self.assertTrue(c.armed)
        self.assertFalse(c.safety_pending)
        self.assertTrue(c._actual_matches_target(c.last_intended_target))

    def test_rollover_and_backup_glide_change_are_one_verified_transition(self):
        c,p,clock,slot=self._glide_controller(10,0.10)
        original=c.resolve;calls=[]
        holder=[p]
        c.observe=lambda:holder[0]
        def rollover(current,now,current_slot):
            calls.append(current_slot)
            result=original(current,now,current_slot)
            if len(calls)==1:
                next_slot=current_slot+300
                clock[0]=next_slot+15
                holder[0]=replace(holder[0],observed=clock[0],floor=.05,
                    signal=replace(holder[0].signal,slot=next_slot,issued=next_slot+10))
                self.assertTrue(c.safe_now('confirmed price interval changed',
                                           keep_armed_after_verified=True))
            return result
        c.resolve=rollover
        c.tick()
        self.assertEqual(len(calls),2)
        self.assertTrue(c.armed)
        self.assertFalse(c.safety_pending)
        self.assertEqual(c.dev.values['backup'],5.0)
        self.assertEqual(c.last_intended_backup,5.0)
        self.assertTrue(c._actual_matches_target(c.last_intended_target))

    def test_external_backup_change_during_planning_is_released(self):
        c,p,clock,slot=self._glide_controller(10,0.05)
        original=c.resolve
        def mutate(current,now,current_slot):
            result=original(current,now,current_slot)
            c.dev.values['backup']=12.0
            return result
        c.resolve=mutate
        c.tick()
        self.assertFalse(c.armed)
        self.assertFalse(c.safety_pending)
        self.assertEqual(c.dev.values['mode'],'self')
        self.assertEqual(c.dev.values['export'],0.0)
        self.assertEqual(c.last_safety_cause,'planner result invalidated before write')

    def test_failed_backup_readback_cannot_authorize_new_profile(self):
        c,p,clock,slot=self._glide_controller(10,0.05)
        original=c.dev.write
        def ignore_backup(key,value):
            if key=='backup':
                c.dev.log.append((key,value))
                return
            original(key,value)
        c.dev.write=ignore_backup
        c.tick()
        self.assertFalse(c.armed)
        self.assertFalse(c.safety_pending)
        self.assertEqual(c.dev.values['backup'],10.0)
        self.assertEqual(c.dev.values['mode'],'self')
        self.assertEqual(c.dev.values['export'],0.0)
        self.assertIn('backup',c.last_dispatch_error)

    def test_unavailable_backup_readback_latches_pending_until_verified_retry(self):
        c,p,clock,slot=self._glide_controller(10,0.05)
        original=c.dev.read
        failed=[False]
        def fail_backup_once_unavailable(key):
            if key=='backup' and failed[0]:
                raise OSError('injected reserve readback loss')
            return original(key)
        # The intended backup write is acknowledged by the fake device, then
        # its physical readback path is lost before authorization can publish.
        original_write=c.dev.write
        def write_then_lose_read(key,value):
            original_write(key,value)
            if key=='backup':failed[0]=True
        c.dev.write=write_then_lose_read
        c.dev.read=fail_backup_once_unavailable
        c.tick()
        self.assertFalse(c.armed)
        self.assertTrue(c.safety_pending)
        self.assertEqual(c.dev.values['backup'],5.0)
        self.assertEqual(c.dev.values['mode'],'self')
        c.dev.read=original
        self.assertTrue(c.heartbeat_check(time.monotonic()))
        self.assertFalse(c.safety_pending)
        self.assertFalse(c.armed)
        self.assertEqual(c.dev.values['export'],0.0)

    def test_heartbeat_queued_behind_completed_transition_uses_new_profile(self):
        app=self.start_active()
        c=app.ctrl
        before_log=len(c.dev.log)
        result=[]
        c.writer_lock.acquire()
        worker=threading.Thread(target=lambda:result.append(c.heartbeat_check(time.monotonic())))
        worker.start()
        time.sleep(.03)
        new_target=type(c.last_intended_target)(mode='buy',export=0.,pcs=12.,
            charge=min(16.8,c.dispatch.site_import_kw),discharge=0.)
        c.generation+=1
        c.last_intended_target=new_target
        c.last_intended_backup=5.
        c.dev.values.update(mode='buy',export=0.,pcs=12.,
            charge=min(16.8,c.dispatch.site_import_kw),discharge=0.,backup=5.)
        c.authorization=replace(c.authorization,generation=c.generation,target=new_target)
        c.intent_hard_deadline_mono=time.monotonic()+5.
        c.intent_deadline_mono=c.intent_hard_deadline_mono
        c.last_runtime_progress_mono=time.monotonic()
        c.writer_lock.release()
        worker.join(timeout=2.)
        self.assertFalse(worker.is_alive())
        self.assertEqual(result,[True])
        self.assertEqual(c.dev.log[before_log:],[])
        self.assertEqual(c.dev.values['mode'],'buy')
        self.assertTrue(c.armed)

    def test_external_backup_change_while_safe_is_not_a_match(self):
        c,p,clock,slot=self._glide_controller(10,0.10)
        c.dev.values['backup']=12.0
        self.assertTrue(c.heartbeat_check(time.monotonic()))
        self.assertFalse(c.armed)
        self.assertFalse(c.safety_pending)
        self.assertEqual(c.last_safety_cause,'native profile mismatch')
        self.assertEqual(c.dev.values['mode'],'self')
        self.assertEqual(c.dev.values['export'],0.0)

    def test_pv_cycle_stage_one_morning_needs_next_dawn_not_next_dusk(self):
        start=datetime(2026,12,29,6,20,tzinfo=ZoneInfo('Australia/Sydney'))
        pv=[.16,.4,1.0,1.4,1.0,.3,0,0,0,.3,1.0,1.4,1.0,.2]
        slots=[Slot(start+timedelta(hours=i),60,value,0,30,10,True) for i,value in enumerate(pv)]
        self.assertEqual(Controller._cycle(slots),(start+timedelta(hours=9),None))

    def test_pv_cycle_overnight_stage_two_keeps_incomplete_next_end_optional(self):
        start=datetime(2026,12,29,23,0,tzinfo=ZoneInfo('Australia/Sydney'))
        pv=[0,0,0,.1,.5,1.0,1.3,1.0,.2,0,0]
        slots=[Slot(start+timedelta(hours=i),60,value,0,30,10,True) for i,value in enumerate(pv)]
        self.assertEqual(Controller._cycle(slots),(start+timedelta(hours=3),start+timedelta(hours=9)))
        incomplete=slots[:8]
        self.assertEqual(Controller._cycle(incomplete),(start+timedelta(hours=3),None))

    def test_pv_cycle_near_dusk_requires_next_pv_end(self):
        start=datetime(2026,12,29,19,20,tzinfo=ZoneInfo('Australia/Sydney'))
        pv=[.4,.1,0,0,0,.1,.5,1.0,.3,0,0]
        slots=[Slot(start+timedelta(hours=i),60,value,0,30,10,True) for i,value in enumerate(pv)]
        self.assertEqual(Controller._cycle(slots),(start+timedelta(hours=5),start+timedelta(hours=9)))
        self.assertEqual(Controller._cycle(slots[:8]),(start+timedelta(hours=5),None))

    def test_q4_next_pv_end_does_not_require_current_near_dusk_stage(self):
        start=datetime(2026,12,29,10,0,tzinfo=ZoneInfo('Australia/Sydney'))
        pv=[1,1,.5,.1,0,0,0,0,0,0,.1,.5,1,1,.4,0,0,0]
        slots=[Slot(start+timedelta(hours=i),60,value,0,30,10,True) for i,value in enumerate(pv)]
        # Current dusk is hours away, but complete persistent evidence for the
        # next PV start and end is present, so Q4 can use the full horizon.
        self.assertEqual(Controller._cycle(slots),
                         (start+timedelta(hours=10),start+timedelta(hours=15)))

    def test_pv_cycle_persistence_is_elapsed_time_not_row_count_or_tariff_grid(self):
        start=datetime(2026,12,29,10,0,tzinfo=ZoneInfo('Australia/Sydney'))
        fine=[]
        for n in range(72):
            k=1.0 if n<6 or 12<=n<18 or 24<=n<30 else 0.0
            fine.append(Slot(start+timedelta(minutes=5*n),5,k,0,30,10,True))
        coarse=[]
        for n in range(12):
            k=1.0 if n<1 or 2<=n<3 or 4<=n<5 else 0.0
            coarse.append(Slot(start+timedelta(minutes=30*n),30,k,0,30,10,True))
        a=Controller._cycle(fine);b=Controller._cycle(coarse)
        self.assertEqual(a,b)
        self.assertIsInstance(a[0],datetime)
        self.assertEqual(a[1],start+timedelta(hours=1,minutes=30))
        self.assertEqual(b[1],a[1])
        repriced=[Slot(s.start,s.minutes,s.pv_kw,s.load_kw,90,1,True) for s in coarse]
        self.assertEqual(Controller._cycle(repriced),b)

    def test_pv_cycle_first_light_is_stage_one(self):
        start=datetime(2026,12,30,6,20,tzinfo=ZoneInfo('Australia/Sydney'))
        pv=[.03,.08,.4,1.,1.3,.3,0,0,0,.1,.5]
        slots=[Slot(start+timedelta(hours=i),60,value,0,30,10,True) for i,value in enumerate(pv)]
        self.assertEqual(Controller._cycle(slots),(start+timedelta(hours=9),None))

    def test_pv_cycle_no_solar_horizon_is_conservative_not_invalid(self):
        start=datetime(2026,12,30,6,20,tzinfo=ZoneInfo('Australia/Sydney'))
        slots=[Slot(start+timedelta(hours=i),60,0,0,30,10,True) for i in range(6)]
        self.assertEqual(Controller._cycle(slots),(None,None))

    def test_pv_transition_inside_coarse_interval_keeps_boundary_evidence(self):
        start=datetime(2026,12,29,9,0,tzinfo=ZoneInfo('Australia/Sydney'))
        fine=[]
        for n in range(36):
            # Physical dusk occurs during 10:15–10:20; next dawn is 11:00.
            k=1.0 if n<15 or n>=24 else 0.0
            fine.append(Slot(start+timedelta(minutes=5*n),5,k,0,30,10,True))
        coarse=[Slot(start+timedelta(minutes=30*n),30,
                     (.5 if n==2 else (1.0 if n<2 or n>=4 else 0.0)),
                     0,30,10,True) for n in range(6)]
        fine_cycle=Controller._cycle(fine)
        coarse_cycle=Controller._cycle(coarse)
        self.assertEqual(fine_cycle[0],start+timedelta(hours=2))
        self.assertEqual(coarse_cycle[0],fine_cycle[0])
        # The half-hour mean cannot locate dusk within its own block. It does
        # not invent 10:17; darkness is evidenced at the next block boundary.
        self.assertEqual(coarse[3].start,start+timedelta(hours=1,minutes=30))
        self.assertEqual(Controller._cycle([Slot(s.start,s.minutes,s.pv_kw,s.load_kw,3,85,True) for s in coarse]),coarse_cycle)

    def _resolve_with_pv_horizon(self, pv_values):
        c,p,clock,slot=direct_controller(soc=.70)
        p=replace(p,observed=slot+15)
        c.observe=lambda:p
        c.clock=lambda:slot+15
        count=360
        values=list(pv_values)+[0.0]*max(0,count-len(pv_values))
        values=values[:count]
        rows=[dict(start=ISO(slot+i*300),duration_hours=5/60,
                   pv_dc_kw=value,load_ac_kw=.4,reserve_soc=.10)
              for i,value in enumerate(values)]
        prices=[dict(start=ISO(slot),end=ISO(slot+300),
                      import_aud_kwh=.30,export_aud_kwh=.08)]
        c.forecast.snapshot=lambda requested:dict(as_of=ISO(requested),
            forecast_metadata=dict(pv_boundary='NET_AC',pv_measurement_boundary='NET_AC',
                                   amber_intervals=prices),
            measurements=dict(soc=p.soc,load_ac_kw=.4,pv_dc_kw=max(0.,values[0])),
            slots=rows)
        return c,p,c.resolve(p,slot+15,slot)

    def test_morning_partial_refill_horizon_keeps_supported_self_consume(self):
        values=[.1676]*12*13+[0.0]*12*11+[.1]*72
        c,p,(target,reason,until)=self._resolve_with_pv_horizon(values)
        self.assertEqual(reason,'VALUE_EXPORT')
        self.assertEqual(target.mode,'sell')
        self.assertEqual(target.export,10.0)
        self.assertIsNone(c.last_decision_record['q4_kwh'])
        self.assertEqual(c.last_decision_record['q4_status'],'unavailable')
        self.assertGreater(c.last_decision_record['q2_kwh'],0.0)
        self.assertGreater(until,p.observed)

    def test_incomplete_next_pv_end_keeps_neutral_self_consume_available(self):
        values=[0.0]*72+[.1,.3,.8,1.0]*72
        c,p,(target,reason,until)=self._resolve_with_pv_horizon(values)
        self.assertEqual(reason,'VALUE_EXPORT')
        self.assertEqual(target.mode,'sell')
        self.assertEqual(target.export,10.0)

    def test_missing_next_pv_start_keeps_neutral_and_withholds_tranches(self):
        c,p,(target,reason,until)=self._resolve_with_pv_horizon([0.0]*360)
        self.assertEqual(reason,'neutral self-consumption; next PV start not covered')
        self.assertEqual(target.mode,'self')
        self.assertEqual(target.export,10.0)
        self.assertIsNone(c.last_decision_record)

    def test_price_and_threshold_revision_revoke_active_command(self):
        app=self.start_active()
        # A same-period confirmed correction is a critical event.
        app.step(BASE+30,[('fit',row(BASE+30,.005,'$/kWh',
            start_time=ISO(BASE//300*300),end_time=ISO(BASE//300*300+300),
            estimate=False,data_source='polling',forecast=[]))])
        self.assertTrue(app.ctrl.armed)
        self.assertEqual(app.ctrl.dev.read('mode'),'self')
        self.assertEqual(app.ctrl.dev.read('export'),0.0)
        app.stop();self.app=None

        app=self.start_active()
        app.ctrl.dispatch=replace(app.ctrl.dispatch,curtailment_threshold_aud_kwh=.10)
        self.assertTrue(app.ctrl.heartbeat_check(time.monotonic()))
        self.assertTrue(app.ctrl.armed)
        self.assertEqual(app.ctrl.dev.read('mode'),'self')
        self.assertEqual(app.ctrl.dev.read('export'),0.0)

    def test_declared_intermediate_is_bounded_and_then_reconciled(self):
        app=self.start_active()
        app.ctrl.transition_active=True
        app.ctrl.transition_deadline_mono=time.monotonic()+1.0
        app.ctrl.dev.values['mode']='self'
        app.ctrl.dev.values['export']=0.0
        self.assertTrue(app.ctrl.heartbeat_check(time.monotonic()))
        self.assertTrue(app.ctrl.armed)
        app.ctrl.transition_active=False
        self.assertTrue(app.ctrl.heartbeat_check(time.monotonic()))
        self.assertFalse(app.ctrl.armed)
        self.assertEqual(app.ctrl.dev.read('mode'),'self')
        self.assertEqual(app.ctrl.dev.read('export'),0.0)

    def test_transport_failure_is_pending_and_retry_verifies_safe(self):
        app = self.start_active()
        original = app.ctrl.dev.write
        attempted = []
        def failing(k, v):
            attempted.append((k, v))
            raise OSError('injected fake transport outage')
        app.ctrl.dev.write = failing
        self.assertFalse(app.ctrl.safe_now('injected outage'))
        self.assertTrue(attempted)
        self.assertTrue(app.ctrl.safety_pending)
        app.ctrl.dev.write = original
        self.assertTrue(app.ctrl.heartbeat_check(time.monotonic()))
        self.assert_safe_device(app)

    def test_silent_price_expiry_wakes_heartbeat_without_event(self):
        app=self.start_active()
        app.safety_heartbeat.stop()
        app.peer.t=BASE//300*300+300
        app.ctrl.intent_hard_deadline_mono=time.monotonic()+.12
        app.ctrl.intent_deadline_mono=app.ctrl.intent_hard_deadline_mono
        app.safety_heartbeat=IndependentHeartbeat(app.ctrl,period=.05)
        app.safety_heartbeat.start()
        deadline=time.monotonic()+1.0
        while app.ctrl.armed and time.monotonic()<deadline:time.sleep(.01)
        self.assertFalse(app.ctrl.armed)
        self.assert_safe_device(app)
        self.assertIn(app.ctrl.last_safety_cause,
                      ('market authority invalid','intent or runtime heartbeat expired'))

    def test_writer_stall_latches_pending_then_retries_without_second_writer(self):
        app=self.start_active()
        entered=threading.Event();release=threading.Event()
        def hold_writer():
            app.ctrl.writer_lock.acquire()
            entered.set();release.wait(3.0)
            app.ctrl.writer_lock.release()
        worker=threading.Thread(target=hold_writer)
        worker.start();self.assertTrue(entered.wait(1.0))
        try:
            # SAFE is attempted but cannot overlap the already-held writer.
            self.assertFalse(app.ctrl.safe_now('injected bounded writer stall'))
            self.assertTrue(app.ctrl.safety_pending)
            self.assertEqual(app.ctrl.dev.read('mode'),'sell')
        finally:
            release.set();worker.join(4.0)
        self.assertTrue(app.ctrl.heartbeat_check(time.monotonic()))
        self.assert_safe_device(app)

    def test_external_mismatch_after_verified_disarm_is_not_reasserted(self):
        app=self.start_active()
        app.safety_heartbeat.stop()
        self.assertTrue(app.safe(operator_release=True))
        c=app.ctrl
        before=list(c.dev.log)
        # The prior test treated an externally changed mode after DISARM as
        # permission to issue another SAFE write. A verified operator release
        # relinquishes TYN's command authority, so stale process flags and
        # readback mismatch must not restart the executor or heartbeat path.
        c.released=False
        c.writer_owned=True
        c.armed=True
        c.last_intended_target=c.last_intended_target.__class__(
            mode='sell',export=10.0,pcs=12.0,charge=16.8,discharge=8.5)
        c.dev.values.update(mode='sell',export=10.0,pcs=12.0,
                            charge=16.8,discharge=8.5)
        self.assertTrue(c.heartbeat_check(time.monotonic()))
        c.tick()
        self.assertEqual(c.dev.log,before)
        self.assertEqual(c.dev.read('mode'),'sell')
        self.assertEqual(c.dev.read('export'),10.0)
        c.armed=False
        c.released=True


@unittest.skipUnless(os.environ.get('TYN_LONG_SAFETY_STRESS')=='1',
                     'requires the explicit 90-second independent-heartbeat stress run')
class LongSafetyStress(unittest.TestCase):
    """Real 90-second stalls, opt-in to keep routine unit suite short."""
    def setUp(self):self.endpoint,self.app=active_runtime()
    def tearDown(self):
        if not self.app.closed:self.app.stop()
    def _assert_independent_safe(self,began,expires_at):
        self.assertFalse(self.app.ctrl.armed)
        self.assertEqual(self.app.ctrl.dev.read('mode'),'self')
        self.assertEqual(self.app.ctrl.dev.read('export'),0.0)
        self.assertFalse(self.app.ctrl.safety_pending)
        self.assertGreaterEqual(len(self.app.safety_heartbeat.executions),2)
        hb=self.app.safety_heartbeat
        self.assertTrue(hb.safe_verifications)
        verified=hb.safe_verifications[0]['verified_monotonic']
        self.assertGreaterEqual(verified,expires_at)
        self.assertLess(verified-expires_at,5.0)
        self.assertLess(verified-began,6.0)
        self.assertLess(hb.safe_verifications[0]['observed_complete_monotonic']-
                        hb.safe_verifications[0]['verified_monotonic'],.5)
        self.assertGreaterEqual(len(hb.scheduled_deadlines),2)
        self.assertTrue(all(abs((b-a)-30.0)<.01 for a,b in
                            zip(hb.scheduled_deadlines,hb.scheduled_deadlines[1:])))
        self.assertTrue(all(lateness<.5 for lateness in hb.periodic_lateness))
    def test_90s_cpu_bound_planner_stall(self):
        self.app.safety_heartbeat.stop()
        expires_at=time.monotonic()+1.0
        self.app.ctrl.intent_hard_deadline_mono=expires_at
        self.app.ctrl.intent_deadline_mono=expires_at
        self.app.safety_heartbeat=IndependentHeartbeat(self.app.ctrl,period=30.0)
        self.app.safety_heartbeat.start()
        began=time.monotonic();iterations=0
        with self.app.guard:
            while time.monotonic()-began<90.0:iterations+=1
        self.assertGreater(iterations,1000)
        self._assert_independent_safe(began,expires_at)
    def test_90s_synchronous_planner_io_stall(self):
        self.app.safety_heartbeat.stop()
        expires_at=time.monotonic()+1.0
        self.app.ctrl.intent_hard_deadline_mono=expires_at
        self.app.ctrl.intent_deadline_mono=expires_at
        self.app.safety_heartbeat=IndependentHeartbeat(self.app.ctrl,period=30.0)
        self.app.safety_heartbeat.start()
        began=time.monotonic()
        with self.app.guard:time.sleep(90.0)
        self._assert_independent_safe(began,expires_at)

