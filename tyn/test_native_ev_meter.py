import unittest
from dataclasses import replace
from native import fixture,row,iso
from runtime import stamp

T=int(stamp('2026-12-04T12:00:00+11:00'))

class NativeEVMeter(unittest.TestCase):
    def app(self,ev_meter=True):
        endpoint,app=fixture(T,ev_meter=ev_meter)
        self.addCleanup(app.stop)
        return endpoint,app
    def set_meter(self,app,t,power,energy,power_unit='kW'):
        app.peer.t=t
        app.source.cache['ev_power']=row(t,power,power_unit)
        app.source.cache['ev_energy']=row(t,energy,'kWh')
        app.peer._native_ev_observation(app,app.source.cache)
    def test_idle_ac_unchanged_reproducer_uses_meter_delta(self):
        _,app=self.app()
        self.set_meter(app,T,0,100)
        self.set_meter(app,T+15,6.0,100.0)
        self.set_meter(app,T+2400,6.0,104.0)
        self.assertAlmostEqual(app.d['energy'],4.0,places=6)
        self.assertAlmostEqual(app.source.inputs.ev_power_kw,6.0)
        self.assertFalse(app.ctrl.armed)
        self.assertEqual(app.ctrl.dev.log,[])
    def test_power_units_zero_unavailable_unchanged_and_reset(self):
        _,app=self.app()
        self.set_meter(app,T,0,10)
        self.assertFalse(app.source.inputs.ev_active)
        self.assertEqual(app.source.inputs.ev_power_kw,0)
        self.set_meter(app,T+15,6000,10,'W')
        self.set_meter(app,T+30,6000,10.25,'W')
        self.assertAlmostEqual(app.d['energy'],.25)
        # A state held unchanged is valid; cumulative meter movement is still read.
        app.peer.t=T+45
        app.source.cache['ev_power']=row(T+30,6000,'W')
        app.source.cache['ev_energy']=row(T+45,10.5,'kWh')
        app.peer._native_ev_observation(app,app.source.cache)
        self.assertAlmostEqual(app.d['energy'],.5)
        app.source.cache['ev_energy']={'state':'unavailable','attributes':{'unit_of_measurement':'kWh'}}
        app.peer._native_ev_observation(app,app.source.cache)
        self.assertIsNone(app.source.inputs.ev_meter_energy_kwh)
        self.assertIn('unavailable',app.d['ev_measurement_status'])
        self.set_meter(app,T+60,6000,1)
        self.assertTrue(app.d['meter_gap'])
        self.assertIsNone(app.d['energy'])
        self.assertEqual(app.source.inputs.ev_session_energy_start_kwh,1.0)
        self.assertEqual(app.d['ev_measurement_status'],'active partial')
    def test_deliberate_zero_closes_session_without_unavailable_confusion(self):
        _,app=self.app()
        self.set_meter(app,T,0,100)
        self.set_meter(app,T+15,6.0,100.0)
        self.set_meter(app,T+600,6.0,101.0)
        self.set_meter(app,T+615,0.0,101.0)
        self.assertFalse(app.source.inputs.ev_active)
        self.assertEqual(app.d['ev_measurement_status'],'idle')
        self.assertAlmostEqual(app.d['energy'],1.0)

    def test_zero_power_waits_for_delayed_final_cumulative_report(self):
        _,app=self.app()
        self.set_meter(app,T,0,20)
        self.set_meter(app,T+15,6.0,20)
        self.set_meter(app,T+600,6.0,21.0)
        app.peer.t=T+615
        app.source.cache['ev_power']=row(T+615,0,'kW')
        app.source.cache['ev_energy']=row(T+600,21.0,'kWh')
        app.peer._native_ev_observation(app,app.source.cache)
        self.assertEqual(app.d['ev_measurement_status'],'final energy pending')
        self.assertFalse(any(e['kind']=='stop' for e in app.d['events']))
        self.set_meter(app,T+630,0,21.4)
        stop=[e for e in app.d['events'] if e['kind']=='stop'][-1]
        self.assertAlmostEqual(stop['kwh'],1.4)
        self.assertTrue(stop['complete'])

    def test_reset_closeout_is_partial_and_never_reuses_previous_session(self):
        _,app=self.app()
        self.set_meter(app,T,0,20)
        self.set_meter(app,T+15,6,20)
        self.set_meter(app,T+600,0,21)
        self.assertTrue(app.d['events'][-1]['complete'])
        self.set_meter(app,T+615,6,21)
        self.set_meter(app,T+630,6,2)
        self.assertTrue(app.d['meter_gap'])
        self.set_meter(app,T+645,6,2.5)
        self.set_meter(app,T+660,0,2.5)
        stop=[e for e in app.d['events'] if e['kind']=='stop'][-1]
        self.assertFalse(stop['complete'])
        self.assertAlmostEqual(stop['kwh'],.5)
        self.assertAlmostEqual(app.d['energy'],.5)

    def test_active_plan_overlap_and_load_decomposition_once(self):
        _,app=self.app()
        app.source.inputs=replace(app.source.inputs,ev_plan_committed=True,
            ev_plan_start=T,ev_plan_end=T+3600,ev_plan_kw=7.0,ev_plan_expires_at=T+3600)
        self.set_meter(app,T,6.0,100)
        self.set_meter(app,T+15,6.0,100.1)
        app.source.cache['load']=row(T+15,8000,'W')
        app.source.cache['ac']=row(T+15,0,'kW')
        app.peer.record(app)
        home,ev=app.j.db.execute('SELECT home,ev FROM telemetry WHERE t=?',(T+15,)).fetchone()
        self.assertAlmostEqual(ev,6.0)
        self.assertAlmostEqual(home,2.0)
        self.assertAlmostEqual(home+ev,8.0)
        self.assertEqual(app.source.inputs.ev_plan_kw,7.0)
        self.assertFalse(app.ctrl.armed)
        self.assertEqual(app.ctrl.dev.log,[])
    def test_restart_mid_session_restores_meter_baseline(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            path=td+'/state.sqlite3'
            endpoint,app=fixture(T,path=path,ev_meter=True)
            self.addCleanup(app.stop)
            self.set_meter(app,T,6.0,100)
            self.set_meter(app,T+15,6.0,100.1)
            app.local.save()
            app.stop()
            next_endpoint,restarted=fixture(T+30,path=path,ev_meter=True)
            self.addCleanup(restarted.stop)
            next_endpoint.states[restarted.peer.ids['ev_power']]=row(T+30,6.0,'kW')
            next_endpoint.states[restarted.peer.ids['ev_energy']]=row(T+30,100.2,'kWh')
            restarted.source.cache['ev_power']=next_endpoint.states[restarted.peer.ids['ev_power']]
            restarted.source.cache['ev_energy']=next_endpoint.states[restarted.peer.ids['ev_energy']]
            restarted.peer._native_ev_observation(restarted,restarted.source.cache)
            self.assertTrue(restarted.source.inputs.ev_active)
            self.assertAlmostEqual(restarted.d['energy'],.2)
            self.assertEqual(restarted.d['native_ev']['baseline'],100)
    def test_missing_meter_preserves_planning_and_marks_live_unavailable(self):
        _,app=self.app(ev_meter=False)
        app.source.inputs=replace(app.source.inputs,ev_plan_committed=True,
            ev_plan_start=T+300,ev_plan_end=T+3900,ev_plan_kw=6.0)
        app.peer._native_ev_observation(app,app.source.cache)
        self.assertTrue(app.source.inputs.ev_plan_committed)
        self.assertFalse(app.source.inputs.ev_active)
        self.assertIn('not configured',app.d['ev_measurement_status'])

    def test_missing_meter_keeps_household_learning_and_subtracts_known_plan_once(self):
        _,app=self.app(ev_meter=False)
        app.source.cache['load']=row(T,8000,'W')
        app.source.cache['ac']=row(T,0,'kW')
        app.peer.record(app)
        home,ev,quality=app.j.db.execute('SELECT home,ev,(SELECT home FROM telemetry_quality WHERE t=telemetry.t) FROM telemetry WHERE t=?',(T,)).fetchone()
        self.assertAlmostEqual(home,8.)
        self.assertIsNone(ev)
        self.assertEqual(quality,1)
        app.source.inputs=replace(app.source.inputs,ev_plan_committed=True,
            ev_plan_start=T,ev_plan_end=T+3600,ev_plan_kw=6.0)
        app.peer.t=T+15
        app.source.cache['load']=row(T+15,8000,'W')
        app.source.cache['ac']=row(T+15,0,'kW')
        app.peer.record(app)
        home,ev=app.j.db.execute('SELECT home,ev FROM telemetry WHERE t=?',(T+15,)).fetchone()
        self.assertAlmostEqual(home,2.)
        self.assertIsNone(ev)

if __name__=='__main__':unittest.main()
