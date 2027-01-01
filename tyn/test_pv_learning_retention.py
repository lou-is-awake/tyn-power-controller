"""Regression tests for retaining learned PV state across rejected intervals."""
from unittest import TestCase
from migration import update


class LearningRetention(TestCase):
    def setUp(self):
        self.tick=1_800_300
        self.poll=1_799_900
        self.old=dict(t=self.tick-300,p=self.poll-300,q=1,u=1,g=self.tick-250,
                      e=self.tick-300,m=.27,h=105,s=0,f=0.,a=0.,r=0)
        self.ob=dict(t=self.tick-300,p=self.poll,q=1,u=1,v=True,k=.9,
                     w=3400.,j=self.tick-255)
        self.good={'reason':'usable','actual':2100.}

    def test_rejected_or_missing_bin_does_not_erase_or_redate_model(self):
        for reason in ('gap_or_reset','missing_or_invalid','invalid_issue',
                       'invalid_stats','plant_not_normal'):
            with self.subTest(reason=reason):
                got=update(self.old,self.tick,self.poll,True,True,self.ob,
                           {'reason':reason,'actual':-1},self.tick+50)
                self.assertEqual(got['m'],self.old['m'])
                self.assertEqual(got['t'],self.old['t'])
                self.assertEqual(got['g'],self.old['g'])
                self.assertEqual(got['e'],self.tick)
                self.assertEqual(got['s'],0)

    def test_valid_new_solcast_vintage_continues_qualified_sequence(self):
        # The previous interval was qualified against an earlier Solcast poll;
        # current interval has its own independently qualified poll/observation.
        got=update(self.old,self.tick,self.poll,True,True,self.ob,self.good,self.tick+50)
        self.assertEqual(got['p'],self.poll)
        self.assertEqual(got['t'],self.tick)
        self.assertGreaterEqual(got['m'],self.old['m'])

    def test_genuine_forecast_observation_mismatch_blocks_only_this_bin(self):
        stale=dict(self.ob,p=self.poll-1)
        got=update(self.old,self.tick,self.poll,True,True,stale,self.good,self.tick+50)
        self.assertEqual(got['m'],self.old['m'])
        self.assertEqual(got['t'],self.old['t'])
        self.assertEqual(got['g'],self.old['g'])
        self.assertEqual(got['e'],self.tick)

    def test_disabled_or_changed_shading_does_not_reuse_model(self):
        got=update(self.old,self.tick,self.poll,False,True,self.ob,self.good,self.tick+50)
        self.assertEqual(got['m'],0.)
        self.assertEqual(got['t'],self.tick)

    def test_next_qualified_interval_resumes_after_gap_without_fabricated_freshness(self):
        rejected=update(self.old,self.tick,self.poll,True,True,self.ob,
                        {'reason':'gap_or_reset','actual':-1},self.tick+50)
        next_tick=self.tick+300
        next_ob=dict(self.ob,t=self.tick,p=self.poll+300,j=next_tick-255)
        resumed=update(rejected,next_tick,self.poll+300,True,True,next_ob,
                       self.good,next_tick+50)
        self.assertEqual(resumed['m'],self.old['m'])
        self.assertEqual(resumed['t'],next_tick)
        self.assertEqual(resumed['e'],next_tick)


    def test_prior_day_model_not_reused_by_new_day_evidence(self):
        from datetime import datetime
        from migration import Z
        tick=datetime(2027,1,2,0,5,tzinfo=Z).timestamp()
        old=dict(self.old,t=tick-600,e=tick-300,g=tick-555)
        ob=dict(self.ob,t=tick-300,j=tick-255)
        got=update(old,tick,self.poll,True,True,ob,self.good,tick+45)
        self.assertEqual(got['m'],0.)
        self.assertEqual(got['t'],tick)
