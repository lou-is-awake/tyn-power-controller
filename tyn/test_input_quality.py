"""Input-role degradation tests for the native host/ingest/dashboard path."""
from datetime import datetime,timezone
from unittest import TestCase
from native import fixture,synthetic_dispatch_settings
from runtime import eid,iso
from test_native_qualification import install_initial_states,BASE
from dashboard import NativeDashboardRuntime

def timed(row,t):
    x=dict(row);x['last_updated']=iso(t);x['last_reported']=iso(t);return x

class InputQuality(TestCase):
    def setup_app(self):
        endpoint,app=fixture(BASE,dispatch=synthetic_dispatch_settings(),synthetic_history=True)
        install_initial_states(endpoint,app)
        self.addCleanup(lambda:None if app.closed else app.stop())
        return endpoint,app

    def test_pv_load_ac_degrade_only_their_adjustors(self):
        endpoint,app=self.setup_app()
        states=app.peer.states
        for role,age in (('pv',270),('load',400),('ac',1020)):
            key=eid(role);states[key]=timed(states[key],BASE-age)
        app.connect(reconcile_safe=False)
        plant=app.source.observe()
        self.assertTrue(plant.ready)
        self.assertEqual(plant.soc,.70)
        self.assertEqual(plant.grid,'on')
        snap=app.source.snapshot(int(BASE//300)*300)
        self.assertIsNotNone(snap)
        self.assertIsNone(snap['measurements']['pv_dc_kw'])
        self.assertIsNone(snap['measurements']['load_ac_kw'])
        self.assertGreater(snap['slots'][0]['pv_dc_kw'],0.)
        ui=NativeDashboardRuntime(app).state()
        self.assertEqual(ui['battery']['soc_percent'],70.)
        self.assertEqual(ui['grid']['state'],'On Grid')
        self.assertEqual(ui['telemetry']['pv']['status'],'stale')
        self.assertGreaterEqual(ui['telemetry']['ac']['age_seconds'],1020)
        self.assertEqual(ui['plant']['state'],'Inputs healthy / on-grid')

    def test_stale_soc_remains_visible_but_blocks_snapshot_and_collects_other_roles(self):
        endpoint,app=self.setup_app()
        states=app.peer.states
        key=eid('soc');states[key]=timed(states[key],BASE-277)
        app.connect(reconcile_safe=False)
        self.assertFalse(app.source.observe().ready)
        self.assertIsNone(app.source.snapshot(int(BASE//300)*300))
        ui=NativeDashboardRuntime(app).state()
        self.assertEqual(ui['battery']['soc_percent'],70.)
        self.assertEqual(ui['telemetry']['soc']['status'],'stale')
        self.assertEqual(ui['grid']['state'],'On Grid')
        # A stale SOC blocks live decision eligibility, but a valid held state
        # remains in Recorder-equivalent history for offline model aggregates.
        q=app.j.db.execute('SELECT home,ac,pv,soc,ev FROM telemetry_quality WHERE t=?',(BASE,)).fetchone()
        self.assertEqual(q,(1,1,1,1,0))
        self.assertNotIn('sample',app.errors)

    def test_stale_valid_pv_and_soc_remain_in_model_history_but_not_dispatch(self):
        endpoint,app=self.setup_app()
        for role in ('pv','soc'):
            key=eid(role)
            app.peer.states[key]=timed(app.peer.states[key],BASE-180)
        app.connect(reconcile_safe=False)
        quality=app.source.telemetry_status()
        self.assertFalse(quality['pv']['dispatch_fresh'])
        self.assertFalse(quality['soc']['dispatch_fresh'])
        self.assertFalse(app.source.observe().ready)
        row0=app.j.db.execute('SELECT pv,soc FROM telemetry WHERE t=?',(BASE,)).fetchone()
        q=app.j.db.execute('SELECT pv,soc FROM telemetry_quality WHERE t=?',(BASE,)).fetchone()
        self.assertEqual(q,(1,1))
        self.assertIsNotNone(row0[0]);self.assertIsNotNone(row0[1])

    def test_invalid_pv_is_not_relabelled_as_zero_or_used_as_measurement(self):
        endpoint,app=self.setup_app()
        key=eid('pv');bad=dict(app.peer.states[key]);bad['state']='unknown'
        app.peer.states[key]=bad
        app.connect(reconcile_safe=False)
        self.assertTrue(app.source.observe().ready)
        snap=app.source.snapshot(int(BASE//300)*300)
        self.assertIsNotNone(snap)
        self.assertIsNone(snap['measurements']['pv_dc_kw'])
        self.assertEqual(app.source.telemetry_status()['pv']['status'],'invalid')
        self.assertGreater(snap['slots'][0]['pv_dc_kw'],0)

    def test_telemetry_and_documented_grid_semantics_are_exact(self):
        endpoint,app=self.setup_app()
        app.connect(reconcile_safe=False)
        q=app.source.telemetry_status()
        self.assertEqual(q['grid']['value'],'On Grid')
        self.assertEqual(q['grid']['unit'],None)
        self.assertEqual(q['soc']['unit'],'%')
        self.assertEqual(q['pv']['unit'],'W')

    def test_independent_recorder_qualities_do_not_cross_authorize_model_stats(self):
        endpoint,app=self.setup_app()
        start=int(BASE//3600)*3600
        for t in range(start,start+3600,15):
            app.j.db.execute('INSERT OR REPLACE INTO telemetry VALUES(?,?,?,?,?,?)',
                             (t,.4,.2,None,None,0.))
            app.j.db.execute('INSERT OR REPLACE INTO telemetry_quality VALUES(?,?,?,?,?,?)',
                             (t,1,1,0,0,1))
        app.j.db.commit();app.peer.t=start+3600
        hourly=app.peer.stats('hour',start,start+3600)
        self.assertAlmostEqual(hourly['home_ex_ev'][0]['mean'],.4)
        self.assertAlmostEqual(hourly['ac'][0]['mean'],.2)
        with self.assertRaisesRegex(ValueError,'unverified telemetry'):
            app.peer.stats('5minute',start,start+300)

