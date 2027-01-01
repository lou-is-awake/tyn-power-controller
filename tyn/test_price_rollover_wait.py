"""Focused runtime/provider regressions for the 5-minute Amber rollover."""
import unittest

from runtime import row
from host import pending_pair
from test_independent_safety import active_runtime
from test_native_qualification import BASE, ISO


def price_row(now, slot, price, estimate):
    points=[dict(time=ISO(slot),value=.08),dict(time=ISO(slot+300),value=.03)]
    points.extend(dict(time=ISO(slot+300+n*1800),value=.03) for n in range(1,61))
    return row(now,price,'$/kWh',start_time=ISO(slot),end_time=ISO(slot+300),
               estimate=estimate,data_source='polling',forecast=points)


def rollover(app, now, slot, *, confirmed=False, alarm='No Alarm'):
    changes=[('pv',row(now,2000,'W')),('load',row(now,400,'W')),
             ('soc',row(now,70,'%')),('alarms',row(now,alarm))]
    changes.extend((role,price_row(now,slot,price,not confirmed))
                   for role,price in (('buy',.30),('fit',.08)))
    # Isolate the provider/executor path from accelerated recorder cadence:
    # install genuine raw role rows, then call the real independent heartbeat
    # and real controller tick against the real fake gateway.
    app.peer.t=now
    for key,value0 in changes:
        app.peer.states[app.source.ids[key]]=value0
        app.source.cache[key]=value0
    app.ctrl.heartbeat_check()
    app.ctrl.tick()


class FailWrites:
    def __init__(self,device): self.device=device
    def read(self,key): return self.device.read(key)
    def write(self,key,value): raise OSError('injected SAFE write failure')


class AmberRolloverWait(unittest.TestCase):
    def test_pending_classifier_rejects_stale_misaligned_and_contradictory_legs(self):
        slot=BASE//300*300+300; now=slot+10
        def leg(at,value,*,estimate,start=slot,end=None):
            return row(at,value,'$/kWh',start_time=ISO(start),end_time=ISO(end or slot+300),
                       estimate=estimate,data_source='polling',forecast=[])
        buy=leg(now,.30,estimate=True);fit=leg(now,.08,estimate=False)
        pending=pending_pair(now,buy,fit)
        self.assertIsNotNone(pending)
        self.assertFalse(pending.confirmed);self.assertFalse(pending.fault)
        self.assertIsNone(pending_pair(now,leg(now-421,.30,estimate=True),fit))
        self.assertIsNone(pending_pair(now,buy,leg(now,.31,estimate=True)))
        self.assertIsNone(pending_pair(now,leg(now,.30,estimate=True,start=slot-300),fit))

    def start_sell(self):
        endpoint,app=active_runtime()
        app.safety_heartbeat.stop()
        self.addCleanup(lambda:None if app.closed else app.stop())
        self.assertTrue(app.ctrl.armed)
        self.assertEqual(app.ctrl.dev.read('mode'),'sell')
        return app,BASE//300*300+300

    def assert_verified_safe_and_armed(self,app):
        self.assertTrue(app.ctrl.armed)
        self.assertFalse(app.ctrl.safety_pending)
        self.assertEqual(app.ctrl.dev.read('mode'),'self')
        self.assertEqual(app.ctrl.dev.read('export'),0.0)
        self.assertEqual(app.ctrl.last_intended_target.mode,'self')

    def test_estimated_rollover_safe_retains_arm_then_confirmed_pair_rechecks(self):
        app,slot=self.start_sell()
        rollover(app,slot,slot,confirmed=False)
        self.assert_verified_safe_and_armed(app)
        rollover(app,slot+22,slot,confirmed=True)
        self.assertTrue(app.ctrl.armed)
        self.assertFalse(app.ctrl.safety_pending)
        self.assertIsNotNone(app.ctrl.authorization)
        self.assertEqual(app.ctrl.authorization.price_slot,slot)
        self.assertEqual(app.ctrl.last_intended_target.mode,app.ctrl.dev.read('mode'))
        self.assertEqual(app.ctrl.last_intended_target.export,app.ctrl.dev.read('export'))

    def test_unconfirmed_pair_stays_safe_without_repeated_rearm_or_trade(self):
        app,slot=self.start_sell()
        rollover(app,slot,slot,confirmed=False)
        self.assert_verified_safe_and_armed(app)
        writes=len(app.ctrl.dev.log)
        rollover(app,slot+10,slot,confirmed=False)
        self.assert_verified_safe_and_armed(app)
        self.assertEqual(len(app.ctrl.dev.log),writes)

    def test_explicit_disarm_during_wait_is_never_rearmed_by_confirmation(self):
        app,slot=self.start_sell()
        rollover(app,slot,slot,confirmed=False)
        self.assert_verified_safe_and_armed(app)
        app.ctrl.release()
        self.assertFalse(app.ctrl.armed)
        rollover(app,slot+22,slot,confirmed=True)
        self.assertFalse(app.ctrl.armed)
        self.assertEqual(app.ctrl.dev.read('mode'),'self')
        self.assertEqual(app.ctrl.dev.read('export'),0.0)

    def test_fault_during_wait_revokes_and_confirmation_does_not_rearm(self):
        app,slot=self.start_sell()
        rollover(app,slot,slot,confirmed=False,alarm='Alarm')
        self.assertFalse(app.ctrl.armed)
        self.assertFalse(app.ctrl.safety_pending)
        rollover(app,slot+22,slot,confirmed=True,alarm='No Alarm')
        self.assertFalse(app.ctrl.armed)
        self.assertEqual(app.ctrl.dev.read('mode'),'self')
        self.assertEqual(app.ctrl.dev.read('export'),0.0)

    def test_failed_safe_remains_pending_and_confirmation_cannot_trade(self):
        app,slot=self.start_sell()
        real=app.ctrl.dev
        app.ctrl.dev=FailWrites(real)
        rollover(app,slot,slot,confirmed=False)
        self.assertFalse(app.ctrl.armed)
        self.assertTrue(app.ctrl.safety_pending)
        app.ctrl.dev=real
        rollover(app,slot+22,slot,confirmed=True)
        self.assertFalse(app.ctrl.armed)
        self.assertFalse(app.ctrl.safety_pending)
        self.assertEqual(real.read('mode'),'self')
        self.assertEqual(real.read('export'),0.0)


if __name__=='__main__': unittest.main()
