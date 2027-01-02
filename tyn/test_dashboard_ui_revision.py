"""Regression checks for the production dashboard screen contract."""
import unittest
from datetime import datetime
from html.parser import HTMLParser
from zoneinfo import ZoneInfo

from dashboard import NativeDashboardRuntime, dashboard_html, ev_start_options
from native import fixture, synthetic_dispatch_settings
from runtime import stamp
from test_native_qualification import install_initial_states


class IdCounter(HTMLParser):
    def __init__(self):
        super().__init__(); self.ids=[]
    def handle_starttag(self, tag, attrs):
        value=dict(attrs).get('id')
        if value:self.ids.append(value)


ZONE=ZoneInfo('Australia/Sydney')


class DashboardUiRevisionTests(unittest.TestCase):
    def test_settings_targets_are_unique_and_ev_schedule_uses_live_contract_fields(self):
        html=dashboard_html('a'*32).decode()
        parser=IdCounter();parser.feed(html)
        duplicates=sorted({x for x in parser.ids if parser.ids.count(x)>1})
        self.assertEqual(duplicates,[])
        self.assertEqual(parser.ids.count('ev-settings-fields'),1)
        self.assertEqual(parser.ids.count('ac-settings-fields'),1)
        self.assertIn('set.active_ev_schedule_rules',html)
        self.assertIn('s.forecast_model?.ev_schedule',html)
        self.assertIn('occurrences_in_covered_horizon',html)
        self.assertIn('overridden_occurrences',html)
        self.assertIn("data-setting-key=\"ev_schedule_rules\"",html)
        self.assertIn("clearEditCache(panel);edited=false;notice('');refresh();return",html)
        self.assertIn('function editKey(x)',html)
        self.assertIn('invalidateStaleEdits(s)',html)
        self.assertIn('TYN Power Controller 1.1.2',html)
        self.assertIn('settings_draft_token',html)
        self.assertNotIn('Up next',html)
        self.assertNotIn('next-plan',html)
        self.assertNotIn('next-detail',html)
        self.assertNotIn('Saved revision',html)
        self.assertNotIn('Settings revision',html)
        self.assertIn("curtailment_threshold:'0.01'",html)
        self.assertIn('Curtailment threshold',html)
        self.assertIn('Historical SAFE readback snapshot',html)
        self.assertIn('Final SAFE readback pending',html)
        self.assertIn('Read-only advisory',html)
        self.assertNotIn('Schedule editing is in Settings',html)

    def test_new_plan_default_uses_first_valid_quarter_not_saved_preference(self):
        at=datetime(2026,1,15,10,42,tzinfo=ZONE).timestamp()
        options,default=ev_start_options(at,ZONE)
        self.assertEqual(options[0]['label'],'Today 10:45')
        self.assertEqual(default,options[0]['value'])
        self.assertEqual(len(options),96)
        # A historical saved 07:30 preference is not an argument to this
        # helper and cannot become the new form default.
        self.assertNotIn('07:30',default)

    def test_minimum_lead_and_midnight_rollover(self):
        at=datetime(2026,1,15,10,43,tzinfo=ZONE).timestamp()
        options,default=ev_start_options(at,ZONE)
        self.assertEqual(options[0]['label'],'Today 11:00')
        self.assertEqual(datetime.fromisoformat(default).timestamp()-at,17*60)
        midnight=datetime(2026,1,15,23,59,tzinfo=ZONE).timestamp()
        options,default=ev_start_options(midnight,ZONE)
        self.assertEqual(options[0]['label'],'Tomorrow 00:15')
        self.assertEqual(datetime.fromisoformat(default).timestamp()-midnight,16*60)
        self.assertTrue(all(datetime.fromisoformat(x['value']).timestamp()>=at+180 for x in ev_start_options(at,ZONE)[0]))

    def test_dst_fold_choices_have_distinct_explicit_offsets(self):
        # Sydney's 2026 autumn fold repeats 02:00; UTC quarter-hours remain
        # unique; local wall time labels simply repeat without zone suffixes.
        at=datetime(2026,4,5,1,30,tzinfo=ZONE,fold=0).timestamp()
        options,_=ev_start_options(at,ZONE)
        values=[x['value'] for x in options]
        labels=[x['label'] for x in options]
        self.assertEqual(len(values),len(set(values)))
        self.assertEqual(labels.count('Today 02:00'),2)
        self.assertTrue(any('02:00:00+11:00' in x for x in values))
        self.assertTrue(any('02:00:00+10:00' in x for x in values))

    def test_state_default_ignores_old_saved_start_but_keeps_it_as_preference_readback(self):
        at=stamp('2026-01-15T10:42:00+11:00')
        endpoint,app=fixture(at,dispatch=synthetic_dispatch_settings(),synthetic_history=True)
        install_initial_states(endpoint,app)
        app.local.l['ev_plan_start_time']='07:30'
        app.peer.t=at
        try:
            app.connect(reconcile_safe=False)
            state=NativeDashboardRuntime(app).state()
            fields={x['key']:x for x in state['forms']['ev']}
            self.assertEqual(fields['start_iso']['options'][0]['label'],'Today 10:45')
            self.assertEqual(fields['start_iso']['value'],fields['start_iso']['options'][0]['value'])
            self.assertEqual(state['ev']['saved_plan_preferences']['start_time'],'07:30')
        finally:
            if not app.closed:app.stop()


if __name__=='__main__':
    unittest.main()
