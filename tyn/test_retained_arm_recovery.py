"""SAFE-then-re-evaluate after transient input/communication failures."""
import unittest
import tempfile
import sqlite3
from pathlib import Path

from runtime import row
from runtime_types import Journal
from test_independent_safety import active_runtime
from native import fixture, synthetic_dispatch_settings
from test_native_qualification import BASE, ISO
from test_native_qualification import install_initial_states


def price_row(now, slot, price, estimate=False):
    points=[dict(time=ISO(slot),value=.08),dict(time=ISO(slot+300),value=.03)]
    points.extend(dict(time=ISO(slot+300+n*1800),value=.03) for n in range(1,61))
    return row(now,price,'$/kWh',start_time=ISO(slot),end_time=ISO(slot+300),
               estimate=estimate,data_source='polling',forecast=points)


def fresh_rows(app, now, *, remote='on', confirmed=True):
    slot=now//300*300
    return [('remote',row(now,remote)),('pv',row(now,2000,'W')),
            ('load',row(now,400,'W')),('soc',row(now,70,'%')),
            ('alarms',row(now,'No Alarm')),
            ('buy',price_row(now,slot,.30,not confirmed)),
            ('fit',price_row(now,slot,.08,not confirmed))]


class FailWrites:
    def __init__(self,device): self.device=device
    def read(self,key): return self.device.read(key)
    def write(self,key,value): raise OSError('injected SAFE write failure')


