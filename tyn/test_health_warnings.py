import sqlite3
import unittest
from notifications import HealthWarnings,Notifier
from native import fixture,synthetic_dispatch_settings
from runtime import stamp
from test_native_qualification import install_initial_states,synthetic_snapshot
from dataclasses import replace
from runtime_types import SAFE

class Device:
    def __init__(self):self.sent=[]
    def notify(self,service,title,message,target_kind='entity'):self.sent.append((service,title,message))

class HealthWarningTests(unittest.TestCase):
    def test_warning_deduplicates_and_clears_on_recovery(self):
        db=sqlite3.connect(':memory:')
        device=Device();notifier=Notifier(db,device,'notify.operator',True)
        monitor=HealthWarnings(db,notifier)
        self.assertEqual(len(monitor.update({'command_failure':True},100)),1)
        self.assertEqual(monitor.update({'command_failure':True},115),())
        self.assertEqual(len(device.sent),1)
        recovered=monitor.update({'command_failure':False},130)
        self.assertEqual(recovered[0]['kind'],'health_recovery')
        self.assertEqual(len(device.sent),2)
        self.assertIn('recovered',device.sent[-1][1].lower())
    def test_sustained_condition_waits_and_clears_on_recovery(self):
        db=sqlite3.connect(':memory:')
        monitor=HealthWarnings(db)
        self.assertEqual(monitor.update({'forced_dispatch_during_authority_failure':False},0),())
        delay={'forced_dispatch_during_authority_failure':60}
        self.assertEqual(monitor.update({'forced_dispatch_during_authority_failure':True},10,delay),())
        self.assertEqual(monitor.update({'forced_dispatch_during_authority_failure':True},40,delay),())
        events=monitor.update({'forced_dispatch_during_authority_failure':True},70,delay)
        self.assertEqual(events[0]['kind'],'health_warning')
        self.assertEqual(monitor.update({'forced_dispatch_during_authority_failure':False},80,delay)[0]['kind'],'health_recovery')

    def test_runtime_tracks_only_new_completed_executor_vova_slots_and_recovers(self):
        base=int(stamp('2026-12-04T12:00:00+11:00'))
        endpoint,app=fixture(base,dispatch=synthetic_dispatch_settings(),synthetic_history=True)
        def cleanup():
            if not app.closed:
                app.ctrl.armed=False;app.arm_requested=False;app.stop()
        self.addCleanup(cleanup)
        install_initial_states(endpoint,app)
        app.control_enabled=True
        app.connect(reconcile_safe=False)
        app.health_warnings=HealthWarnings(app.j.db)
        app.arm_requested=True
        app.ctrl.armed=True
        plant=app.source.observe()
        slot=int(base//300)*300
        app.ctrl.resolve(plant,base,slot,dispatch_override=app.dispatch,record=True)
        record=app.ctrl.last_decision_snapshot()
        self.assertEqual(app.ctrl.timing['va_resolve']['status'],'vova_complete')
        self.assertEqual(record['va']['status'],'complete')
        self.assertFalse(record['read_only'])
        app.source.observe=lambda:plant
        app._update_health_warnings(base)
        self.assertEqual(app.health_warnings.last_vova_complete()[0],slot)
        # Re-checking the same completed decision cannot refresh its timestamp.
        app._update_health_warnings(base+30)
        self.assertEqual(app.health_warnings.last_vova_complete()[1],base)
        app.ctrl.last_decision_record=None
        # Two ordinary price rollovers pass without a confirmed pair. SAFE
        # briefly clears executor armed state, but retained operator intent
        # keeps the no-cycle clock alive and must not trigger authority spam.
        app.ctrl.armed=False;app.ctrl.reason='SAFE_VERIFIED';app.ctrl._readback_values={'mode':'self'}
        for current in (base+315,base+615):
            current_slot=int(current//300)*300
            waiting=replace(plant,observed=current,soc_lease_until=current+120,
                signal=replace(plant.signal,slot=current_slot,confirmed=False,
                               issued=None,fault=False))
            app.source.observe=lambda waiting=waiting:waiting
            app.peer.t=current
            app._update_health_warnings(current)
        active=app.j.db.execute("SELECT active FROM health_warning_state WHERE category='vo_va_not_completed'").fetchone()
        self.assertEqual(active,(1,))
        authority=app.j.db.execute("SELECT active FROM health_warning_state WHERE category='arm_or_authority_loss'").fetchone()
        self.assertEqual(authority,(0,))
        # A confirmed pair alone, and another temporary SAFE state, do not
        # clear an active warning. Recovery requires an executor completion.
        next_t=base+915;next_slot=int(next_t//300)*300
        next_plant=replace(plant,observed=next_t,soc_lease_until=next_t+120,
            signal=replace(plant.signal,slot=next_slot,issued=next_slot+1,confirmed=True,fault=False))
        app.source.observe=lambda:next_plant;app.peer.t=next_t;app.ctrl.reason='SAFE_VERIFIED'
        app._update_health_warnings(next_t)
        active=app.j.db.execute("SELECT active FROM health_warning_state WHERE category='vo_va_not_completed'").fetchone()
        self.assertEqual(active,(1,))
        app.ctrl.forecast.snapshot=lambda s:synthetic_snapshot(s,next_plant)
        app.ctrl.resolve(next_plant,next_t,next_slot,dispatch_override=app.dispatch,record=True)
        app._update_health_warnings(next_t)
        active=app.j.db.execute("SELECT active FROM health_warning_state WHERE category='vo_va_not_completed'").fetchone()
        self.assertEqual(active,(0,))
        # Explicit disarm resets the grace clock; rearm starts a fresh interval.
        app.arm_requested=False
        app._update_health_warnings(next_t+15)
        self.assertIsNone(app._health_armed_since)
        app.arm_requested=True
        app._update_health_warnings(next_t+30)
        self.assertEqual(app._health_armed_since,next_t+30)
        active=app.j.db.execute("SELECT active FROM health_warning_state WHERE category='vo_va_not_completed'").fetchone()
        self.assertEqual(active,(0,))
        app.ctrl.armed=False
        app.ctrl.last_intended_target=SAFE
        app.ctrl.last_dispatch_error='RuntimeError: injected prior command failure'
        app._update_health_warnings(next_t+1)
        active=app.j.db.execute("SELECT active FROM health_warning_state WHERE category='command_readback_safe_or_release_failure'").fetchone()
        self.assertEqual(active,(-1,))  # transient SAFE/readback reconciliation is debounced
        app._update_health_warnings(next_t+31)
        active=app.j.db.execute("SELECT active FROM health_warning_state WHERE category='command_readback_safe_or_release_failure'").fetchone()
        self.assertEqual(active,(1,))
        app.ctrl.tick()  # actual SAFE readback is the recovery evidence
        self.assertIsNone(app.ctrl.last_dispatch_error)
        app._update_health_warnings(next_t+2)
        active=app.j.db.execute("SELECT active FROM health_warning_state WHERE category='command_readback_safe_or_release_failure'").fetchone()
        self.assertEqual(active,(0,))

    def test_forced_dispatch_uses_readback_and_real_recovery_conditions(self):
        base=int(stamp('2026-12-04T12:00:00+11:00'))
        endpoint,app=fixture(base,dispatch=synthetic_dispatch_settings(),synthetic_history=True)
        def cleanup():
            if not app.closed:
                app.ctrl.armed=False;app.arm_requested=False;app.stop()
        self.addCleanup(cleanup)
        install_initial_states(endpoint,app);app.control_enabled=True
        app.connect(reconcile_safe=False)
        app.health_warnings=HealthWarnings(app.j.db)
        app.online=True
        app.ctrl.armed=False
        app.ctrl.writer_owned=False
        app.d['manual_mode']='standby'
        app.ctrl._readback_values={'mode':'self'}
        app.ctrl._readback_at=base
        app._update_health_warnings(base)
        row=app.j.db.execute("SELECT active FROM health_warning_state WHERE category='forced_dispatch_during_authority_failure'").fetchone()
        self.assertEqual(row,(0,))
        # An actually observed automatic buy profile is still forced while
        # writer authority is lost, even though the app is no longer armed.
        app.ctrl._readback_values={'mode':'buy'}
        app._update_health_warnings(base+60)
        row=app.j.db.execute("SELECT active FROM health_warning_state WHERE category='forced_dispatch_during_authority_failure'").fetchone()
        self.assertEqual(row,(-1,))
        app._update_health_warnings(base+120)
        row=app.j.db.execute("SELECT active FROM health_warning_state WHERE category='forced_dispatch_during_authority_failure'").fetchone()
        self.assertEqual(row,(1,))
        # A reserve recovery reason alone is not an outstanding recovery; the
        # durable reserve latch must still be set.
        app.ctrl.reason='reserve recovery'
        app.ctrl.last_intended_target=None
        app.j.latch(False)
        app._update_health_warnings(base+135)
        row=app.j.db.execute("SELECT active FROM health_warning_state WHERE category='reserve_recovery_outstanding'").fetchone()
        self.assertEqual(row,(0,))
        app.ctrl.last_intended_target=SAFE
        app.j.latch(True)
        app._update_health_warnings(base+150)
        row=app.j.db.execute("SELECT active FROM health_warning_state WHERE category='reserve_recovery_outstanding'").fetchone()
        self.assertEqual(row,(1,))

if __name__=='__main__':unittest.main()
