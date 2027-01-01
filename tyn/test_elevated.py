import unittest
from elevated import update

def bucket(start,excess,ac=0,ev_min=0,ev_max=0,base=400):
    return dict(start=start,home_w=base+ac+excess,ac_w=ac,
                ev_min_w=ev_min,ev_max_w=ev_max)

class ElevatedDetectorTests(unittest.TestCase):
    def test_single_500_w_activation_and_1700_wh_budget_projection(self):
        start=1_800_000_000//300*300
        state,window=update({},[bucket(start,500)],[.4]*24,start+300)
        self.assertEqual(state['a'],1)
        self.assertEqual(state['s'],start)
        self.assertAlmostEqual(state['e'],500/12,places=2)
        self.assertEqual(len(window),1)
        self.assertAlmostEqual(window[0][3],(1700-500/12)*3600/6900/1000,places=4)

    def test_two_350_w_buckets_backdate_start_and_include_both_energy(self):
        start=1_800_000_000//300*300
        state,window=update({},[bucket(start,350),bucket(start+300,350)],[.4]*24,start+600)
        self.assertEqual(state['a'],1)
        self.assertEqual(state['s'],start)
        self.assertAlmostEqual(state['e'],700/12,places=2)
        self.assertTrue(window)

    def test_ac_and_ev_transition_excluded_and_gap_resets_medium(self):
        start=1_800_000_000//300*300
        # AC above its 12 W standby is removed before threshold comparison.
        state,_=update({},[bucket(start,0,ac=600)],[.4]*24,start+300)
        self.assertEqual(state['a'],0)
        # Mixed EV transition bucket cannot create an event or move energy.
        state,_=update({},[bucket(start,900,ev_min=0,ev_max=700)],[.4]*24,start+300)
        self.assertEqual(state['a'],0)
        # A greater than one missing bucket breaks the two-medium confirmation.
        state,_=update({},[bucket(start,350),bucket(start+600,350)],[.4]*24,start+900)
        self.assertEqual(state['a'],0)

    def test_quiet_decay_event_survives_until_eight_buckets_then_clears(self):
        start=1_800_000_000//300*300
        rows=[bucket(start,700),bucket(start+300,0),bucket(start+600,0)]
        state,window=update({},rows,[.4]*24,start+900)
        self.assertEqual(state['a'],1)
        self.assertEqual(state['q'],2)
        self.assertTrue(window)
        self.assertLess(window[0][3],(1700-(700/12))*3600/(7200-900)/1000)
        rows += [bucket(start+300*n,0) for n in range(3,9)]
        state,window=update({},rows,[.4]*24,start+2700)
        self.assertEqual(state['a'],0)
        self.assertEqual(window,())

    def test_native_ingest_to_forecast_path_uses_only_complete_buckets(self):
        from test_ha_app import fixture_options,backend_states,FakeSupervisorHTTP,FakeWS
        from ha_app import build_runtime
        from runtime import eid,row,stamp
        t=stamp('2026-12-29T12:00:00+11:00')
        opts,native,_=fixture_options(False)
        states=backend_states(t,native)
        states['input_text.example_elevated_event']['state']='{}'
        app=build_runtime(opts,path=':memory:',token='test-token',http=FakeSupervisorHTTP(states),ws=FakeWS)
        try:
            app.local.l['profile_kw']=[.4]*24
            app.local.l['profile_as_of']=t-3600
            app.local.l['profile_window_end']=t-3600
            app.source.inputs=__import__('dataclasses').replace(app.source.inputs,
                load_profile_kw=(.4,)*24,load_profile_as_of=t-3600,
                load_profile_complete_days=7,load_profile_excludes_ev=True,
                load_profile_excludes_ac=True)
            # Five minutes of complete, aligned native telemetry, with a 700 W
            # unexplained appliance increment and no EV/AC transition.
            start=(int(t)//300)*300-300
            for now in range(start,start+300,15):
                app.peer.db.execute('INSERT OR REPLACE INTO telemetry VALUES(?,?,?,?,?,?)',
                    (now,1.1,0.0,0.0,50.0,0.0))
            app.peer.t=start+300
            buckets=app.peer.elevated_buckets()
            self.assertTrue(any(x['start']==start for x in buckets))
            state=app.local.update_elevated(buckets,start+300)
            self.assertEqual(state['a'],1)
            from bridge import HostForecast,iso
            from dataclasses import replace
            inputs=replace(app.source.inputs,observed_at=start+300,soc=.5,
                raw_pv_points=tuple((start+300+i*1800,0.) for i in range(61)),
                pv_issued_at=start+300,pv_forecast_valid_until=start+300+30*3600,
                import_price_intervals=((start+300,start+300+300,.30),),
                export_price_intervals=((start+300,start+300+300,.08),),
                price_issued_at=start+300,load_profile_complete_days=7,
                load_profile_as_of=start-3600,load_profile_excludes_ev=True,
                load_profile_excludes_ac=True)
            snap=HostForecast(inputs,lambda:start+301,.4).snapshot(start+300)
            self.assertGreater(snap['slots'][0]['load_ac_kw'],.4)
            self.assertAlmostEqual(snap['slots'][0]['load_ac_kw']-.4,
                                   (1700-700/12)*3600/(7200-300)/1000,places=3)
        finally:
            app.stop()

if __name__=='__main__': unittest.main()
