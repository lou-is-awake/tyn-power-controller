"""Synthetic HA Recorder replay qualification; no household data or live writes."""
from datetime import datetime,timezone
from types import SimpleNamespace
from unittest import TestCase
from forecaster import ForecastInputs,ForecastSettings
from recorder_recovery import replay,ROLES

def stamp(t):return datetime.fromtimestamp(t,timezone.utc).isoformat()
def state(t,value,unit=None):
    attrs={} if unit is None else {'unit_of_measurement':unit}
    return {'state':str(value),'entity_id':'sensor.synthetic','last_updated':stamp(t),'attributes':attrs}

def inputs():return ForecastInputs(0.,50.,0.,(),tuple([0.]*24),0.)

class RecorderRecovery(TestCase):
    def fixture(self,base,invalid=False):
        h={role:[] for role in ROLES}
        for role,value,unit in [('pv',2100,'W'),('soc',60,'%'),('running','Normal',None),
              ('grid','On Grid',None),('remote','on',None),('field','estimate',None),
              ('ems','Remote EMS',None),('alarms','No Alarm',None)]:
            h[role].append(state(base-360,value,unit))
        for n in range(3):
            start=base+n*300
            if n==0:h['poll'].append(state(start-240,stamp(start-240)))
            h['power_now'].append(state(start+.269,3400+n,'W'))
            if invalid and n==1:
                h['field'].append(state(start+120,'unavailable'))
            if invalid and n==2:
                h['field'].append(state(start,'estimate'))
        return h

    def test_three_fully_covered_qualified_bins_replay_once_using_original_vintages(self):
        base=1_800_000.
        old=dict(raw=dict(t=base,e=base,p=base-300,q=0,u=1,g=base,m=0.,h=90,s=0,f=0.,a=0.,r=0),
                 shaded=dict(t=base,e=base,p=base-300,q=0,u=1,g=base,m=0.,h=90,s=0,f=0.,a=0.,r=0))
        src=SimpleNamespace(inputs=inputs(),settings=ForecastSettings(pv_shading_enabled=False,pv_adaptive_enabled=True))
        got=replay(src,old,self.fixture(base),base+945)
        self.assertIsNotNone(got)
        self.assertGreater(got['raw']['m'],0)
        self.assertEqual(got['raw']['t'],base+900)
        self.assertEqual(got['raw']['g'],base+945)
        self.assertEqual(got['raw']['p'],base-240)

    def test_unknown_state_invalidates_only_affected_bin_and_does_not_fabricate_model_time(self):
        base=1_800_000.
        old=dict(raw=dict(t=base,e=base,p=base-300,q=0,u=1,g=base,m=.2,h=90,s=0,f=0.,a=0.,r=0),
                 shaded=dict(t=base,e=base,p=base-300,q=0,u=1,g=base,m=.2,h=90,s=0,f=0.,a=0.,r=0))
        src=SimpleNamespace(inputs=inputs(),settings=ForecastSettings(pv_shading_enabled=False,pv_adaptive_enabled=True))
        history=self.fixture(base,invalid=True)
        partial=replay(src,old,history,base+645)
        self.assertIsNotNone(partial)
        self.assertEqual(partial['raw']['t'],base+300)
        self.assertEqual(partial['raw']['g'],base+345)
        self.assertEqual(partial['raw']['e'],base+600)
        self.assertEqual(partial['raw']['s'],0)
        got=replay(src,old,history,base+945)
        self.assertIsNotNone(got)
        self.assertEqual(got['raw']['t'],base+900)
        self.assertEqual(got['raw']['g'],base+945)
        self.assertGreaterEqual(got['raw']['m'],.2)

    def test_missing_boundary_or_stale_window_returns_no_partial_candidate(self):
        base=1_800_000.
        old={'raw':dict(t=base,e=base,q=0,u=1,g=base,m=.2),
             'shaded':dict(t=base,e=base,q=0,u=1,g=base,m=.2)}
        src=SimpleNamespace(inputs=inputs(),settings=ForecastSettings(pv_shading_enabled=False,pv_adaptive_enabled=True))
        history=self.fixture(base)
        history['soc']=[]
        self.assertIsNone(replay(src,old,history,base+945))
        self.assertIsNone(replay(src,old,self.fixture(base),base+3*3600))

    def test_freshness_never_inferred_from_query_boundary_or_future_report(self):
        from recorder_recovery import _observation,recovery_window
        base=1_800_000.
        h=self.fixture(base)
        self.assertEqual(recovery_window(base,base+300),None)
        self.assertEqual(recovery_window(base,base+345),(base-360,base+345))
        self.assertIsNotNone(_observation(h['power_now'],h['poll'],base+45,base,base+300))
        self.assertIsNone(_observation([state(base-360,3400,'W')],h['poll'],base+45,base,base+300))
        self.assertIsNone(_observation([state(base+46,3400,'W')],h['poll'],base+45,base,base+300))

    def test_issue_revision_between_start_and_assessment_rejects_bin_only(self):
        from recorder_recovery import _observation
        base=1_800_000.
        h=self.fixture(base)
        # An issue changes 60s into the first bin; second and later use
        # independently qualified observations from that newer issue.
        h['poll'].append(state(base+60,stamp(base+60)))
        self.assertIsNone(_observation(h['power_now'],h['poll'],base+45,base,base+300))
        result=_observation(h['power_now'],h['poll'],base+345,base+300,base+600)
        self.assertEqual(result['p'],base+60)

    def test_high_soc_not_qualified_without_export_policy_history(self):
        base=1_800_000.
        h=self.fixture(base);h['soc']=[state(base-360,99,'%')]
        old=dict(raw=dict(t=base,e=base,p=base-300,q=0,u=1,g=base,m=.2,h=90,s=0,f=0.,a=0.,r=0),
                 shaded=dict(t=base,e=base,p=base-300,q=1,u=1,g=base,m=.2,h=90,s=0,f=0.,a=0.,r=0))
        src=SimpleNamespace(inputs=inputs(),settings=ForecastSettings(pv_shading_enabled=False,pv_adaptive_enabled=True))
        got=replay(src,old,h,base+945)
        self.assertEqual(got['raw']['m'],.2)
        self.assertEqual(got['raw']['g'],base)
        self.assertEqual(got['raw']['e'],base+900)

    def test_idempotency_while_new_bin_not_yet_settled(self):
        base=1_800_000.
        old=dict(raw=dict(t=base,e=base,p=base-300,q=0,u=1,g=base,m=0.,h=90,s=0,f=0.,a=0.,r=0),
                 shaded=dict(t=base,e=base,p=base-300,q=1,u=1,g=base,m=0.,h=90,s=0,f=0.,a=0.,r=0))
        src=SimpleNamespace(inputs=inputs(),settings=ForecastSettings(pv_shading_enabled=False,pv_adaptive_enabled=True))
        got=replay(src,old,self.fixture(base),base+945)
        self.assertIsNone(replay(src,got,self.fixture(base),base+945))
        self.assertIsNone(replay(src,old,self.fixture(base),base+300))

    def test_no_checkpoint_rebuilds_from_recent_same_day_recorder_not_app_observations(self):
        base=1_800_000.
        src=SimpleNamespace(inputs=inputs(),settings=ForecastSettings(pv_shading_enabled=False,pv_adaptive_enabled=True))
        history=self.fixture(base)
        # At least four valid observations to initialize and establish 3-bin streak.
        history['power_now'].append(state(base+900+.269,3400,'W'))
        history['power_now'].append(state(base+1200+.269,3400,'W'))
        old={'raw':{},'shaded':{}}
        got=replay(src,old,history,base+1545)
        self.assertIsNotNone(got)
        self.assertGreater(got['raw']['m'],0.)
        self.assertEqual(got['raw']['t'],base+1500)
        self.assertEqual(got['raw']['g'],base+1545)

    def test_old_checkpoint_does_not_carry_old_correction_into_new_bounded_rebuild(self):
        base=1_800_000.
        prior=dict(t=base-10800,e=base-10800,p=base-11000,q=0,u=1,g=base-10755,
                   m=.7,h=180,s=0,f=0.,a=0.,r=0)
        old={'raw':prior,'shaded':dict(prior,q=1)}
        src=SimpleNamespace(inputs=inputs(),settings=ForecastSettings(pv_shading_enabled=False,pv_adaptive_enabled=True))
        h=self.fixture(base)
        h['power_now'].append(state(base+900+.269,3400,'W'))
        h['power_now'].append(state(base+1200+.269,3400,'W'))
        got=replay(src,old,h,base+1545)
        self.assertGreater(got['raw']['m'],0)
        self.assertLess(got['raw']['m'],.3)
        self.assertEqual(got['raw']['g'],base+1545)
