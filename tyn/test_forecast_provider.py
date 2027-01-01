"""Pure provider tests. Captured-vintage evidence is summarized, never copied verbatim."""
import unittest
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from forecaster import Forecast, ForecastInputs, ForecastProvider, ForecastSettings, migrate_forecast_settings
from migration import learned

ZONE=ZoneInfo('Australia/Sydney')
T=datetime(2027,1,12,6,0,tzinfo=ZONE).timestamp()
SLOT=int(T//300)*300


def inputs(**kw):
    base=dict(observed_at=SLOT, soc=.6, pv_net_ac_kw=2.,
        raw_pv_points=tuple((SLOT+900+n*1800,2.) for n in range(49)),
        pv_issued_at=SLOT, pv_forecast_valid_until=SLOT+30*3600,
        load_profile_kw=(.4,)*24, load_profile_as_of=SLOT-3600,
        load_profile_complete_days=7, load_profile_excludes_ev=True,
        load_profile_excludes_ac=True, physical_factor=1., physical_factor_as_of=SLOT-3600)
    base.update(kw); return ForecastInputs(**base)


class ForecastProviderTests(unittest.TestCase):
    def snapshot(self, i, **settings):
        st=ForecastSettings(**settings)
        return ForecastProvider(i,st,clock=lambda:SLOT+1).snapshot(SLOT)

    def test_net_ac_boundary_no_second_conversion_and_shade_adaptation(self):
        i=inputs(pv_net_ac_kw=2.4,raw_pv_points=((SLOT,2.4),),
                 pv_shade_factors=((SLOT,.5),),learned_pv_valid=True,
                 learned_pv_reduction=.2,learned_pv_as_of=SLOT-60,
                 learned_pv_consecutive_points=4,learned_pv_source='heldout-safe-calibration')
        s=self.snapshot(i)
        self.assertAlmostEqual(s['slots'][0]['pv_dc_kw'],.96)
        self.assertEqual(s['forecast_metadata']['pv_boundary'],'NET_AC')
        self.assertEqual(s['forecast_metadata']['pv_measurement_boundary'],'NET_AC')
        self.assertTrue(s['forecast_metadata']['learned_pv_active'])

    def test_pv_adjustment_diagnostic_matches_qualified_adaptive_output(self):
        raw=3.2
        i=inputs(pv_net_ac_kw=.6744,raw_pv_points=((SLOT,raw),),
            learned_pv_valid=True,learned_pv_reduction=.7,
            learned_pv_as_of=SLOT-60,learned_pv_consecutive_points=3,
            learned_pv_source='qualified_v5')
        s=self.snapshot(i,pv_shading_enabled=False,pv_adaptive_enabled=True)
        meta=s['forecast_metadata'];adjust=meta['pv_adjustment']
        self.assertAlmostEqual(s['slots'][0]['pv_dc_kw'],raw*.3)
        self.assertAlmostEqual(adjust['raw_p50_kw'],raw)
        self.assertEqual(adjust['adaptive_reduction'],.7)
        self.assertTrue(meta['learned_pv_active'])
        self.assertAlmostEqual(adjust['effective_pv_kw'],s['slots'][0]['pv_dc_kw'])

    def test_captured_legacy_pv_state_applies_same_70_percent_reduction(self):
        # Genericized form of the live helper state: exact issue vintage,
        # shading/adaptive flags, 180-minute persistence and fresh generation.
        poll=SLOT-1600;now=SLOT+55;raw=3.2
        old={'t':SLOT,'p':poll,'m':.7,'h':180,'s':0,'f':0,'a':0,'r':0,
             'q':1,'u':1,'g':now,'l':SLOT-300,'why':'usable','aW':700.0}
        i=inputs(observed_at=now,pv_issued_at=poll,pv_net_ac_kw=.6744,
                 raw_pv_points=((SLOT,raw),),learned_pv_qualification='not evaluated')
        imported=learned(i,old,now,True)
        snapshot=ForecastProvider(imported,ForecastSettings(pv_shading_enabled=True,
            pv_adaptive_enabled=True),clock=lambda:now+1).snapshot(SLOT)
        adjust=snapshot['forecast_metadata']['pv_adjustment']
        self.assertTrue(adjust['adaptive_qualified'])
        self.assertAlmostEqual(adjust['adaptive_reduction'],.7)
        self.assertAlmostEqual(adjust['effective_pv_kw'],.96,places=6)
        self.assertEqual(adjust['adaptive_qualification'],'qualified')
        stale=learned(i,dict(old,g=now-421),now,True)
        rejected=ForecastProvider(stale,ForecastSettings(pv_shading_enabled=True,
            pv_adaptive_enabled=True),clock=lambda:now+1).snapshot(SLOT)
        self.assertFalse(rejected['forecast_metadata']['pv_adjustment']['adaptive_qualified'])
        self.assertEqual(rejected['forecast_metadata']['pv_adjustment']['adaptive_qualification'],
                         'learner generation outside 420-second validity')

    def test_stale_or_unavailable_physical_input_fails_closed(self):
        with self.assertRaisesRegex(ValueError,'stale plant'):
            ForecastProvider(inputs(observed_at=SLOT-121),clock=lambda:SLOT+1).snapshot(SLOT)
        with self.assertRaisesRegex(ValueError,'unavailable'):
            ForecastProvider(inputs(physical_input_available=False),clock=lambda:SLOT+1).snapshot(SLOT)

    def test_qualified_observation_lease_does_not_rewrite_actual_soc_time(self):
        # The host may qualify an unchanged SOC value with its already-approved
        # same-plant power proxy. Keep the original measurement time in output;
        # only the separate source-owned lease controls provider eligibility.
        observed=SLOT-900
        i=inputs(observed_at=observed,observation_valid_until=SLOT+120)
        snapshot=ForecastProvider(i,clock=lambda:SLOT+1).snapshot(SLOT)
        expected=datetime.fromtimestamp(observed,timezone.utc).isoformat()
        self.assertEqual(snapshot['observed_at'],expected)
        self.assertEqual(snapshot['measurements']['timestamp'],expected)
        with self.assertRaisesRegex(ValueError,'stale plant'):
            ForecastProvider(i,clock=lambda:SLOT+120).snapshot(SLOT)

    def test_observation_lease_cannot_extend_past_source_deadline_or_be_invalid(self):
        for deadline in (SLOT-901,float('nan'),float('inf')):
            with self.subTest(deadline=deadline), self.assertRaisesRegex(ValueError,'stale plant'):
                ForecastProvider(inputs(observed_at=SLOT-900,observation_valid_until=deadline),
                    clock=lambda:SLOT+1).snapshot(SLOT)

    def test_base_ac_ev_and_elevated_load_added_once(self):
        # At 06:00: .4 base + 2.0 AC + 3.0 EV + one 0.7 event = 6.1 kW.
        i=inputs(ac_cooling_expected=True,ac_intervals=((SLOT,SLOT+900,2.,'cooling'),),
            ev_plan_committed=True,ev_plan_start=SLOT,ev_plan_end=SLOT+900,
            ev_plan_kw=3.,ev_plan_expires_at=SLOT+1800,
            elevated_loads=(('heat-water',SLOT,SLOT+900,.7),))
        s=self.snapshot(i)
        self.assertAlmostEqual(s['slots'][0]['load_ac_kw'],6.1)
        self.assertEqual(s['slots'][0]['duration_hours'],.25)
        # An active detection supersedes the committed planned EV, it is not summed.
        active=inputs(ac_cooling_expected=True,ac_intervals=((SLOT,SLOT+900,2.,'cooling'),),
            ev_active=True,ev_detected_kw=3.,ev_plan_committed=True,
            ev_plan_start=SLOT,ev_plan_end=SLOT+900,ev_plan_kw=3.,
            elevated_loads=(('heat-water',SLOT,SLOT+900,.7),))
        self.assertAlmostEqual(self.snapshot(active)['slots'][0]['load_ac_kw'],6.1)

    def test_ev_plan_boundaries_conserve_energy_inside_native_interval(self):
        # A 15-minute 6 kW plan inside one 30-minute source interval is 1.5 kWh.
        i=inputs(ev_plan_committed=True,ev_plan_start=SLOT+300,ev_plan_end=SLOT+1200,
                 ev_plan_kw=6.,ev_plan_expires_at=SLOT+1800)
        snap=self.snapshot(i)
        ev_kwh=sum(max(0.,x['load_ac_kw']-.4)*x['duration_hours'] for x in snap['slots'])
        self.assertAlmostEqual(ev_kwh,1.5,places=7)
        self.assertIn(SLOT+300,[datetime.fromisoformat(x['start']).timestamp() for x in snap['slots']])
        self.assertIn(SLOT+1200,[datetime.fromisoformat(x['start']).timestamp() for x in snap['slots']])
        self.assertTrue(all(round(x['duration_hours']*60)==x['duration_hours']*60
                            for x in snap['slots']))

    def test_committed_ev_does_not_project_past_end_without_post_end_observation(self):
        i=inputs(ev_plan_committed=True,ev_plan_start=SLOT,ev_plan_end=SLOT+300,
                 ev_plan_kw=6.,ev_plan_expires_at=SLOT+1800)
        snap=self.snapshot(i)
        ev_kwh=sum(max(0.,x['load_ac_kw']-.4)*x['duration_hours'] for x in snap['slots'])
        self.assertAlmostEqual(ev_kwh,.5,places=7)

    def test_fresh_post_end_active_ev_observation_can_continue_session(self):
        observed=SLOT+600
        i=inputs(observed_at=observed,observation_valid_until=observed+120,
            ev_plan_committed=True,ev_plan_start=SLOT,ev_plan_end=SLOT+300,
            ev_plan_kw=6.,ev_plan_expires_at=SLOT+1800,
            ev_active=True,ev_active_until=observed+900,ev_detected_kw=6.)
        snap=ForecastProvider(i,clock=lambda:observed+1).snapshot(SLOT)
        ev_kwh=sum(max(0.,x['load_ac_kw']-.4)*x['duration_hours'] for x in snap['slots'])
        self.assertAlmostEqual(ev_kwh,2.0,places=7)
        # The observation edge is integrated inside the existing 25-minute row.
        after=[x for x in snap['slots'] if datetime.fromisoformat(x['start']).timestamp()==SLOT+300]
        self.assertEqual(len(after),1)
        self.assertEqual(after[0]['duration_hours'],25/60)
        self.assertAlmostEqual(after[0]['load_ac_kw'],4.0,places=7)

    def test_unplanned_detected_ev_session_remains_supported(self):
        i=inputs(ev_active=True,ev_active_until=SLOT+1200,ev_detected_kw=6.)
        snap=self.snapshot(i)
        ev_kwh=sum(max(0.,x['load_ac_kw']-.4)*x['duration_hours'] for x in snap['slots'])
        self.assertAlmostEqual(ev_kwh,2.0,places=7)

    def test_fractional_midslot_observation_does_not_split_current_price_or_source_row(self):
        prices=((SLOT,SLOT+300,.30),(SLOT+300,SLOT+1800,.25))
        cases=((False,0.0),(True,.5))
        for active,expected_ev_kwh in cases:
            with self.subTest(active=active):
                observed=SLOT+10.25
                i=inputs(observed_at=observed,observation_valid_until=observed+120,
                    ev_active=active,ev_active_until=SLOT+1800,ev_detected_kw=6.0 if active else 0.0,
                    import_price_intervals=prices,export_price_intervals=prices)
                snap=ForecastProvider(i,clock=lambda:SLOT+15).snapshot(SLOT)
                first=snap['slots'][0]
                self.assertEqual(datetime.fromisoformat(first['start']).timestamp(),SLOT)
                self.assertEqual(first['duration_hours'],300/3600)
                self.assertEqual(snap['forecast_metadata']['amber_intervals'][0]['start'],
                                 datetime.fromtimestamp(SLOT,timezone.utc).isoformat())
                self.assertEqual(snap['forecast_metadata']['amber_intervals'][0]['end'],
                                 datetime.fromtimestamp(SLOT+300,timezone.utc).isoformat())
                starts=[datetime.fromisoformat(x['start']).timestamp() for x in snap['slots']]
                self.assertNotIn(observed,starts)
                self.assertAlmostEqual(max(0.,first['load_ac_kw']-.4)*first['duration_hours'],
                                       expected_ev_kwh*((SLOT+300-observed)/300 if active else 0.),places=7)

    def test_unplanned_ev_fallback_live_lease_end_integrates_exactly(self):
        observed=SLOT+299
        prices=((SLOT,SLOT+300,.30),(SLOT+300,SLOT+1800,.25),(SLOT+1800,SLOT+3600,.25))
        i=inputs(observed_at=observed,observation_valid_until=observed+120,
                 ev_active=True,ev_active_until=0,ev_detected_kw=6.,
                 import_price_intervals=prices,export_price_intervals=prices)
        snap=ForecastProvider(i,clock=lambda:observed+1).snapshot(SLOT)
        self.assertEqual(snap['slots'][0]['duration_hours'],300/3600)
        self.assertAlmostEqual(sum(max(0.,x['load_ac_kw']-.4)*x['duration_hours']
                                   for x in snap['slots']),3.,places=7)

    def test_unplanned_ev_explicit_live_lease_is_integrated_to_clamped_end(self):
        observed=SLOT+299
        prices=((SLOT,SLOT+300,.30),(SLOT+300,SLOT+1800,.25),(SLOT+1800,SLOT+3600,.25))
        i=inputs(observed_at=observed,observation_valid_until=observed+120,
                 ev_active=True,ev_active_until=observed+1950,ev_detected_kw=6.,
                 import_price_intervals=prices,export_price_intervals=prices)
        snap=ForecastProvider(i,clock=lambda:observed+1).snapshot(SLOT)
        self.assertEqual(snap['slots'][0]['duration_hours'],300/3600)
        self.assertAlmostEqual(sum(max(0.,x['load_ac_kw']-.4)*x['duration_hours']
                                   for x in snap['slots']),3.,places=7)

    def test_0730_hard_cutoff_and_configured_ac_window(self):
        # Captured evidence documents 3.0 kW / 90 min cooling cap and 07:30 stop.
        start=datetime(2027,1,12,6,30,tzinfo=ZONE).timestamp(); slot=int(start//300)*300
        i=inputs(observed_at=slot,ac_cooling_expected=True,
            ac_intervals=((slot,slot+7200,3.,'cooling'),),
            raw_pv_points=tuple((slot+900+n*1800,0.) for n in range(49)))
        s=ForecastProvider(i,ForecastSettings(),clock=lambda:slot+1).snapshot(slot)
        self.assertEqual(s['slots'][0]['load_ac_kw'],3.4)
        cutoff_idx=int((datetime(2027,1,12,7,30,tzinfo=ZONE).timestamp()-slot)//1800)
        self.assertEqual(s['slots'][cutoff_idx]['load_ac_kw'],.4)
        self.assertEqual(s['forecast_metadata']['ac_cutoff_local'],'07:30')

    def test_configured_local_ac_schedule_and_manual_off_override(self):
        # Tuesday 05:00–07:30 cooling schedule with the host-qualified plan.
        rule=(1<<1,300,450,'cooling',2.2)
        i=inputs(ac_cooling_expected=True,raw_pv_points=((SLOT,0.),),)
        s=ForecastProvider(i,ForecastSettings(ac_schedule_rules=(rule,)),clock=lambda:SLOT+1).snapshot(SLOT)
        self.assertAlmostEqual(s['slots'][0]['load_ac_kw'],2.6)
        off=inputs(ac_cooling_expected=True,ac_manual_override_until=SLOT+3600,
            ac_manual_override_mode='off',raw_pv_points=((SLOT,0.),))
        s=ForecastProvider(off,ForecastSettings(ac_schedule_rules=(rule,)),clock=lambda:SLOT+1).snapshot(SLOT)
        self.assertAlmostEqual(s['slots'][0]['load_ac_kw'],.4)

    def test_ev_expiry_and_session_projection_do_not_reset_meter(self):
        i=inputs(ev_plan_committed=True,ev_plan_start=SLOT-3600,ev_plan_end=SLOT-300,
            ev_plan_expires_at=SLOT-300,ev_meter_energy_kwh=81.3,
            ev_session_started_at=SLOT-7200,ev_session_energy_start_kwh=79.8)
        s=self.snapshot(i)
        self.assertEqual(s['forecast_metadata']['ev_plan_status'],'expired_or_idle')
        self.assertTrue(s['forecast_metadata']['ev_notify_plan_expired'])
        self.assertEqual(s['forecast_metadata']['ev_meter_energy_kwh'],81.3)
        self.assertEqual(s['forecast_metadata']['ev_session_energy_start_kwh'],79.8)

    def test_native_price_intervals_are_optional_and_keep_duration(self):
        i=inputs(import_price_intervals=((SLOT,SLOT+300,.12),),
                 export_price_intervals=((SLOT,SLOT+300,.07),),price_issued_at=SLOT)
        s=self.snapshot(i,cadence_seconds=300,horizon_hours=1)
        self.assertEqual(len(s['forecast_metadata']['amber_intervals']),1)
        self.assertEqual(s['forecast_metadata']['amber_intervals'][0]['import_aud_kwh'],.12)
        self.assertEqual(s['slots'][0]['duration_hours'],1/12)

    def test_horizon_uses_timestamped_bridge_and_native_five_thirty_minute_edges(self):
        i=inputs(import_price_intervals=((SLOT,SLOT+300,.12),(SLOT+300,SLOT+1800,.11),
                    (SLOT+1800,SLOT+3600,.09)),
                 export_price_intervals=((SLOT,SLOT+300,.07),(SLOT+300,SLOT+1800,.06),
                    (SLOT+1800,SLOT+3600,.05)),price_issued_at=SLOT)
        s=self.snapshot(i)
        durations=[round(x['duration_hours']*60) for x in s['slots'][:4]]
        self.assertEqual(durations,[5,25,30,30])
        self.assertLess(datetime.fromisoformat(s['forecast_metadata']['physical_horizon_end']).timestamp(),SLOT+30*3600)
        self.assertEqual(s['forecast_metadata']['amber_intervals'][0]['end'],datetime.fromtimestamp(SLOT+300,timezone.utc).isoformat())
        self.assertTrue(all(x['start'] for x in s['slots']))

    def test_load_profile_requires_seven_complete_days(self):
        s=ForecastProvider(inputs(load_profile_complete_days=6),clock=lambda:SLOT+1).snapshot(SLOT)
        self.assertFalse(s['forecast_metadata']['load_profile_quality']['qualified'])
        self.assertEqual(s['forecast_metadata']['load_profile_quality']['complete_days'],6)

    def test_pv_vintage_future_and_coverage_are_rejected(self):
        with self.assertRaisesRegex(ValueError,'future'):
            ForecastProvider(inputs(pv_issued_at=SLOT+100),clock=lambda:SLOT+1).snapshot(SLOT)
        short=ForecastProvider(inputs(raw_pv_points=((SLOT,2.),(SLOT+1800,2.)),
            pv_forecast_valid_until=SLOT+3600),clock=lambda:SLOT+1).snapshot(SLOT)
        self.assertLessEqual(datetime.fromisoformat(short['forecast_metadata']['physical_horizon_end']).timestamp(),SLOT+3600)
        self.assertLess(datetime.fromisoformat(short['forecast_metadata']['physical_horizon_end']).timestamp(),SLOT+30*3600)
        with self.assertRaisesRegex(ValueError,'unavailable'):
            ForecastProvider(inputs(raw_pv_points=()),clock=lambda:SLOT+1).snapshot(SLOT)

    def test_old_optional_pv_factor_degrades_to_neutral_and_is_reported(self):
        i=inputs(physical_factor=.7,physical_factor_as_of=SLOT-31*86400)
        s=self.snapshot(i)
        self.assertAlmostEqual(s['slots'][0]['pv_dc_kw'],2.0)
        self.assertFalse(s['forecast_metadata']['physical_factor_quality']['applied'])

    def test_old_but_valid_overnight_vintage_preserves_issue_time_and_three_day_horizon(self):
        issue=SLOT-13*3600
        s=ForecastProvider(inputs(pv_issued_at=issue,
            pv_forecast_valid_until=SLOT+72*3600),clock=lambda:SLOT+1).snapshot(SLOT)
        self.assertEqual(s['forecast_metadata']['pv_issued_at'],datetime.fromtimestamp(issue,timezone.utc).isoformat())
        self.assertTrue(s['forecast_metadata']['refill_horizon_complete'])

    def test_adaptive_screen_accepts_valid_overnight_solcast_and_keeps_midnight_reset(self):
        from services import screen
        from types import SimpleNamespace
        from datetime import timedelta
        tick=datetime(2027,1,12,0,5,tzinfo=ZONE).timestamp()
        old_poll=tick-13*3600
        settings=ForecastSettings(pv_shading_enabled=True,pv_adaptive_enabled=True)
        cache={k:{'state':v} for k,v in {'running':'Normal','grid':'On Grid','remote':'on','field':'estimate'}.items()}
        cache['pv']={'state':1000,'attributes':{'unit_of_measurement':'W'},'last_reported':datetime.fromtimestamp(tick-10,tz=ZONE).isoformat()}
        src=SimpleNamespace(settings=settings,cache=cache,clock=lambda:tick)
        ob=dict(t=tick-300,p=old_poll,q=1,u=1,v=True,k=1.,w=1000.,pc=10)
        stats={'pv':dict(start=tick-300,end=tick,min=10.,mean=20.,max=30.),
               'soc':dict(start=tick-300,end=tick,min=50.,mean=60.,max=70.)}
        self.assertEqual(screen(src,tick,old_poll,ob,stats,'Remote EMS')['reason'],'usable')
        # A day-boundary reset remains the established learner rule; the next
        # completed interval can qualify again, with the same old Solcast issue.
        previous_day=tick-300
        prev_ob=dict(ob,t=tick-600)
        self.assertEqual(screen(src,tick,old_poll,prev_ob,stats,'Remote EMS')['reason'],'gap_or_reset')
        next_tick=tick+300
        src.clock=lambda:next_tick
        cache['pv']['last_reported']=datetime.fromtimestamp(next_tick-10,tz=ZONE).isoformat()
        stats2={k:dict(v,start=next_tick-300,end=next_tick) for k,v in stats.items()}
        next_ob=dict(ob,t=next_tick-300)
        self.assertEqual(screen(src,next_tick,old_poll,next_ob,stats2,'Remote EMS')['reason'],'usable')

    def test_ev_detection_uses_residual_and_60_second_state(self):
        i=inputs(ev_total_load_kw=8.,ev_ac_power_kw=2.,ev_ac_available=True,
            ev_candidate_since=SLOT-60,ev_detected_kw=6.)
        s=self.snapshot(i)
        self.assertTrue(s['forecast_metadata']['ev_detection_stable'])
        self.assertEqual(s['forecast_metadata']['ev_notification_event'],'session_started')
        self.assertAlmostEqual(s['slots'][0]['load_ac_kw'],6.4)
        # When AC telemetry is unavailable, the legacy detector falls back to total load.
        i=inputs(ev_total_load_kw=6.,ev_ac_available=False,ev_candidate_since=SLOT-60)
        self.assertTrue(self.snapshot(i)['forecast_metadata']['ev_detection_stable'])

    def test_settings_migration_is_empty_and_user_confirmed(self):
        result=migrate_forecast_settings({'timezone_name':'Australia/Sydney','ac_cutoff_hour':7,'ac_cutoff_minute':30},source_schema=0)
        self.assertEqual(result['schema_version'],1)
        self.assertEqual(result['migration']['status'],'needs_user_confirmation')
        self.assertEqual(result['migration']['mapped_settings'],{})
        with self.assertRaisesRegex(ValueError,'unmapped settings'):
            migrate_forecast_settings({'private_entity_id':'sensor.example'},source_schema=0)

    def test_captured_horizon_profile_and_reserve_override(self):
        # Sanitized retained horizon profile: azimuth 315 deg has a 29 deg mask.
        i=inputs(latitude_deg=-34.,longitude_deg=151.,reserve_soc=.22)
        s=self.snapshot(i)
        self.assertEqual(s['slots'][0]['reserve_soc'],.22)
        self.assertGreaterEqual(s['slots'][0]['pv_dc_kw'],0.)
        self.assertLessEqual(s['slots'][0]['pv_dc_kw'],2.)

    def test_legacy_noaa_shading_factor_reference_vector(self):
        # Fixed synthetic geometry/time vector generated from the legacy HA
        # NOAA macro and its retained 345-degree horizon mask.
        t=datetime.fromisoformat('2026-12-31T07:15:00+00:00').timestamp()
        f=Forecast(inputs(latitude_deg=-34.,longitude_deg=151.),ForecastSettings())
        self.assertAlmostEqual(f._shade_factor(t),.8520789931,places=8)


if __name__=='__main__': unittest.main()
