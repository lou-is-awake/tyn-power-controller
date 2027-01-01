"""Regression coverage for write-on-change and preserved recorder corrections."""
import json,sqlite3,tempfile,unittest

from native import fixture
from runtime import stamp,frames,row,iso
from runtime_types import Journal
from notifications import HealthWarnings
from dashboard import NativeDashboardRuntime
from test_native_qualification import install_initial_states

T=int(stamp('2026-12-04T12:00:00+11:00'))

class DatabaseWriteTightening(unittest.TestCase):
    def test_journal_does_not_rewrite_identical_durable_state(self):
        j=Journal(':memory:')
        self.addCleanup(j.db.close)
        before=j.db.total_changes
        j.latch(0)
        j.mark(0,'idle')
        self.assertEqual(j.db.total_changes,before)
        j.mark(1,'dispatch')
        changed=j.db.total_changes
        self.assertEqual(changed,before+1)
        j.mark(1,'dispatch')
        self.assertEqual(j.db.total_changes,changed)
        j.latch(1)
        changed=j.db.total_changes
        j.latch(1)
        self.assertEqual(j.db.total_changes,changed)

    def test_local_snapshot_save_skips_only_byte_identical_state(self):
        _,app=fixture(T)
        self.addCleanup(app.stop)
        local=app.local
        local.save()  # normalizes the persisted EV session representation
        before=app.j.db.total_changes
        local.save()
        self.assertEqual(app.j.db.total_changes,before)
        local.d['write_change_test']=True
        local.save()
        changed=app.j.db.total_changes
        self.assertEqual(changed,before+1)
        local.save()
        self.assertEqual(app.j.db.total_changes,changed)

    def test_native_telemetry_same_timestamp_is_noop_but_correction_updates(self):
        _,app=fixture(T)
        self.addCleanup(app.stop)
        app.peer.gap(T)
        before=app.j.db.total_changes
        app.peer.gap(T)
        self.assertEqual(app.j.db.total_changes,before)
        existing=app.j.db.execute('SELECT home,ac,pv,soc,ev FROM telemetry WHERE t=?',(T,)).fetchone()
        self.assertEqual(existing,(None,None,None,None,None))
        # A corrected observation at the same wake timestamp must replace the
        # earlier gap/empty row, not be lost to the write-on-change guard.
        values={'load':1234.,'ac':0.4,'pv':2100.,'soc':70.,'battery_power':0.}
        quality={k:{'value':v,'status':'fresh','dispatch_fresh':True,'source_time':T}
                 for k,v in values.items()}
        app.source.telemetry_status=lambda:quality
        before=app.j.db.total_changes
        app.peer.record(app)
        self.assertGreater(app.j.db.total_changes,before)
        corrected=app.j.db.execute('SELECT home,ac,pv,soc,ev FROM telemetry WHERE t=?',(T,)).fetchone()
        self.assertAlmostEqual(corrected[0],1.234)
        self.assertNotEqual(corrected,existing)
        self.assertEqual(app.j.db.execute('SELECT home,ac,pv,soc,ev FROM telemetry_quality WHERE t=?',(T,)).fetchone(),(1,1,1,1,0))

    def test_native_chart_writes_skip_exact_duplicates_and_keep_corrections(self):
        _,app=fixture(T)
        self.addCleanup(app.stop)
        app.source.cache.update(frames(T))
        app.source.cache['api']=row(T,'OK')
        observations={k:{'value':v,'status':'fresh','dispatch_fresh':True,'source_time':iso(T)}
                      for k,v in {'pv':1000.,'load':1200.,'ac':0.4,'soc':70.,'battery_power':-200.}.items()}
        app.source.telemetry_status=lambda:observations
        app.peer.record(app)
        before=app.j.db.total_changes
        app.peer.record(app)
        self.assertEqual(app.j.db.total_changes,before)
        price=app.j.db.execute('SELECT buy,fit,source_at FROM chart_prices WHERE slot=?',(float(T),)).fetchone()
        self.assertEqual(price,(0.3,0.08,float(T)))
        app.source.cache['fit']=row(T,.1,'$/kWh',start_time=iso(T),end_time=iso(T+300),estimate=False,data_source='polling')
        observations['pv']['value']=1100.
        before=app.j.db.total_changes
        app.peer.record(app)
        self.assertGreater(app.j.db.total_changes,before)
        price=app.j.db.execute('SELECT buy,fit,source_at FROM chart_prices WHERE slot=?',(float(T),)).fetchone()
        self.assertEqual(price,(0.3,0.1,float(T)))
        self.assertEqual(app.j.db.execute("SELECT value FROM chart_samples WHERE role='pv' AND source_at=?",(float(T),)).fetchone()[0],1000.)
        before=app.j.db.total_changes
        app.peer.record(app)
        self.assertEqual(app.j.db.total_changes,before)
        app.peer.t=T+1
        app.source.cache['fit']=row(T+1,.1,'$/kWh',start_time=iso(T),end_time=iso(T+300),estimate=False,data_source='polling')
        app.peer.record(app)
        self.assertEqual(app.j.db.execute('SELECT buy,fit,source_at FROM chart_prices WHERE slot=?',(float(T),)).fetchone(),(0.3,0.1,float(T+1)))
        before=app.j.db.total_changes
        app.peer.record(app)
        self.assertEqual(app.j.db.total_changes,before)

    def test_climate_schema_is_created_at_local_startup(self):
        _,app=fixture(T)
        self.addCleanup(app.stop)
        statements=[]
        app.j.db.set_trace_callback(statements.append)
        app.local.sensors({})
        app.local.sensors({})
        app.j.db.set_trace_callback(None)
        self.assertFalse(any('CREATE TABLE IF NOT EXISTS climate' in sql for sql in statements))
        self.assertEqual(app.j.db.execute('SELECT COUNT(*) FROM climate').fetchone()[0],1)

    def test_inactive_warning_state_keeps_transition_time_without_rewrites(self):
        j=Journal(':memory:')
        self.addCleanup(j.db.close)
        health=HealthWarnings(j.db)
        health.update({'sample':False},100.)
        initial=j.db.execute('SELECT active,since FROM health_warning_state WHERE category="sample"').fetchone()
        self.assertEqual(initial,(0,100.))
        before=j.db.total_changes
        health.update({'sample':False},115.)
        self.assertEqual(j.db.total_changes,before)
        self.assertEqual(j.db.execute('SELECT active,since FROM health_warning_state WHERE category="sample"').fetchone(),initial)

    def test_climate_prune_retries_after_observation_rollback(self):
        endpoint,app=fixture(T,synthetic_history=True)
        self.addCleanup(app.stop)
        install_initial_states(endpoint,app)
        app.connect(reconcile_safe=False)
        db=app.j.db
        old=T-3*86400
        db.execute('INSERT INTO climate VALUES(?,?,?,?)',(old,15,60,20))
        db.commit()
        app.local.climate_pruned_hour=None
        original=app.peer.elevated_buckets
        def fail_once():
            app.peer.elevated_buckets=original
            raise sqlite3.OperationalError('rollback after climate pruning')
        app.peer.elevated_buckets=fail_once
        app.peer.t=T+15
        app.wake({})
        self.assertIsNone(app.local.climate_pruned_hour)
        self.assertEqual(db.execute('SELECT count(*) FROM climate WHERE t=?',(old,)).fetchone()[0],1)
        app.peer.t=T+30
        app.wake({})
        self.assertEqual(db.execute('SELECT count(*) FROM climate WHERE t=?',(old,)).fetchone()[0],0)
        self.assertEqual(app.local.climate_pruned_hour,T//3600)

    def test_settings_plan_and_ac_snapshot_survive_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=tmp+'/state.sqlite'
            endpoint,app=fixture(T,path,synthetic_history=True)
            install_initial_states(endpoint,app)
            app.connect(reconcile_safe=False)
            adapter=NativeDashboardRuntime(app)
            app.control_enabled=True
            original=adapter.source.policy
            state=adapter.state()
            adapter.dispatch('backup_glide',{'enabled':not original.glide,'blocks':state['battery']['glide_payload']['blocks'],'draft_token':adapter.draft_token})
            adapter.dispatch('settings_stage',{'key':'spike_threshold','value':1.2,'draft_token':adapter.draft_token})
            adapter.dispatch('settings_stage',{'key':'negative_import_threshold','value':-.02,'draft_token':adapter.draft_token})
            adapter.dispatch('settings_apply',{'draft_token':adapter.draft_token})
            app.plan(T+3600,T+7200)
            app.ac(T,{'cool':True})
            app.local.save()
            app.j.mark(1,'dispatch pending')
            app.j.latch(1)
            expected=json.loads(app.j.db.execute('SELECT data FROM forecast_state WHERE id=1').fetchone()[0])
            before=app.j.db.total_changes
            app.local.save()
            self.assertEqual(app.j.db.total_changes,before)
            # Use a second durable read to prove journal writes committed;
            # normal stop then performs the existing SAFE/release transition.
            with sqlite3.connect(path) as check:
                self.assertEqual(check.execute('SELECT dirty,phase FROM state').fetchone(),(1,'dispatch pending'))
                self.assertEqual(check.execute('SELECT reached FROM latch').fetchone(),(1,))
            app.j.db.execute('INSERT INTO climate VALUES(?,?,?,?)',(T-3*86400,15,60,20))
            app.j.db.commit()
            app.stop()
            endpoint2,restarted=fixture(T+15,path,synthetic_history=True)
            try:
                saved=NativeDashboardRuntime(restarted)
                self.assertEqual(saved.source.policy.glide,not original.glide)
                self.assertEqual(saved.source.policy.spike,1.2)
                self.assertEqual(saved.source.policy.negative,-.02)
                self.assertEqual(restarted.local.d['plan'],expected['plan'])
                self.assertEqual(restarted.local.l['manual_cool'],True)
                self.assertEqual(restarted.local.l['manual_ac_scope'],expected['local']['manual_ac_scope'])
                install_initial_states(endpoint2,restarted)
                restarted.connect(reconcile_safe=False)
                self.assertEqual(restarted.j.db.execute('SELECT count(*) FROM climate WHERE t=?',(T-3*86400,)).fetchone()[0],0)
            finally:restarted.stop()

if __name__=='__main__':unittest.main()
