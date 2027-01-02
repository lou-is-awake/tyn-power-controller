"""Synthetic recurring-EV forecast and persistence regressions."""
import json
import unittest
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from dashboard import NativeDashboardRuntime
from forecaster import (DEFAULT_EV_SCHEDULE_RULES, Forecast, ForecastInputs,
                        ForecastProvider, ForecastSettings)
from engine import Plant, Slot, _economic_sale_allocation, vo
from executor import Controller
from native import fixture, synthetic_dispatch_settings
from runtime import stamp
from test_native_qualification import install_initial_states

SYDNEY=ZoneInfo('Australia/Sydney')
NOW=datetime(2027,1,12,18,0,tzinfo=SYDNEY).timestamp()
SLOT=int(NOW//300)*300
DAYS=('mon','tue','wed','thu','fri','sat','sun')


def rows(enabled=()):
    selected=set(enabled)
    return [{'day':day,'enabled':day in selected,'start_local':'21:00','duration_hours':2.0}
            for day in DAYS]


def inputs(**overrides):
    base=dict(observed_at=SLOT,soc=.6,pv_net_ac_kw=0.,
        raw_pv_points=tuple((SLOT+900+n*1800,0.) for n in range(49)),
        pv_issued_at=SLOT,pv_forecast_valid_until=SLOT+30*3600,
        load_profile_kw=(.4,)*24,load_profile_as_of=SLOT-3600,
        load_profile_complete_days=7,load_profile_excludes_ev=True,
        load_profile_excludes_ac=True,physical_factor=1.,physical_factor_as_of=SLOT-3600)
    base.update(overrides)
    return ForecastInputs(**base)


class EVWeeklyScheduleTests(unittest.TestCase):
    def test_default_is_seven_disabled_prefilled_rows(self):
        self.assertEqual(ForecastSettings().ev_schedule_rules,DEFAULT_EV_SCHEDULE_RULES)
        self.assertEqual(len(DEFAULT_EV_SCHEDULE_RULES),7)
        self.assertTrue(all(not enabled and start=='21:00' and duration==2.0
                            for _,enabled,start,duration in DEFAULT_EV_SCHEDULE_RULES))

    def test_rules_reject_bad_day_order_time_step_duration_and_boolean(self):
        good=rows()
        cases=[]
        bad=list(good);bad[0]={**bad[0],'day':'tue'};cases.append(bad)
        bad=list(good);bad[1]={**bad[1],'start_local':'21:10'};cases.append(bad)
        bad=list(good);bad[2]={**bad[2],'duration_hours':1.25};cases.append(bad)
        bad=list(good);bad[3]={**bad[3],'enabled':1};cases.append(bad)
        bad=list(good);bad[4]={**bad[4],'duration_hours':24.5};cases.append(bad)
        for invalid in cases:
            with self.subTest(rows=invalid),self.assertRaises(ValueError):
                NativeDashboardRuntime._ev_schedule_parse(invalid)

    def test_weekday_repeats_and_forecast_uses_existing_source_rows(self):
        scheduled=rows(('tue',))
        st=ForecastSettings(ev_schedule_rules=NativeDashboardRuntime._ev_schedule_parse(scheduled))
        provider=ForecastProvider(inputs(),st,clock=lambda:SLOT+1)
        snap=provider.snapshot(SLOT)
        energy=sum(max(0.,r['load_ac_kw']-.4)*r['duration_hours'] for r in snap['slots'])
        self.assertAlmostEqual(energy,2*ForecastSettings().ev_schedule_kw,places=7)
        self.assertTrue(all(r['duration_hours'] in (300/3600,1800/3600)
                            for r in snap['slots']))
        start=datetime(2027,1,11,20,0,tzinfo=SYDNEY).timestamp()
        end=start+15*86400
        occurrences=provider._weekly_ev_occurrences(start,end)
        self.assertEqual(len(occurrences),2)
        self.assertEqual([datetime.fromtimestamp(a,SYDNEY).weekday() for a,_ in occurrences],[1,1])

    def test_disabled_rows_keep_values_but_contribute_no_forecast(self):
        cfg=rows();cfg[1].update(enabled=False,start_local='21:45',duration_hours=1.5)
        st=ForecastSettings(ev_schedule_rules=NativeDashboardRuntime._ev_schedule_parse(cfg))
        self.assertEqual(st.ev_schedule_rules[1],('tue',False,'21:45',1.5))
        baseline=ForecastProvider(inputs(),ForecastSettings(),clock=lambda:SLOT+1).snapshot(SLOT)
        disabled=ForecastProvider(inputs(),st,clock=lambda:SLOT+1).snapshot(SLOT)
        self.assertEqual(baseline['slots'],disabled['slots'])
        self.assertEqual(ForecastProvider(inputs(),st,clock=lambda:SLOT+1)._weekly_ev_occurrences(SLOT,SLOT+30*3600),())

    def test_cross_midnight_week_boundary_keeps_start_day_ownership(self):
        cfg=rows(('sun',));cfg[6].update(start_local='23:45',duration_hours=2.)
        st=ForecastSettings(ev_schedule_rules=NativeDashboardRuntime._ev_schedule_parse(cfg))
        sunday=datetime(2027,1,17,23,30,tzinfo=SYDNEY).timestamp()
        events=Forecast(inputs(),st,clock=lambda:sunday)._weekly_ev_occurrences(sunday,sunday+3*3600)
        self.assertEqual(len(events),1)
        a,b=events[0]
        self.assertEqual(datetime.fromtimestamp(a,SYDNEY).weekday(),6)
        self.assertEqual(datetime.fromtimestamp(b,SYDNEY).weekday(),0)
        self.assertAlmostEqual(b-a,2*3600)

    def test_dst_gap_and_fold_are_rejected_without_wall_time_shift(self):
        with self.assertRaisesRegex(ValueError,'DST gap'):
            Forecast._resolve_sydney_start(date(2027,10,3),'02:15')
        with self.assertRaisesRegex(ValueError,'DST fold'):
            Forecast._resolve_sydney_start(date(2027,4,4),'02:15')
        cfg=rows(('sun',));cfg[6].update(start_local='02:15')
        st=ForecastSettings(ev_schedule_rules=NativeDashboardRuntime._ev_schedule_parse(cfg))
        start=datetime(2027,10,3,0,0,tzinfo=SYDNEY).timestamp()
        report=Forecast(inputs(),st,clock=lambda:SLOT+1).planned_ev_schedule(
            start,start+8*86400)
        self.assertFalse(report['complete'])
        self.assertTrue(any('DST gap' in issue for issue in report['issues']))
        # The ambiguous/gapped local occurrence is omitted, and the next
        # valid weekly occurrence remains available rather than crashing.
        self.assertEqual(len(report['windows']),1)
        self.assertEqual(datetime.fromtimestamp(report['windows'][0][0],SYDNEY).date(),date(2027,10,10))

    def test_one_off_committed_plan_replaces_overlapping_occurrence(self):
        cfg=rows(('tue',));st=ForecastSettings(ev_schedule_rules=NativeDashboardRuntime._ev_schedule_parse(cfg))
        event=datetime(2027,1,12,21,0,tzinfo=SYDNEY).timestamp()
        oneoff_start=event+1800;oneoff_end=event+5400
        i=inputs(ev_plan_committed=True,ev_plan_start=oneoff_start,
                 ev_plan_end=oneoff_end,ev_plan_expires_at=oneoff_end,ev_plan_kw=4.)
        provider=Forecast(i,st,clock=lambda:SLOT+1)
        windows=provider.planned_ev_windows(event,event+3*3600)
        self.assertEqual(windows,((oneoff_start,oneoff_end),))
        self.assertAlmostEqual(provider._ev_average_kw(event,event+3*3600)*3,4.0,places=7)

    def test_multiple_occurrences_are_separate_and_keep_uncovered_end(self):
        cfg=rows(('mon','tue'));st=ForecastSettings(ev_schedule_rules=NativeDashboardRuntime._ev_schedule_parse(cfg))
        monday=datetime(2027,1,11,20,0,tzinfo=SYDNEY).timestamp()
        provider=Forecast(inputs(),st,clock=lambda:SLOT+1)
        events=provider.planned_ev_windows(monday,monday+30*3600)
        self.assertEqual(len(events),2)
        self.assertLess(events[0][1],events[1][0])
        # A forecast coverage edge does not truncate a real event endpoint.
        partial=provider._weekly_ev_occurrences(monday,monday+2*3600)
        self.assertEqual(len(partial),1)
        self.assertGreater(partial[0][1],monday+2*3600)

    def test_executor_bridge_passes_all_effective_occurrences_without_merging(self):
        cfg=rows(('mon','tue'));st=ForecastSettings(ev_schedule_rules=NativeDashboardRuntime._ev_schedule_parse(cfg))
        monday=datetime(2027,1,11,20,0,tzinfo=SYDNEY).timestamp()
        provider=Forecast(inputs(),st,clock=lambda:monday)
        executor=object.__new__(Controller);executor.forecast=provider;executor.clock=lambda:monday
        windows,complete=executor._planned_ev_windows()
        self.assertTrue(complete)
        self.assertEqual(len(windows),2)
        self.assertLess(windows[0][1],windows[1][0])
        self.assertTrue(all(a.tzinfo==timezone.utc and b.tzinfo==timezone.utc for a,b in windows))

    def test_engine_q4_uses_occurrence_end_and_dst_omission_is_unavailable(self):
        start=datetime(2027,1,12,12,0,tzinfo=timezone.utc)
        plant=Plant(capacity_kwh=20,soc_kwh=15,reserve_kwh=5,charge_kw=12,
                    discharge_kw=12,pcs_kw=12,site_import_kw=12,eta_charge=1,
                    eta_discharge=1,normal_sell_cutoff_pct=20)
        dawn=start+timedelta(days=1)
        slots=[Slot(start,60,0,0,100,60,True),
               Slot(dawn,60,1,.5,100,5,True,reserve_kwh=5),
               Slot(dawn+timedelta(hours=1),60,1,.5,100,5,True,reserve_kwh=5),
               Slot(dawn+timedelta(hours=2),60,1,.5,100,5,True,reserve_kwh=5)]
        event=(dawn+timedelta(minutes=30),dawn+timedelta(hours=3))
        scheduled=vo(plant,slots,next_pv_start=1,next_pv_end=4,planned_evs=(event,))
        legacy=vo(plant,slots,next_pv_start=1,next_pv_end=4,planned_ev=event)
        self.assertEqual(scheduled.q4_recovery_available,legacy.q4_recovery_available)
        self.assertAlmostEqual(scheduled.q4_next_cycle_saleable_kwh,
                               legacy.q4_next_cycle_saleable_kwh)
        incomplete=vo(plant,slots,next_pv_start=1,next_pv_end=4,
                      planned_evs=(),ev_schedule_complete=False)
        self.assertFalse(incomplete.q4_recovery_available)
        self.assertIn('recurring EV occurrence',incomplete.q4_unavailable_reason)
        self.assertEqual(_economic_sale_allocation(plant,slots,incomplete,5.,0.)['q2'],{})

    def test_incomplete_schedule_dominates_q4_reason_and_early_recovery(self):
        start=datetime(2027,1,12,12,0,tzinfo=timezone.utc)
        plant=Plant(capacity_kwh=20,soc_kwh=15,reserve_kwh=5,charge_kw=12,
                    discharge_kw=12,pcs_kw=12,site_import_kw=12,eta_charge=1,
                    eta_discharge=1,normal_sell_cutoff_pct=20)
        dawn=start+timedelta(days=1)
        slots=[Slot(start,60,0,0,100,60,True),
               Slot(dawn,60,1,.5,100,5,True,reserve_kwh=5),
               Slot(dawn+timedelta(hours=1),60,1,.5,100,5,True,reserve_kwh=5),
               Slot(dawn+timedelta(hours=2),60,1,.5,100,5,True,reserve_kwh=5)]
        # A valid EV interval that ends beyond PV coverage cannot overwrite
        # the structural incomplete-schedule status or re-enable Q2.
        late=(dawn+timedelta(hours=2),dawn+timedelta(hours=4))
        overwritten=vo(plant,slots,next_pv_start=1,next_pv_end=4,
                       planned_evs=(late,),ev_schedule_complete=False)
        self.assertFalse(overwritten.q4_recovery_available)
        self.assertFalse(overwritten.ev_schedule_complete)
        self.assertIn('recurring EV occurrence',overwritten.q4_unavailable_reason)
        self.assertEqual(_economic_sale_allocation(plant,slots,overwritten,5.,0.)['q2'],{})

        # Even without another interval to overwrite the reason, reaching the
        # recovery target at dawn cannot qualify Q4 while the schedule is
        # incomplete and the next PV boundary is not covered.
        early=vo(plant,slots[:2],next_pv_start=1,next_pv_end=None,
                 planned_evs=(),ev_schedule_complete=False)
        self.assertFalse(early.q4_recovery_available)
        self.assertFalse(early.ev_schedule_complete)
        self.assertIn('recurring EV occurrence',early.q4_unavailable_reason)
        self.assertEqual(_economic_sale_allocation(plant,slots[:2],early,5.,0.)['q2'],{})

    def test_live_meter_and_scheduled_forecast_are_never_summed(self):
        cfg=rows(('tue',));st=ForecastSettings(ev_schedule_rules=NativeDashboardRuntime._ev_schedule_parse(cfg))
        start=datetime(2027,1,12,21,0,tzinfo=SYDNEY).timestamp()
        i=inputs(observed_at=start,observation_valid_until=start+120,
            ev_active=True,ev_active_until=start+1800,ev_power_kw=3.)
        provider=Forecast(i,st,clock=lambda:start+1)
        self.assertEqual(provider._ev_average_kw(start,start+1800),st.ev_schedule_kw)
        # Outside a scheduled event, true meter zero is not promoted to load.
        zero=Forecast(inputs(observed_at=start,observation_valid_until=start+120,
            ev_active=True,ev_active_until=start+1800,ev_power_kw=0.),ForecastSettings(),
            clock=lambda:start+1)
        self.assertEqual(zero._ev_average_kw(start,start+1800),0.)

    def test_weekly_draw_matches_calibrated_oneoff_and_committed_power_stays_booked(self):
        start=datetime(2027,1,12,21,0,tzinfo=SYDNEY).timestamp()
        kw=round(min(7.3,26*.95*.24),3)
        cfg=rows(('tue',))
        st=ForecastSettings(ev_schedule_rules=NativeDashboardRuntime._ev_schedule_parse(cfg),
                            ev_schedule_kw=kw)
        recurring=Forecast(inputs(),st,clock=lambda:start)._ev_average_kw(start,start+2*3600)
        oneoff_inputs=inputs(ev_plan_committed=True,ev_plan_start=start,
            ev_plan_end=start+2*3600,ev_plan_expires_at=start+2*3600,
            ev_plan_kw=kw)
        oneoff=Forecast(oneoff_inputs,st,clock=lambda:start)._ev_average_kw(start,start+2*3600)
        self.assertEqual(recurring,oneoff)
        weekly_slots=Forecast(inputs(),st,clock=lambda:SLOT+1).snapshot(SLOT)['slots']
        oneoff_slots=Forecast(oneoff_inputs,st,clock=lambda:SLOT+1).snapshot(SLOT)['slots']
        self.assertEqual(weekly_slots,oneoff_slots)
        changed=round(min(7.3,30*.95*.24),3)
        updated=Forecast(inputs(ev_plan_committed=True,ev_plan_start=start,
            ev_plan_end=start+2*3600,ev_plan_expires_at=start+2*3600,
            ev_plan_kw=kw),ForecastSettings(ev_schedule_rules=NativeDashboardRuntime._ev_schedule_parse(cfg),
                                             ev_schedule_kw=changed),
            clock=lambda:start)._ev_average_kw(start,start+2*3600)
        self.assertEqual(updated,kw)

    def test_stage_apply_and_reconstructed_adapter_persist_without_plan_or_device_write(self):
        endpoint,app=fixture(int(stamp('2027-01-12T18:00:00+11:00')),
                    dispatch=synthetic_dispatch_settings(),synthetic_history=True)
        install_initial_states(endpoint,app)
        app.connect();app.control_enabled=True
        self.addCleanup(lambda:None if app.closed else app.stop())
        app.source.inputs=replace(app.source.inputs,raw_pv_points=inputs().raw_pv_points,
            pv_issued_at=SLOT,pv_forecast_valid_until=SLOT+30*3600)
        app.safe(operator_release=True)
        self.assertFalse(app.ctrl.armed)
        adapter=NativeDashboardRuntime(app);before=app.source.settings.ev_schedule_rules
        writes_before=len(getattr(app.ctrl.dev,'writes',()))
        state=adapter.state();field=next(x for x in state['settings']['fields'] if x['key']=='ev_schedule_rules')
        self.assertEqual(field['value'],NativeDashboardRuntime._ev_schedule_ui(before))
        staged=rows(('tue',));old_token=state['settings']['draft_token']
        adapter.dispatch('settings_stage',{'key':'ev_schedule_rules','value':staged,'draft_token':old_token})
        self.assertEqual(app.source.settings.ev_schedule_rules,before)
        state=adapter.state();self.assertEqual(state['settings']['draft_status'],'Changed')
        self.assertEqual(next(x for x in state['settings']['fields'] if x['key']=='ev_schedule_rules')['value'],staged)
        adapter.dispatch('settings_apply',{'draft_token':state['settings']['draft_token']})
        self.assertEqual(app.source.settings.ev_schedule_rules,NativeDashboardRuntime._ev_schedule_parse(staged))
        self.assertEqual(len(getattr(app.ctrl.dev,'writes',())),writes_before)
        self.assertFalse(app.source.inputs.ev_plan_committed)
        self.assertTrue(callable(getattr(app.ctrl.forecast,'planned_ev_schedule',None)))
        app.preview_key=('stale','same-slot')
        windows,complete=app.ctrl._planned_ev_windows()
        self.assertTrue(complete)
        self.assertEqual(len(windows),1)
        self.assertEqual(windows[0][1]-windows[0][0],timedelta(hours=2))
        now=int(app.peer.t)
        app.plan(now+900,now+4500)
        booked=app.source.inputs.ev_plan_kw
        state=adapter.state()
        adapter.dispatch('settings_stage',{'key':'charger_a','value':30.,
            'draft_token':state['settings']['draft_token']})
        state=adapter.state()
        adapter.dispatch('settings_apply',{'draft_token':state['settings']['draft_token']})
        self.assertIsNone(app.preview_key)
        self.assertAlmostEqual(app.source.settings.ev_schedule_kw,
                               round(min(7.3,30*.97*.24),3))
        self.assertEqual(app.source.inputs.ev_plan_kw,booked)
        self.assertEqual(len(getattr(app.ctrl.dev,'writes',())),writes_before)
        restarted=NativeDashboardRuntime(app)
        self.assertEqual(restarted.source.settings.ev_schedule_rules,NativeDashboardRuntime._ev_schedule_parse(staged))
        self.assertAlmostEqual(restarted.source.settings.ev_schedule_kw,round(min(7.3,30*.97*.24),3))
        self.assertEqual(restarted.source.inputs.ev_plan_kw,booked)
        self.assertTrue(restarted.source.inputs.ev_plan_committed)

    def test_settings_json_without_new_field_keeps_disabled_default(self):
        policy,settings,cal=NativeDashboardRuntime._settings_from_json(
            NativeDashboardRuntime._settings_json(__import__('host').Policy(
                ((360,.1),(720,.1),(1080,.1)),False,.2,0.,0.),ForecastSettings(),
                {'charger_a':26.,'factor':.95,'kwh_per_soc':1.25}))
        self.assertEqual(settings.ev_schedule_rules,DEFAULT_EV_SCHEDULE_RULES)
        self.assertEqual(settings.ev_schedule_kw,round(min(7.3,26*.95*.24),3))


if __name__=='__main__':unittest.main()
