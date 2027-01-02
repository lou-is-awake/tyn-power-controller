"""Operational log fidelity, boundedness and isolation from physical authority."""
import logging
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from ha_app import _OperationalLogHandler
from heartbeat import IndependentHeartbeat
from runtime import row
from test_independent_safety import active_runtime
import test_disarm_observer
from test_native_qualification import BASE


class OperationalLogging(unittest.TestCase):
    def test_same_confirmed_pair_advisory_then_executed_is_two_truthful_rows(self):
        _,app=active_runtime()
        self.addCleanup(app.stop)
        app.safety_heartbeat.stop()
        app.preview_dispatch=app.dispatch
        self.assertTrue(app.safe(operator_release=True))
        test_disarm_observer.DisarmObserver.cover_forward_sell_prices(app)
        with self.assertLogs('tyn.runtime',level='INFO') as emitted:
            t=BASE+30
            app.step(t,[('pv',row(t,2100,'W')),('load',row(t,450,'W')),('soc',row(t,70,'%'))])
            self.assertTrue(app.preview.get('read_only'))
            app.ctrl.arm();app.ctrl.arm()
            t=BASE+45
            app.step(t,[('pv',row(t,2100,'W')),('load',row(t,450,'W')),('soc',row(t,70,'%'))])
            self.assertTrue(app.ctrl.armed)
            self.assertIsNotNone(app.ctrl.authorization)
            # Ordinary wakes (including repeated auth command IDs and tiny
            # changes to forecast/load quantities) cannot flood stdout.
            t=BASE+60
            app.step(t,[('pv',row(t,2100,'W')),('load',row(t,451,'W')),('soc',row(t,70,'%'))])
            app._log_confirmed_cycle();app._log_confirmed_cycle()
            self.assertTrue(app.safe(operator_release=True))
            t=BASE+75
            app.step(t,[('soc',row(t,70,'%'))])
        rows=[s for s in emitted.output if 'confirmed_cycle ' in s]
        self.assertEqual(len(rows),3,rows)
        first,second,third=rows
        self.assertIn('authority=DISARM',third)
        self.assertIn('decision_source=read_only_preview',third)
        self.assertIn('authority=DISARM',first)
        self.assertIn('decision_source=read_only_preview',first)
        self.assertIn('verified=False',first)
        self.assertIn('heartbeat=skipped_disarmed',first)
        self.assertIn('readback_mode=unavailable',first)
        self.assertIn('advisory_profile=sell/export_10kW',first)
        self.assertIn('authority=ARM',second)
        self.assertIn('decision_source=executor',second)
        self.assertIn('vo=complete',second)
        self.assertIn('vo_precompute=not_ready_for_current_slot',second)
        self.assertIn('q1_kwh=0.0000',second)
        self.assertIn('va_result=complete',second)
        self.assertIn('verified=True',second)
        self.assertIn('readback_mode=sell',second)
        self.assertIn('readback_export_kw=10.0000',second)
        self.assertIn('heartbeat=active',second)
        self.assertNotIn('sensor.',second)
        self.assertEqual(first.split('slot_utc=')[1].split()[0],second.split('slot_utc=')[1].split()[0])

    def test_manual_transition_does_not_relabel_previous_vova_as_current(self):
        _,app=active_runtime()
        self.addCleanup(app.stop)
        app.safety_heartbeat.stop()
        with self.assertLogs('tyn.runtime',level='INFO') as emitted:
            app.manual_dispatch('standby')
            app._log_confirmed_cycle()
        rows=[s for s in emitted.output if 'confirmed_cycle ' in s]
        self.assertEqual(len(rows),1,rows)
        self.assertIn('decision_source=manual',rows[0])
        self.assertIn('vo=not_evaluated',rows[0])
        self.assertIn('va=not_evaluated_manual',rows[0])
        self.assertIn('manual_verified=True',rows[0])
        self.assertIn('readback_mode=standby',rows[0])
        self.assertTrue(any('manual_dispatch selected=standby' in s for s in emitted.output))

    def test_logging_failure_cannot_prevent_explicit_release(self):
        _,app=active_runtime()
        self.addCleanup(app.stop)
        app.preview_dispatch=app.dispatch
        with patch('runtime.LOGGER.log',side_effect=OSError('stdout unavailable')):
            self.assertTrue(app.ctrl.release())
            self.assertTrue(app.ctrl.released)
            self.assertFalse(app.arm_requested)
            self.assertFalse(app.safety_heartbeat.active_event.is_set())
            writes=list(app.ctrl.dev.log)
            t=BASE+30
            app.step(t,[('soc',row(t,70,'%'))])
            self.assertEqual(app.ctrl.dev.log,writes)

    def test_heartbeat_periodic_and_critical_summary_with_unchanged_wake_dedup(self):
        class Controller:
            owner=SimpleNamespace(arm_requested=True)
            reason='SELF_CONSUME';safety_pending=False
            def heartbeat_check(self,now):return True
        hb=IndependentHeartbeat(Controller())
        with self.assertLogs('tyn.heartbeat',level='INFO') as emitted:
            for _ in range(3):hb._check(periodic=False)
            hb._check(periodic=True,scheduled_deadline=time.monotonic())
        rows=[s for s in emitted.output if 'heartbeat_check ' in s]
        self.assertEqual(len(rows),2,rows)
        self.assertIn('kind=critical authority=ARM result=pass',rows[0])
        self.assertIn('kind=periodic authority=ARM result=pass',rows[1])
        self.assertIn('critical_checks_since_last_period=3',rows[1])
        self.assertEqual(len(hb.executions),4)
        with patch('heartbeat.LOGGER.info',side_effect=OSError('stdout unavailable')):
            hb._check(periodic=True,scheduled_deadline=time.monotonic())
        self.assertEqual(len(hb.executions),5)
        self.assertIsNone(hb.last_error)

    def test_disarmed_heartbeat_parks_and_logs_skip_without_checks(self):
        class Controller:
            owner=SimpleNamespace(arm_requested=False)
            def heartbeat_check(self,now):raise AssertionError('disarmed check ran')
        hb=IndependentHeartbeat(Controller(),period=.02)
        with self.assertLogs('tyn.heartbeat',level='INFO') as emitted:
            hb.start()
            try:time.sleep(.07)
            finally:self.assertTrue(hb.stop())
        self.assertEqual(len(emitted.output),1)
        self.assertIn('heartbeat_skipped reason=operator_disarmed',emitted.output[0])
        self.assertEqual(hb.executions,[])
        self.assertEqual(hb.scheduled_deadlines,[])

    def test_nonblocking_operational_queue_drops_are_counted_and_reported(self):
        entered=threading.Event();release=threading.Event();written=[]
        class SlowStream:
            def write(self,message):
                entered.set();release.wait(2.0);written.append(message)
            def flush(self):pass
        handler=_OperationalLogHandler(SlowStream(),capacity=2)
        try:
            record=lambda i: logging.LogRecord('tyn.test',logging.INFO,'',0,'message=%d',(i,),None)
            handler.handle(record(0));self.assertTrue(entered.wait(.5))
            started=time.monotonic()
            for i in range(1,101):handler.handle(record(i))
            self.assertLess(time.monotonic()-started,.5)
            self.assertEqual(handler.dropped_count,98)
            # An unresponsive sink must not prevent app shutdown.
            started=time.monotonic();self.assertFalse(handler.stop(.02))
            self.assertLess(time.monotonic()-started,.3)
        finally:
            release.set();self.assertTrue(handler.stop(1.0));handler.close()
        self.assertTrue(any('operational_log_backpressure dropped_since_last=98 dropped_total=98' in s for s in written),written)
        self.assertEqual(sum('message=' in s for s in written),3)


if __name__=='__main__':unittest.main()