class RetainedArmRecovery(unittest.TestCase):
    def test_failed_sqlite_disarm_leaves_durable_deny_marker(self):
        with tempfile.TemporaryDirectory() as directory:
            path=directory+'/state.sqlite3'
            journal=Journal(path)
            journal.set_arm_requested(True)
            journal.db.execute('PRAGMA query_only=ON')
            with self.assertRaises(sqlite3.Error):
                journal.set_arm_requested(False)
            marker=Path(path+'.operator-disarmed')
            self.assertTrue(marker.exists())
            journal.db.close()
            recovered=Journal(path)
            self.assertFalse(recovered.arm_requested())
            # Only an explicit new ARM may clear the persisted disarm marker.
            recovered.set_arm_requested(True)
            self.assertFalse(marker.exists())
            self.assertTrue(recovered.arm_requested())
            recovered.db.close()

    def start(self):
        endpoint,app=active_runtime()
        app.safety_heartbeat.stop()
        self.addCleanup(lambda:None if app.closed else app.stop())
        self.assertTrue(app.ctrl.armed)
        self.assertTrue(app.arm_requested)
        return app

    def safe(self,app):
        self.assertFalse(app.ctrl.armed)
        self.assertFalse(app.ctrl.safety_pending)
        self.assertEqual(app.ctrl.dev.read('mode'),'self')
        self.assertEqual(app.ctrl.dev.read('export'),0.0)

    def advance(self,app,t,rows):
        app.peer.t=t-1
        app.next=t
        app.step(t,rows)

    def test_brief_remote_telemetry_loss_safe_then_freshly_re_evaluates(self):
        app=self.start();t=BASE+120
        self.advance(app,t,[('remote',row(t,'unavailable'))])
        self.safe(app)
        self.assertTrue(app.arm_requested)
        self.assertIsNone(app.ctrl.authorization)
        gen=app.ctrl.generation
        t+=6
        self.advance(app,t,fresh_rows(app,t))
        self.assertTrue(app.ctrl.armed)
        self.assertTrue(app.arm_requested)
        self.assertFalse(app.ctrl.safety_pending)
        self.assertGreater(app.ctrl.generation,gen)
        self.assertIsNotNone(app.ctrl.authorization)
        self.assertEqual(app.ctrl.authorization.price_slot,t//300*300)
        self.assertEqual(app.ctrl.last_intended_target.mode,app.ctrl.dev.read('mode'))

    def test_sustained_outage_coalesces_without_repeated_safe_writes_or_economics(self):
        app=self.start();t=BASE+120
        self.advance(app,t,[('remote',row(t,'unavailable'))]);self.safe(app)
        writes=len(app.ctrl.dev.log);gen=app.ctrl.generation
        for offset in (15,30,45):
            now=t+offset
            self.advance(app,now,[('remote',row(now,'unavailable')),
                                  ('pv',row(now,2000,'W')),('load',row(now,400,'W')),
                                  ('soc',row(now,70,'%'))])
            self.safe(app)
        self.assertTrue(app.arm_requested)
        self.assertEqual(len(app.ctrl.dev.log),writes)
        self.assertEqual(app.ctrl.generation,gen)
        self.assertIsNone(app.ctrl.authorization)
        now=t+60
        self.advance(app,now,fresh_rows(app,now))
        self.assertTrue(app.ctrl.armed)
        self.assertIsNotNone(app.ctrl.authorization)

    def test_estimated_price_after_restore_stays_safe_until_confirmed_pair(self):
        app=self.start();t=BASE+120
        self.advance(app,t,[('remote',row(t,'unavailable'))]);self.safe(app)
        t+=6
        self.advance(app,t,fresh_rows(app,t,confirmed=False));self.safe(app)
        self.assertTrue(app.arm_requested)
        self.assertIsNone(app.ctrl.authorization)
        # Repeated same pending pair is inert; confirmed pair gets a fresh pass.
        writes=len(app.ctrl.dev.log);gen=app.ctrl.generation
        self.advance(app,t+5,fresh_rows(app,t+5,confirmed=False));self.safe(app)
        self.assertEqual(len(app.ctrl.dev.log),writes)
        self.assertEqual(app.ctrl.generation,gen)
        self.advance(app,t+22,fresh_rows(app,t+22,confirmed=True))
        self.assertTrue(app.ctrl.armed)
        self.assertIsNotNone(app.ctrl.authorization)

    def test_explicit_disarm_during_outage_is_not_restored(self):
        app=self.start();t=BASE+120
        self.advance(app,t,[('remote',row(t,'unavailable'))]);self.safe(app)
        app.ctrl.release()
        self.assertFalse(app.arm_requested)
        t+=6
        self.advance(app,t,fresh_rows(app,t))
        self.safe(app)
        self.assertFalse(app.arm_requested)

    def test_failed_safe_and_lost_writer_never_auto_rearm(self):
        app=self.start();t=BASE+120;device=app.ctrl.dev
        app.ctrl.dev=FailWrites(device)
        self.advance(app,t,[('remote',row(t,'unavailable'))])
        self.assertTrue(app.ctrl.safety_pending)
        self.assertTrue(app.arm_requested)
        app.ctrl.dev=device
        # A failed/unverified SAFE cannot be used to recover authority.
        t+=6
        self.advance(app,t,fresh_rows(app,t))
        self.assertFalse(app.ctrl.armed)
        self.assertFalse(app.ctrl.safety_pending)
        # Once SAFE is verified, a separate actual writer-ownership loss clears
        # the remembered operator request; restoration alone cannot re-arm.
        app.ctrl.writer_owned=False
        t+=6
        self.advance(app,t,fresh_rows(app,t))
        self.assertFalse(app.ctrl.armed)
        self.assertFalse(app.arm_requested)
        app.ctrl.writer_owned=True
        t+=6
        self.advance(app,t,fresh_rows(app,t))
        self.safe(app)
        self.assertFalse(app.arm_requested)

    def test_disconnect_keeps_durable_request_but_clears_process_authority(self):
        app=self.start()
        app.disconnect()
        self.assertTrue(app.arm_requested)
        app.connect()
        self.assertTrue(app.ctrl.armed)
        self.assertTrue(app.arm_requested)
        self.assertIsNotNone(app.ctrl.authorization)

    def test_manual_profile_survives_missing_price_pair_and_rollovers_until_expiry(self):
        app=self.start()
        until=app.manual_dispatch('export_pv')
        self.assertEqual(app.ctrl.dev.read('mode'),'sell')
        self.assertEqual(app.ctrl.dev.read('export'),10.0)
        app.source.cache['buy']={};app.source.cache['fit']={}
        # Cross two ordinary price slots with no accepted pair. The explicit
        # manual choice remains active and doesn't enter the Vo/Va planner.
        app.peer.t=until-1
        for key,value,unit in (('remote','on',None),('grid','On Grid',None),
                               ('running','Normal',None),('alarms','No Alarm',None),
                               ('soc',70,'%')):
            fresh=row(until-1,value,unit) if unit else row(until-1,value)
            app.source.cache[key]=fresh
            app.peer.states[app.source.ids[key]]=fresh
        writes=len(app.ctrl.dev.log)
        app.ctrl.tick();self.assertTrue(app.ctrl.heartbeat_check())
        self.assertEqual(app.ctrl.dev.read('mode'),'sell')
        self.assertEqual(len(app.ctrl.dev.log),writes)
        self.assertTrue(app.arm_requested)
        # Its own ten minute deadline still applies and returns the device to
        # verified SAFE without changing operator ARM intent.
        app.peer.t=until
        app.ctrl.heartbeat_check()
        self.assertEqual(app.ctrl.dev.read('mode'),'self')
        self.assertIsNone(app.ctrl.manual_authority)
        self.assertTrue(app.arm_requested)

    def test_verified_disarm_releases_writer_and_heartbeat_never_reasserts_safe(self):
        app=self.start()
        app.manual_dispatch('export_pv')
        app.ctrl.release()
        self.assertTrue(app.ctrl.released)
        self.assertFalse(app.arm_requested)
        writes=len(app.ctrl.dev.log)
        # Model an operator changing the inverter after TYN's final verified
        # SAFE. Heartbeat, executor wake and shutdown must leave it untouched.
        app.ctrl.dev.values['mode']='sell';app.ctrl.dev.values['export']=4.0
        self.assertTrue(app.ctrl.heartbeat_check())
        app.ctrl.tick()
        app.wake({})
        self.assertEqual(len(app.ctrl.dev.log),writes)
        self.assertEqual(app.ctrl.dev.read('mode'),'sell')
        app.stop()
        self.assertEqual(len(app.ctrl.dev.log),writes)

    def test_verified_disarm_receipt_survives_restart_without_safe_replay(self):
        with tempfile.TemporaryDirectory() as td:
            path=td+'/state.sqlite3'
            endpoint,app=fixture(BASE,path,dispatch=synthetic_dispatch_settings(),synthetic_history=True)
            install_initial_states(endpoint,app);app.connect();app.ctrl.arm()
            app.safe(operator_release=True)
            self.assertTrue(app.release_complete)
            app.stop()
            endpoint,restarted=fixture(BASE+1,path,dispatch=synthetic_dispatch_settings(),synthetic_history=True)
            install_initial_states(endpoint,restarted)
            restarted.ctrl.dev.values['mode']='sell'
            restarted.ctrl.dev.values['export']=3.0
            self.addCleanup(lambda:None if restarted.closed else restarted.stop())
            restarted.connect()
            self.assertTrue(restarted.release_complete)
            self.assertTrue(restarted.ctrl.released)
            self.assertEqual(restarted.ctrl.dev.log,[])
            self.assertEqual(restarted.ctrl.dev.read('mode'),'sell')
            restarted.stop()
            self.assertEqual(restarted.ctrl.dev.log,[])

    def test_failed_disarm_safe_retries_until_verified_then_releases_writer(self):
        app=self.start();device=app.ctrl.dev
        app.manual_dispatch('export_pv')
        app.ctrl.dev=FailWrites(device)
        app.ctrl.release()
        self.assertFalse(app.arm_requested)
        self.assertTrue(app.ctrl.release_pending)
        self.assertTrue(app.ctrl.safety_pending)
        app.ctrl.dev=device
        self.assertTrue(app.ctrl.heartbeat_check())
        self.assertTrue(app.ctrl.released)
        self.assertFalse(app.ctrl.release_pending)
        self.assertEqual(device.read('mode'),'self')
        writes=len(device.log)
        device.values['mode']='sell';device.values['export']=2.0
        app.ctrl.heartbeat_check();app.ctrl.tick();app.wake({})
        self.assertEqual(len(device.log),writes)
        self.assertEqual(device.read('mode'),'sell')

    def test_durable_disarm_first_start_and_invalid_start_remain_disarmed(self):
        with tempfile.TemporaryDirectory() as td:
            path=td+'/state.sqlite3'
            endpoint,app=fixture(BASE,path,dispatch=synthetic_dispatch_settings(),synthetic_history=True)
            install_initial_states(endpoint,app)
            app.connect()
            self.assertFalse(app.arm_requested)
            self.assertFalse(app.ctrl.armed)
            app.stop()
            endpoint,app=fixture(BASE+1,path,dispatch=synthetic_dispatch_settings(),synthetic_history=True)
            install_initial_states(endpoint,app)
            app.connect()
            self.assertFalse(app.arm_requested)
            self.assertFalse(app.ctrl.armed)
            app.stop()

            # A durable ARM is restored only as a request. SAFE runs first;
            # invalid current market data leaves it disarmed and unauthorised.
            endpoint,app=fixture(BASE+2,path,dispatch=synthetic_dispatch_settings(),synthetic_history=True)
            install_initial_states(endpoint,app)
            app.connect()
            app.ctrl.arm()
            self.assertTrue(app.j.arm_requested())
            app.stop()
            endpoint,app=fixture(BASE+3,path,dispatch=synthetic_dispatch_settings(),synthetic_history=True)
            install_initial_states(endpoint,app)
            slot=(BASE+3)//300*300
            app.peer.states['sensor.buy']=price_row(BASE+3,slot,.30,True)
            app.peer.states['sensor.fit']=price_row(BASE+3,slot,.08,True)
            app.connect()
            self.assertTrue(app.arm_requested)
            self.assertFalse(app.ctrl.armed)
            self.assertIsNone(app.ctrl.authorization)
            self.assertEqual(app.ctrl.dev.read('mode'),'self')
            self.assertEqual(app.ctrl.dev.read('export'),0.0)
            app.ctrl.release()
            self.assertFalse(app.j.arm_requested())
            app.stop()


if __name__=='__main__': unittest.main()
