"""Atomic reconciliation of off-lock Recorder results with active live state."""
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase
import sqlite3
from forecaster import ForecastInputs,ForecastSettings
from recorder_recovery import config_key
from runtime import Runtime

class RecoveryApply(TestCase):
    def fixture(self,fail=False):
        source=SimpleNamespace(inputs=ForecastInputs(0.,50.,0.,(),tuple([0.]*24),0.),
                               settings=ForecastSettings())
        base=dict(t=1800,e=1800,g=1845,p=1200,q=1,u=1,m=.2,h=90,s=0,f=0.,a=0.,r=0)
        nxt=dict(base,t=2100,e=2100,g=2145,m=.25)
        db=sqlite3.connect(':memory:')
        db.execute('create table model(m real)')
        db.execute('insert into model values (.2)')
        db.commit()
        local=SimpleNamespace(l={'raw':deepcopy(base),'shaded':deepcopy(base)},db=db)
        def save():
            db.execute('update model set m=?',(local.l['raw']['m'],))
            if fail:raise sqlite3.OperationalError('synthetic failure')
            db.commit()
        local.save=save
        obj=SimpleNamespace(history_recovery_result=(1,config_key(source.inputs,source.settings),
                            (deepcopy(base),deepcopy(base)),{'raw':deepcopy(nxt),'shaded':deepcopy(nxt)}),
                            history_recovery_generation=1,local=local,source=source,errors={})
        self.addCleanup(db.close)
        return obj

    def test_live_dynamic_input_changes_do_not_discard_candidate(self):
        obj=self.fixture()
        obj.source.inputs=replace(obj.source.inputs,soc=70.,observed_at=2200)
        Runtime._apply_history_recovery(obj)
        self.assertEqual(obj.local.l['raw']['m'],.25)
        self.assertEqual(obj.local.db.execute('select m from model').fetchone()[0],.25)

    def test_unqualified_live_marker_merges_without_double_count(self):
        obj=self.fixture()
        for state in obj.local.l.values():state['e']=2400
        Runtime._apply_history_recovery(obj)
        self.assertEqual(obj.local.l['raw']['t'],2100)
        self.assertEqual(obj.local.l['raw']['e'],2400)
        self.assertEqual(obj.local.l['raw']['s'],0)

    def test_newer_live_qualified_evidence_is_not_overwritten(self):
        obj=self.fixture()
        obj.local.l['raw'].update(t=2400,g=2445,m=.3)
        Runtime._apply_history_recovery(obj)
        self.assertEqual(obj.local.l['raw']['m'],.3)

    def test_failed_persistence_rolls_back_both_memory_and_database(self):
        obj=self.fixture(fail=True)
        Runtime._apply_history_recovery(obj)
        self.assertEqual(obj.local.l['raw']['m'],.2)
        self.assertEqual(obj.local.db.execute('select m from model').fetchone()[0],.2)
        self.assertIn('learning_history',obj.errors)


    def test_empty_checkpoint_can_merge_initial_unqualified_live_marker(self):
        obj=self.fixture()
        generation,key,_,candidate=obj.history_recovery_result
        obj.history_recovery_result=(generation,key,({},{}),candidate)
        marker=dict(t=0,g=0,e=2400,q=1,u=1,m=0.,s=0,f=0.,a=0.,r=0)
        obj.local.l.update(raw=deepcopy(marker),shaded=deepcopy(marker))
        Runtime._apply_history_recovery(obj)
        self.assertEqual(obj.local.l['raw']['m'],.25)
        self.assertEqual(obj.local.l['raw']['e'],2400)
        self.assertEqual(obj.local.l['raw']['t'],2100)
