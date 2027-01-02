"""Explicit DISARM relinquishes command authority while observation continues."""
import threading
import time
import unittest
from dataclasses import replace
from tempfile import TemporaryDirectory

from native import fixture, synthetic_dispatch_settings
from runtime import iso, row
from runtime_types import Target
from heartbeat import IndependentHeartbeat
from test_independent_safety import active_runtime
from test_native_qualification import BASE, install_initial_states


class DisarmObserver(unittest.TestCase):
    def own_active(self):
        endpoint, app = active_runtime()
        self.addCleanup(lambda: None if app.closed else app.stop())
        return endpoint, app

    @staticmethod
    def cover_forward_sell_prices(app):
        for role, price in (('buy', .30), ('fit', .20)):
            market = dict(app.source.cache[role])
            attrs = dict(market['attributes'])
            attrs['forecast'] = [dict(time=iso(BASE+offset), value=price)
                                 for offset in range(0, 48*3600+1, 300)]
            market['attributes'] = attrs
            market['state'] = str(price)
            app.source.cache[role] = market

    def test_disarm_keeps_observation_and_advisory_preview_without_commands(self):
        _, app = self.own_active()
        app.safety_heartbeat.stop()
        c = app.ctrl
        old_record = c.last_decision_snapshot()
        self.assertTrue(app.safe(operator_release=True))
        self.cover_forward_sell_prices(app)
        app.preview_dispatch = app.dispatch
        self.assertFalse(app.arm_requested)
        self.assertTrue(c.released)
        writes = list(c.dev.log)
        count = app.count
        now = BASE + 30
        app.step(now, [('pv', row(now, 2100, 'W')),
                       ('load', row(now, 450, 'W')),
                       ('soc', row(now, 70, '%'))])
        self.assertGreater(app.count, count)
        self.assertTrue(app.source.observe().ready)
        self.assertTrue(app.preview.get('read_only'))
        self.assertNotEqual(app.preview.get('status'), 'waiting')
        self.assertIsNotNone(c.preview_decision_record)
        self.assertEqual(c.last_decision_snapshot(), old_record)
        self.assertIsNone(c.authorization)
        self.assertFalse(c.armed)
        self.assertEqual(c.dev.log, writes)
        app._last_cycle_log_signature = None
        with self.assertLogs('tyn.runtime', level='INFO') as emitted:
            app._log_confirmed_cycle()
        self.assertTrue(any('decision_source=read_only_preview' in line
                            for line in emitted.output))

    def test_commissioned_disarm_dashboard_never_relabels_cached_executor_decision(self):
        from dashboard import NativeDashboardRuntime
        _,app=self.own_active();app.safety_heartbeat.stop();app.control_enabled=True
        adapter=NativeDashboardRuntime(app);self.assertIsNotNone(app.ctrl.last_decision_snapshot())
        self.assertTrue(app.safe(operator_release=True));app.preview={'status':'unavailable','read_only':True,'reason':'waiting for inputs'}
        state=adapter.state();self.assertFalse(state['decision']['current_for_market']);self.assertEqual(state['selected_intent']['source'],'none');self.assertFalse(state['va_assessment']['current']);self.assertEqual(state['vo']['quantities'],{})
        app.preview_dispatch=app.dispatch;self.cover_forward_sell_prices(app);app.preview={'status':'available','kind':'vova','read_only':True,'valid_until':app.peer.t+300,'reason':'advisory','vo_va':{'decision':{'intent':'sell','quantity_kwh':1.5},'q1_kwh':1.25,'q2_kwh':2.,'q3_kwh':0.,'q4_kwh':1.,'vo':{'status':'complete'}}}
        state=adapter.state();self.assertEqual(state['selected_intent']['source'],'read_only_preview');self.assertFalse(state['selected_intent']['authorized']);self.assertEqual(state['vo']['quantities']['Q1']['kwh'],1.25);self.assertFalse(state['decision']['current_for_market'])

    def test_ev_plan_and_settings_changes_invalidate_disarmed_preview(self):
        _, app = self.own_active()
        app.safety_heartbeat.stop()
        self.assertTrue(app.safe(operator_release=True))
        self.cover_forward_sell_prices(app)
        app.preview_dispatch = app.dispatch
        at = BASE + 30
        app._refresh_read_only_preview(at)
        first = app.preview_key
        app.source.inputs = replace(app.source.inputs, ev_plan_committed=True,
            ev_plan_start=at+300, ev_plan_end=at+900, ev_plan_kw=4.2,
            ev_plan_expires_at=at+900)
        app._refresh_read_only_preview(at+1)
        second = app.preview_key
        self.assertNotEqual(first, second)
        app.preview_dispatch = replace(app.preview_dispatch, export_kw=9.0)
        app._refresh_read_only_preview(at+2)
        self.assertNotEqual(second, app.preview_key)
        self.assertTrue(app.preview.get('read_only'))
        self.assertIsNone(app.ctrl.authorization)

    def test_current_arm_evaluation_remains_visible_when_execution_is_unverified(self):
        _, app = self.own_active()
        self.assertTrue(app.arm_requested)
        self.assertIsNotNone(app.ctrl.last_decision_snapshot())
        # Simulate an actuator gate/readback failure after the current-slot
        # engine evaluation. Keep ARM requested so diagnostics retain the
        # attempted decision while separately showing verification as false.
        app.ctrl.armed = False
        app.ctrl.safety_pending = True
        app._last_cycle_log_signature = None
        with self.assertLogs('tyn.runtime', level='INFO') as emitted:
            app._log_confirmed_cycle()
        line = next(line for line in emitted.output if 'confirmed_cycle ' in line)
        self.assertIn('decision_source=executor', line)
        self.assertIn('verified=False', line)
        self.assertIn('executor_gate=', line)
        self.assertIn('failure_type=', line)

    def test_released_disarm_rejects_stale_direct_executor_and_heartbeat_calls(self):
        _, app = self.own_active()
        app.safety_heartbeat.stop()
        c = app.ctrl
        self.assertTrue(app.safe(operator_release=True))
        before = list(c.dev.log)
        # Simulate stale process-local state and ownership being reasserted
        # after the durable, verified DISARM receipt.
        c.released = False
        c.writer_owned = True
        c.armed = True
        c.last_intended_target = Target('sell', 10.0, 12.0, 16.8, 8.5)
        c.dev.values.update(mode='sell', export=10.0, pcs=12.0,
                            charge=16.8, discharge=8.5)
        self.assertTrue(c.heartbeat_check(time.monotonic()))
        c.tick()
        self.assertEqual(c.dev.log, before)
        self.assertEqual(c.dev.values['mode'], 'sell')
        self.assertEqual(c.dev.values['export'], 10.0)
        c.armed = False
        c.released = True

    def test_manual_dispatch_is_rejected_after_disarm_without_safe_write(self):
        _, app = self.own_active()
        app.safety_heartbeat.stop()
        c = app.ctrl
        self.assertTrue(app.safe(operator_release=True))
        before = list(c.dev.log)
        with self.assertRaisesRegex(RuntimeError, 'operator ARM'):
            app.manual_dispatch('self')
        with self.assertRaisesRegex(RuntimeError, 'operator ARM'):
            c.manual_select('self')
        self.assertEqual(c.dev.log, before)

    def test_completed_disarm_blocks_stale_expiry_boundary_and_direct_safe(self):
        _, app = self.own_active()
        app.safety_heartbeat.stop()
        c = app.ctrl
        until = app.manual_dispatch('charge_pv')
        app.peer.t = int(until + 15)
        self.assertTrue(c.heartbeat_check(time.monotonic()))
        self.assertTrue(app._manual_expiry_safe_boundary)
        self.assertTrue(app.safe(operator_release=True))
        self.assertTrue(c.released)
        self.assertFalse(app.arm_requested)
        self.assertFalse(app._manual_expiry_safe_boundary)

        # Model a stale queued timer boundary and an external physical change
        # after release. Neither the runtime wake nor direct safe_now may probe
        # or reclaim the gateway once verified DISARM completed.
        app._manual_expiry_safe_boundary = True
        c.dev.values.update(mode='sell', export=10.0)
        reads = []
        original_read = c.dev.read
        c.dev.read = lambda key: (reads.append(key), original_read(key))[1]
        writes = list(c.dev.log)
        generation = c.generation
        self.assertTrue(c.safe_now('stale SAFE after release',
                                   release_after_verified=True))
        self.assertEqual(c.generation, generation)
        self.assertFalse(c.release_pending)
        app.step(app.peer.t + 15, [])
        self.assertEqual(reads, [])
        self.assertEqual(c.dev.log, writes)
        self.assertEqual(c.generation, generation)

    def test_queued_heartbeat_rechecks_completed_disarm_before_any_read(self):
        _,app=self.own_active();app.safety_heartbeat.stop();c=app.ctrl
        base_lock=c.writer_lock;waiting=threading.Event();resume=threading.Event()
        class Gate:
            def acquire(self,timeout=None):
                if threading.current_thread().name=='queued-before-release':
                    waiting.set()
                    if not resume.wait(2):return False
                return base_lock.acquire(timeout=timeout)
            def release(self):return base_lock.release()
        c.writer_lock=Gate();results=[]
        th=threading.Thread(name='queued-before-release',target=lambda:results.append(c.heartbeat_check()))
        th.start()
        try:
            self.assertTrue(waiting.wait(2));self.assertTrue(app.safe(operator_release=True))
            before=list(c.dev.log);reads=[];read=c.dev.read
            c.dev.read=lambda key:(reads.append(key),read(key))[1]
            c.dev.values.update(mode='sell',export=10.)
            resume.set();th.join(2)
            self.assertFalse(th.is_alive());self.assertEqual(results,[True]);self.assertEqual(reads,[]);self.assertEqual(c.dev.log,before)
        finally:resume.set();th.join(2);c.writer_lock=base_lock

    def test_heartbeat_read_exception_requests_safe(self):
        _,app=self.own_active();app.safety_heartbeat.stop();c=app.ctrl
        original=c.dev.read;calls=[]
        def once(key):
            if not calls:
                calls.append(key);raise OSError('one failed readback')
            return original(key)
        c.dev.read=once
        try:
            self.assertTrue(c.heartbeat_check());self.assertEqual(c.last_safety_cause,'heartbeat observation failed');self.assertEqual(c.dev.values['mode'],'self')
        finally:c.dev.read=original

    def test_new_manual_selection_clears_expired_manual_boundary(self):
        _, app = self.own_active()
        app.safety_heartbeat.stop()
        c = app.ctrl
        until = app.manual_dispatch('charge_pv')
        app.peer.t = int(until + 15)
        self.assertTrue(c.heartbeat_check(time.monotonic()))
        self.assertTrue(app._manual_expiry_safe_boundary)

        next_until = app.manual_dispatch('charge_pv')
        self.assertGreater(next_until, app.peer.t)
        self.assertFalse(app._manual_expiry_safe_boundary)
        app.wake({})
        self.assertEqual(app.d.get('manual_mode'), 'charge_pv')
        self.assertEqual(c.reason, 'manual charge')
        self.assertEqual(c.dev.values['mode'], 'buy')

    def test_heartbeat_queued_before_manual_publish_rechecks_manual_authority(self):
        _, app = self.own_active()
        app.safety_heartbeat.stop()
        c = app.ctrl
        base_lock = c.writer_lock
        waiting = threading.Event()
        resume = threading.Event()
        hb_thread_name = 'barrier-heartbeat-check'

        class GatedWriterLock:
            def acquire(self, timeout=None):
                if threading.current_thread().name == hb_thread_name:
                    waiting.set()
                    if not resume.wait(2.0):
                        return False
                return base_lock.acquire(timeout=timeout)
            def release(self):
                return base_lock.release()

        c.writer_lock = GatedWriterLock()
        result = []
        worker = threading.Thread(name=hb_thread_name,
            target=lambda: result.append(c.heartbeat_check(time.monotonic())))
        try:
            worker.start()
            self.assertTrue(waiting.wait(2.0))
            app.manual_dispatch('export_pv')
            self.assertEqual(c.dev.values['mode'], 'sell')
            self.assertEqual(c.reason, 'manual export')
        finally:
            resume.set()
            worker.join(3.0)
            c.writer_lock = base_lock
        self.assertFalse(worker.is_alive())
        self.assertEqual(result, [True])
        self.assertEqual(c.reason, 'manual export')
        self.assertEqual(c.dev.values['mode'], 'sell')
        self.assertTrue(c.armed)

    def test_missing_economic_authorization_still_forces_safe(self):
        _, app = self.own_active()
        app.safety_heartbeat.stop()
        c = app.ctrl
        self.assertEqual(c.dev.values['mode'], 'sell')
        c.authorization = None
        self.assertTrue(c.heartbeat_check(time.monotonic()))
        self.assertEqual(c.reason, 'SAFE_VERIFIED')
        self.assertEqual(c.dev.values['mode'], 'self')
        self.assertEqual(c.dev.values['export'], 0.0)

    def test_heartbeat_scheduler_pauses_on_completed_disarm_and_resumes_on_arm(self):
        _, app = self.own_active()
        c = app.ctrl
        hb = app.safety_heartbeat
        self.assertTrue(hb.active_event.is_set())
        self.assertTrue(app.safe(operator_release=True))
        self.assertFalse(hb.active_event.is_set())
        before = len(hb.executions)
        scheduled = len(hb.scheduled_deadlines)
        hb.request_check()
        time.sleep(.35)
        self.assertEqual(len(hb.executions), before)
        self.assertEqual(len(hb.scheduled_deadlines), scheduled)
        app.ctrl.arm()
        self.assertTrue(app.ctrl.armed)
        self.assertTrue(hb.active_event.is_set())

    def test_heartbeat_long_disarm_pause_resets_period_without_missed_deadlines(self):
        class Controller:
            authorization=None
            armed=False
            intent_deadline_mono=0.0
            safety_verified_at=None
            safety_pending=True
            last_safety_cause=None
            def heartbeat_check(self, now):pass

        hb=IndependentHeartbeat(Controller(),period=.10)
        hb.start()
        self.addCleanup(hb.stop)
        time.sleep(.02)
        hb.set_active(False)
        time.sleep(.25)
        paused_counts=(len(hb.executions),len(hb.scheduled_deadlines),hb.missed)
        self.assertEqual(paused_counts,(0,0,0))
        hb.set_active(True)
        time.sleep(.02)
        # Re-arm produces an immediate critical check, but the periodic
        # deadline starts fresh instead of catching up from the old deadline.
        self.assertEqual(len(hb.scheduled_deadlines),0)
        self.assertEqual(hb.missed,0)
        time.sleep(.11)
        self.assertEqual(len(hb.scheduled_deadlines),1)
        self.assertEqual(len(hb.deadlines),1)
        self.assertEqual(len(hb.periodic_lateness),1)
        self.assertEqual(hb.missed,0)

    def test_disarm_racing_with_inflight_executor_finishes_with_verified_safe(self):
        _, app = self.own_active()
        app.safety_heartbeat.stop()
        c = app.ctrl
        observe = c.observe
        c.observe = lambda: replace(observe(), glide_enabled=False)
        c._resolve_impl = lambda p, t, slot, **kwargs: (
            Target('sell', 10.0, 12.0, 16.8, 7.3), 'VALUE_EXPORT', slot+300)
        entered = threading.Event()
        continue_write = threading.Event()
        original_write = c.dev.write
        paused = [False]
        def pause_executor_write(key, value):
            if key == 'discharge' and value == 7.3 and not paused[0]:
                paused[0] = True
                entered.set()
                if not continue_write.wait(3.0):raise TimeoutError('test write release')
            original_write(key, value)
        c.dev.write = pause_executor_write
        step_result = []
        step_thread = threading.Thread(target=lambda:step_result.append(
            app.step(BASE+30, [('pv', row(BASE+30, 2000, 'W')),
                               ('load', row(BASE+30, 400, 'W')),
                               ('soc', row(BASE+30, 70, '%'))])))
        step_thread.start()
        self.assertTrue(entered.wait(2.0))
        release_result = []
        release_thread = threading.Thread(target=lambda:release_result.append(
            app.safe(operator_release=True)))
        release_thread.start()
        time.sleep(.05)
        self.assertTrue(release_thread.is_alive())
        continue_write.set()
        step_thread.join(3.0)
        release_thread.join(3.0)
        self.assertFalse(step_thread.is_alive())
        self.assertFalse(release_thread.is_alive())
        self.assertEqual(release_result, [True])
        self.assertFalse(c.armed)
        self.assertTrue(c.released)
        self.assertEqual(c.dev.values['mode'], 'self')
        self.assertEqual(c.dev.values['export'], 0.0)
        writes = list(c.dev.log)
        c.tick()
        self.assertEqual(c.dev.log, writes)

    def test_failed_disarm_release_retries_safe_until_verified(self):
        _, app = self.own_active()
        app.safety_heartbeat.stop()
        c = app.ctrl
        original_write = c.dev.write
        fail_once = [True]
        def fail_first_safe_export(key, value):
            if key == 'export' and value == 0.0 and fail_once[0]:
                fail_once[0] = False
                raise OSError('injected first SAFE write failure')
            original_write(key, value)
        c.dev.write = fail_first_safe_export
        self.assertFalse(app.safe(operator_release=True))
        self.assertFalse(app.arm_requested)
        self.assertTrue(c.release_pending)
        self.assertTrue(c.safety_pending)
        self.assertTrue(app.safety_heartbeat.active_event.is_set())
        # The disarmed executor entry can only retry the already-authorized
        # final SAFE release, never resume economic dispatch.
        c.tick()
        self.assertFalse(c.release_pending)
        self.assertTrue(c.released)
        self.assertFalse(c.armed)
        self.assertEqual(c.dev.values['mode'], 'self')
        self.assertEqual(c.dev.values['export'], 0.0)

    def test_verified_disarm_survives_restart_without_executor_commands(self):
        with TemporaryDirectory() as directory:
            path = directory+'/tyn.sqlite3'
            endpoint, app = fixture(BASE, path, synthetic_dispatch_settings(),
                                    synthetic_history=True)
            install_initial_states(endpoint, app)
            app.connect()
            self.addCleanup(lambda:None if app.closed else app.stop())
            app.ctrl.arm()
            self.assertTrue(app.ctrl.armed)
            self.assertTrue(app.safe(operator_release=True))
            app.stop()

            endpoint2, restarted = fixture(BASE+30, path,
                synthetic_dispatch_settings(), synthetic_history=True)
            install_initial_states(endpoint2, restarted)
            self.addCleanup(lambda:None if restarted.closed else restarted.stop())
            self.assertTrue(restarted.release_complete)
            restarted.connect()
            writes = list(restarted.ctrl.dev.log)
            self.assertFalse(restarted.arm_requested)
            self.assertTrue(restarted.ctrl.released)
            self.assertFalse(restarted.safety_heartbeat.active_event.is_set())
            now = BASE+45
            restarted.step(now, [('pv', row(now, 2000, 'W')),
                                 ('load', row(now, 400, 'W')),
                                 ('soc', row(now, 70, '%'))])
            self.assertEqual(restarted.ctrl.dev.log, writes)
            self.assertTrue(restarted.preview.get('read_only'))


if __name__ == '__main__':
    unittest.main()
