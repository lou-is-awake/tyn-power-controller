"""Focused regressions for the Beta 8 dashboard/backend boundary."""
import json
import threading
import unittest
from datetime import datetime
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from dashboard import (ActionPending, DraftConflict, NativeDashboardRuntime,
                       SUPERVISOR_INGRESS_PEER, dashboard_html, make_handler)
from native import fixture, synthetic_dispatch_settings
from runtime import stamp
from runtime_types import SAFE
from test_ha_app import (FakeSupervisorHTTP, FakeWS, backend_states,
                         fixture_options, run_once)
from test_native_qualification import install_initial_states
from ha_app import build_runtime

BASE = int(stamp('2026-12-04T12:00:00+11:00'))
CSRF = 'offline-test-csrf-token-0123456789abcd'


class DashboardBackendSafetyTests(unittest.TestCase):
    def _fake_app(self):
        endpoint, app = fixture(BASE, dispatch=synthetic_dispatch_settings(),
                         synthetic_history=True)
        install_initial_states(endpoint, app)
        app.connect()
        # The fixture's gateway is isolated Fake; expose the commissioned
        # dashboard boundary for backend tests without using HA or hardware.
        app.control_enabled = True
        self.addCleanup(lambda: None if app.closed else app.stop())
        return app

    def _server(self, adapter):
        server = ThreadingHTTPServer(('127.0.0.1', 0),
            make_handler(adapter.state, adapter.dispatch, CSRF))
        server._tyn_test_peer_override = SUPERVISOR_INGRESS_PEER
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(server.shutdown)
        self.addCleanup(worker.join, 2)
        self.addCleanup(server.server_close)
        return f'http://127.0.0.1:{server.server_port}'

    def _post(self, base, action, payload):
        req = Request(base + '/api/action',
            data=json.dumps({'action': action, 'payload': payload}).encode(),
            method='POST', headers={'Content-Type': 'application/json',
                                    'X-App-CSRF': CSRF})
        return urlopen(req, timeout=3)

    def test_release_response_and_state_require_verified_safe_readback(self):
        app = self._fake_app()
        adapter = NativeDashboardRuntime(app)
        app.ctrl.arm()
        app.manual_dispatch('export_pv')
        self.assertEqual(app.ctrl.dev.read('mode'), 'sell')
        self.assertEqual(app.ctrl.dev.read('export'), 10.0)
        base = self._server(adapter)

        # A reachable fake device verifies the full SAFE transition before the
        # API reports completion. The response and later state agree.
        with self._post(base, 'release', {}) as response:
            self.assertEqual(response.status, 200)
            body = json.loads(response.read())
        self.assertEqual(body['status'], 'safe_verified')
        self.assertTrue(body['completed'])
        self.assertTrue(body['readback']['verified'])
        self.assertEqual(body['readback']['fields']['mode'], SAFE.mode)
        self.assertEqual(body['readback']['fields']['export'], SAFE.export)
        state = json.loads(urlopen(base + '/api/state', timeout=3).read())
        self.assertEqual(state['execution']['stage'], 'safe_verified')
        self.assertTrue(state['execution']['matches_cached_readback'])
        self.assertEqual(state['dispatch']['release_state'], 'SAFE verified · disarmed')

    def test_failed_release_is_pending_not_accepted_or_reported_safe(self):
        app = self._fake_app()
        adapter = NativeDashboardRuntime(app)
        app.ctrl.arm()
        app.manual_dispatch('export_pv')
        original_write = app.ctrl.dev.write
        app.ctrl.dev.write = lambda _key, _value: (_ for _ in ()).throw(OSError('offline fake write'))
        base = self._server(adapter)
        try:
            with self.assertRaises(HTTPError) as err:
                self._post(base, 'release', {})
            self.assertEqual(err.exception.code, 503)
            body = json.loads(err.exception.read())
            self.assertEqual(body['status'], 'safe_pending')
            self.assertFalse(body['accepted'])
            self.assertFalse(body['completed'])
            self.assertEqual(body['execution']['stage'], 'safe_pending')
            self.assertFalse(body['readback']['verified'])
            self.assertEqual(body['readback']['fields']['mode'], 'sell')
            self.assertEqual(body['readback']['fields']['export'], 10.0)
            state = json.loads(urlopen(base + '/api/state', timeout=3).read())
            self.assertEqual(state['dispatch']['release_state'], 'SAFE pending · device state unverified')
            self.assertEqual(state['execution']['stage'], 'safe_pending')
            self.assertEqual(state['next_action']['title'], 'SAFE pending · no economic intent is active')
        finally:
            app.ctrl.dev.write = original_write

    def test_repeated_release_after_completed_disarm_is_historical_and_does_not_read_or_write(self):
        app = self._fake_app()
        adapter = NativeDashboardRuntime(app)
        app.arm_requested = False
        app.release_complete = True
        app.ctrl.released = True
        app.ctrl.release_pending = False
        app.ctrl.release = lambda: self.fail('repeated release must not call controller.release')
        app.ctrl.readback_snapshot = lambda: self.fail('repeated release must not read device state')

        reply = adapter._release_reply()

        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.body['status'], 'already_disarmed')
        self.assertTrue(reply.body['completed'])
        self.assertFalse(reply.body['readback']['verified'])
        self.assertFalse(reply.body['readback']['fresh'])
        self.assertTrue(reply.body['readback']['historical'])
        self.assertIsNone(reply.body['execution']['profile'])

    def test_sim_step_is_not_an_available_or_callable_production_action(self):
        t = int(stamp('2026-12-29T12:00:00+11:00'))
        options, native, controls = fixture_options(True)
        http = FakeSupervisorHTTP(backend_states(t, native, controls))
        app = build_runtime(options, path=':memory:', token='test-token',
                            http=http, ws=FakeWS)
        self.addCleanup(lambda: None if app.closed else app.stop())
        run_once(app, FakeWS)
        adapter = NativeDashboardRuntime(app)
        writes_before = sum(1 for method, *_ in http.calls if method == 'POST')
        self.assertNotIn('sim_step', adapter.capabilities())
        with self.assertRaises(PermissionError):
            adapter.dispatch('sim_step', {})
        writes_after = sum(1 for method, *_ in http.calls if method == 'POST')
        self.assertEqual(writes_after, writes_before)

    def test_manual_state_keeps_settings_fields_and_separates_selection_from_execution(self):
        app = self._fake_app()
        adapter = NativeDashboardRuntime(app)
        app.ctrl.arm()
        adapter.dispatch('manual_dispatch', {'mode': 'self'})
        state = adapter.state()
        self.assertIsInstance(state['settings']['fields'], dict)
        self.assertEqual(state['execution']['stage'], 'authorized_profile')
        self.assertIn('selected_intent', state)
        self.assertIn('quantities', state['selected_intent'])
        self.assertTrue(state['selected_intent']['execution_relation'])
        self.assertTrue(state['next_action']['title'].startswith('Device profile verified:'))
        json.dumps(state, allow_nan=False)
        base = self._server(adapter)
        fetched = json.loads(urlopen(base + '/api/state', timeout=3).read())
        self.assertIsInstance(fetched['settings']['fields'], dict)
        self.assertIn('selected_intent', fetched)
        self.assertEqual(fetched['execution']['stage'], 'authorized_profile')

    def test_upgrade_reads_v100_saved_settings_after_native_ev_replacement(self):
        app = self._fake_app()
        adapter = NativeDashboardRuntime(app)
        row = app.j.db.execute("SELECT payload FROM app_settings WHERE id=1").fetchone()
        saved = json.loads(row[0])
        saved["forecast"].update(ev_detection_threshold_kw=5.5, ev_detection_hold_seconds=60.0)
        saved["forecast"]["ev_power_cap_kw"] = 6.5
        saved["ev_calibration"]["charger_a"] = 24.0
        with app.j.db:
            app.j.db.execute("UPDATE app_settings SET revision=9,payload=? WHERE id=1",
                             (json.dumps(saved),))
        upgraded = NativeDashboardRuntime(app)
        self.assertEqual(upgraded.settings_revision, 9)
        self.assertEqual(upgraded.source.settings.ev_power_cap_kw, 6.5)
        self.assertEqual(upgraded.active_calibration["charger_a"], 24.0)
        self.assertEqual(upgraded.source.policy, adapter.source.policy)
        self.assertFalse(upgraded.app.ctrl.armed)

    def test_weekly_ev_http_stage_apply_readback_and_conflict_after_verified_disarm(self):
        app=self._fake_app();adapter=NativeDashboardRuntime(app);base=self._server(adapter)
        app.ctrl.arm();app.manual_dispatch('export_pv')
        with self._post(base,'release',{}) as response:
            self.assertEqual(json.loads(response.read())['status'],'safe_verified')
        before=list(app.ctrl.dev.log)
        def get():return json.loads(urlopen(base+'/api/state',timeout=3).read())
        state=get();old_token=state['settings']['draft_token'];rules=state['settings']['active_ev_schedule_rules']
        self.assertEqual(len(rules),7);self.assertFalse(any(x['enabled'] for x in rules))
        staged=[dict(x) for x in rules];staged[0].update(enabled=True,start_local='21:15',duration_hours=2.5)
        malformed=[dict(x) for x in staged];malformed[0]['enabled']=1
        with self.assertRaises(HTTPError) as invalid:self._post(base,'settings_stage',{'key':'ev_schedule_rules','value':malformed,'draft_token':old_token})
        self.assertEqual(invalid.exception.code,400)
        with self._post(base,'settings_stage',{'key':'ev_schedule_rules','value':staged,'draft_token':old_token}) as response:
            self.assertEqual(response.status,202);body=json.loads(response.read())
        current=get();token=body['settings_draft_token'];self.assertEqual(token,current['settings']['draft_token']);self.assertNotEqual(token,old_token)
        self.assertEqual(current['settings']['active_ev_schedule_rules'],rules)
        self.assertEqual(next(x['value'] for x in current['settings']['fields'] if x['key']=='ev_schedule_rules'),staged)
        with self.assertRaises(HTTPError) as stale:self._post(base,'settings_apply',{'draft_token':old_token})
        self.assertEqual(stale.exception.code,409)
        with self._post(base,'settings_apply',{'draft_token':token}) as response:
            self.assertEqual(response.status,202);body=json.loads(response.read())
        current=get();self.assertEqual(current['settings']['active_ev_schedule_rules'],staged);self.assertEqual(body['settings_draft_token'],current['settings']['draft_token']);self.assertFalse(current['controller']['arm_requested'])
        self.assertEqual(current['settings']['draft_status'],'Clean');self.assertFalse(app.source.inputs.ev_plan_committed)
        self.assertEqual(app.ctrl.dev.log,before)
        with self._post(base,'release',{}) as response:
            repeat=json.loads(response.read());self.assertEqual(repeat['status'],'already_disarmed');self.assertFalse(repeat['readback']['fresh'])
        self.assertEqual(app.ctrl.dev.log,before)

    def test_settings_draft_token_rejects_stale_stage_and_apply(self):
        app = self._fake_app()
        adapter = NativeDashboardRuntime(app)
        token1 = adapter.state()['settings']['draft_token']
        adapter.dispatch('settings_stage', {'key': 'spike_threshold',
            'value': 1.2, 'draft_token': token1})
        token2 = adapter.state()['settings']['draft_token']
        self.assertNotEqual(token1, token2)
        with self.assertRaises(DraftConflict):
            adapter.dispatch('settings_stage', {'key': 'negative_import_threshold',
                'value': -0.02, 'draft_token': token1})
        with self.assertRaises(DraftConflict):
            adapter.dispatch('settings_apply', {'draft_token': token1})
        adapter.dispatch('settings_apply', {'draft_token': token2})
        state = adapter.state()
        self.assertEqual(state['settings']['revision'], 2)
        self.assertNotEqual(state['settings']['draft_token'], token2)

    def test_curtailment_http_validation_stage_apply_and_restore(self):
        app=self._fake_app();app.safety_heartbeat.stop()
        app.preview_dispatch=app.dispatch
        adapter=NativeDashboardRuntime(app);base=self._server(adapter)
        initial=adapter.state()['settings']
        self.assertEqual(initial['active']['curtailment_threshold'],.01)
        token=initial['draft_token']; writes=len(app.ctrl.dev.log)
        for value in (-.01,.001,True,"0.03",float('inf')):
            with self.assertRaises(HTTPError) as err:
                self._post(base,'settings_stage',{'key':'curtailment_threshold','value':value,'draft_token':token})
            self.assertEqual(err.exception.code,400)
        with self._post(base,'settings_stage',{'key':'curtailment_threshold','value':.03,'draft_token':token}) as response:
            staged=json.loads(response.read())
        self.assertEqual(adapter.state()['settings']['active']['curtailment_threshold'],.01)
        self.assertEqual(app.ctrl.dispatch.curtailment_threshold_aud_kwh,.01)
        with self._post(base,'settings_restore',{'draft_token':staged['settings_draft_token']}) as response:
            token=json.loads(response.read())['settings_draft_token']
        self.assertEqual(next(f['value'] for f in adapter.state()['settings']['fields'] if f['key']=='curtailment_threshold'),.01)
        with self._post(base,'settings_stage',{'key':'curtailment_threshold','value':.03,'draft_token':token}) as response:
            token=json.loads(response.read())['settings_draft_token']
        with self._post(base,'settings_apply',{'draft_token':token}) as response:
            applied=json.loads(response.read())
        self.assertEqual(applied['message'],'Validated settings applied')
        self.assertEqual(applied['settings_revision'],2)
        self.assertEqual(adapter.state()['settings']['active']['curtailment_threshold'],.03)
        self.assertFalse(app.arm_requested)
        self.assertEqual(len(app.ctrl.dev.log),writes)
        self.assertEqual(app.dispatch.curtailment_threshold_aud_kwh,.03)
        self.assertEqual(app.preview_dispatch.curtailment_threshold_aud_kwh,.03)
        self.assertEqual(app.ctrl.dispatch.curtailment_threshold_aud_kwh,.03)
        # The new persisted setting is installed even if deployment defaults differ.
        app.dispatch=app.ctrl.dispatch=app.preview_dispatch=synthetic_dispatch_settings()
        reloaded=NativeDashboardRuntime(app)
        self.assertEqual(reloaded.state()['settings']['active']['curtailment_threshold'],.03)
        self.assertEqual(app.dispatch.curtailment_threshold_aud_kwh,.03)
        self.assertEqual(app.preview_dispatch.curtailment_threshold_aud_kwh,.03)

    def test_curtailment_apply_refreshes_read_only_advisory_without_actuation(self):
        from test_independent_safety import active_runtime
        from test_disarm_observer import DisarmObserver
        from test_native_qualification import BASE as preview_base
        from runtime import row
        _,app=active_runtime()
        self.addCleanup(lambda: None if app.closed else app.stop())
        app.safety_heartbeat.stop();app.control_enabled=True
        self.assertTrue(app.safe(operator_release=True))
        DisarmObserver.cover_forward_sell_prices(app)
        app.preview_dispatch=app.dispatch
        now=preview_base+30
        app.step(now,[('pv',row(now,2100,'W')),('load',row(now,450,'W')),('soc',row(now,70,'%'))])
        self.assertEqual(app.preview['target']['export_limit_kw'],10.)
        before=list(app.ctrl.dev.log)
        adapter=NativeDashboardRuntime(app)
        adapter.dispatch('settings_stage',{'key':'curtailment_threshold','value':.70,
            'draft_token':adapter.state()['settings']['draft_token']})
        adapter.dispatch('settings_apply',{'draft_token':adapter.state()['settings']['draft_token']})
        self.assertIsNone(app.preview_key)
        self.assertEqual(app.preview['status'],'unavailable')
        app._refresh_read_only_preview(now)
        self.assertEqual(app.preview['status'],'available')
        self.assertEqual(app.preview['target']['export_limit_kw'],0.)
        self.assertTrue(app.preview['read_only'])
        self.assertFalse(app.arm_requested)
        self.assertIsNone(app.ctrl.authorization)
        self.assertEqual(app.ctrl.dev.log,before)

    def test_curtailment_apply_preserves_arm_and_requalifies_auto_authority(self):
        from test_independent_safety import active_runtime
        _,app=active_runtime()
        self.addCleanup(lambda: None if app.closed else app.stop())
        app.safety_heartbeat.stop();app.control_enabled=True
        app.preview_dispatch=app.dispatch
        adapter=NativeDashboardRuntime(app)
        self.assertEqual(app.ctrl.dev.read('mode'),'sell')
        self.assertEqual(app.ctrl.authorization.curtailment_threshold_aud_kwh,.01)
        adapter.dispatch('settings_stage',{'key':'curtailment_threshold','value':.70,
           'draft_token':adapter.state()['settings']['draft_token']})
        adapter.dispatch('settings_apply',{'draft_token':adapter.state()['settings']['draft_token']})
        self.assertTrue(app.arm_requested)
        self.assertTrue(app.ctrl.armed)
        self.assertIsNone(app.ctrl.precomputed_vo)
        self.assertIsNone(app.preview_key)
        self.assertEqual(app.ctrl.dispatch.curtailment_threshold_aud_kwh,.70)
        self.assertEqual(app.ctrl.authorization.curtailment_threshold_aud_kwh,.01)
        app.ctrl.heartbeat_check()
        self.assertTrue(app.arm_requested)
        self.assertTrue(app.ctrl.armed)
        self.assertEqual(app.ctrl.dev.read('mode'),'self')
        self.assertEqual(app.ctrl.dev.read('export'),0)
        app.step(app.peer.t+15)
        self.assertTrue(app.arm_requested)
        self.assertEqual(app.ctrl.dev.read('export'),0)
        if app.ctrl.authorization is not None:
            self.assertEqual(app.ctrl.authorization.curtailment_threshold_aud_kwh,.70)

    def test_validated_glide_apply_while_armed_preserves_authority_and_queues_refresh(self):
        app = self._fake_app()
        adapter = NativeDashboardRuntime(app)
        app.safety_heartbeat.stop()
        app.ctrl.arm()
        app.manual_dispatch('export_pv')
        self.assertTrue(app.ctrl.armed)
        self.assertTrue(app.j.dirty())  # normal owned, verified profile
        mode = app.ctrl.dev.read('mode')
        writes = len(app.ctrl.dev.log)
        app.ctrl.precomputed_vo = {'old': True}
        state = adapter.state()
        initial = state['settings']['draft_token']
        blocks = state['battery']['glide_payload']['blocks']
        enabled = not state['battery']['glide_payload']['enabled']
        adapter.dispatch('backup_glide', {'enabled': enabled, 'blocks': blocks, 'draft_token': initial})
        staged = adapter.state()
        self.assertEqual(staged['settings']['draft_status'], 'Changed')
        self.assertIn('settings_apply', staged['capabilities'])
        with self.assertRaises(DraftConflict):
            adapter.dispatch('settings_apply', {'draft_token': initial})
        adapter.dispatch('settings_apply', {'draft_token': staged['settings']['draft_token']})
        self.assertTrue(app.ctrl.armed)
        self.assertEqual(app.source.policy.glide, enabled)
        self.assertEqual(app.ctrl.dev.read('mode'), mode)
        self.assertEqual(len(app.ctrl.dev.log), writes)
        self.assertIsNone(app.ctrl.precomputed_vo)
        self.assertEqual(adapter.state()['settings']['draft_status'], 'Clean')

    def test_validated_draft_does_not_apply_during_pending_safe_release(self):
        app = self._fake_app()
        adapter = NativeDashboardRuntime(app)
        app.safety_heartbeat.stop()
        initial = adapter.state()['settings']['draft_token']
        adapter.dispatch('settings_stage', {'key': 'spike_threshold', 'value': 1.2, 'draft_token': initial})
        staged = adapter.state()
        app.ctrl.safety_pending = True
        with self.assertRaisesRegex(ValueError, 'pending SAFE release'):
            adapter.dispatch('settings_apply', {'draft_token': staged['settings']['draft_token']})
        self.assertEqual(adapter.state()['settings']['draft_status'], 'Changed')
        self.assertEqual(adapter.state()['settings']['revision'], staged['settings']['revision'])

    def test_stale_token_http_response_is_explicit_conflict(self):
        app = self._fake_app()
        adapter = NativeDashboardRuntime(app)
        token = adapter.state()['settings']['draft_token']
        adapter.dispatch('settings_stage', {'key': 'spike_threshold',
            'value': 1.2, 'draft_token': token})
        base = self._server(adapter)
        with self.assertRaises(HTTPError) as err:
            self._post(base, 'settings_apply', {'draft_token': token})
        self.assertEqual(err.exception.code, 409)
        body = json.loads(err.exception.read())
        self.assertEqual(body['status'], 'draft_conflict')
        self.assertTrue(body['refresh_state'])

    def test_ev_two_tab_stage_identity_blocks_stale_stage_and_commit(self):
        app = self._fake_app()
        adapter = NativeDashboardRuntime(app)
        base = self._server(adapter)
        initial = json.loads(urlopen(base + '/api/state', timeout=3).read())
        tab_a_stage_token = initial['ev']['stage_token']
        tab_b_stale_stage_token = initial['ev']['stage_token']
        start = datetime.fromtimestamp(app.peer.t + 900, app.source.zone).isoformat()

        stage_a = {'method': 'Duration', 'start_iso': start, 'start_soc': None,
                   'target_soc': None, 'duration_hours': .5,
                   'stage_token': tab_a_stage_token}
        with self._post(base, 'ev_plan_stage', stage_a) as response:
            self.assertEqual(response.status, 200)
            body_a = json.loads(response.read())
        self.assertEqual(body_a['status'], 'ev_staged')
        token_a = body_a['draft_token']
        self.assertTrue(token_a)
        current = json.loads(urlopen(base + '/api/state', timeout=3).read())
        self.assertNotEqual(current['ev']['stage_token'], tab_b_stale_stage_token)

        stage_b_stale = {**stage_a, 'duration_hours': 1.0,
                         'stage_token': tab_b_stale_stage_token}
        with self.assertRaises(HTTPError) as err:
            self._post(base, 'ev_plan_stage', stage_b_stale)
        self.assertEqual(err.exception.code, 409)
        conflict = json.loads(err.exception.read())
        self.assertEqual(conflict['status'], 'draft_conflict')
        self.assertIn('no EV plan was changed', conflict['message'])
        self.assertEqual(adapter.ev_draft['draft_token'], token_a)
        self.assertIsNone(app.d.get('plan_intent'))

        stage_b = {**stage_b_stale, 'stage_token': current['ev']['stage_token']}
        with self._post(base, 'ev_plan_stage', stage_b) as response:
            body_b = json.loads(response.read())
        token_b = body_b['draft_token']
        self.assertNotEqual(token_a, token_b)
        plan_calls = []
        original_plan = app.plan
        app.plan = lambda *args, **kwargs: (plan_calls.append((args, kwargs)),
                                             original_plan(*args, **kwargs))[1]

        with self.assertRaises(HTTPError) as err:
            self._post(base, 'ev_plan_commit', {'draft_token': token_a})
        self.assertEqual(err.exception.code, 409)
        self.assertEqual(json.loads(err.exception.read())['status'], 'draft_conflict')
        self.assertEqual(plan_calls, [])
        self.assertEqual(adapter.ev_draft['draft_token'], token_b)
        self.assertIsNone(app.d.get('plan_intent'))

        with self.assertRaises(HTTPError) as err:
            self._post(base, 'ev_plan_commit', {})
        self.assertEqual(err.exception.code, 409)
        self.assertEqual(plan_calls, [])

        with self._post(base, 'ev_plan_commit', {'draft_token': token_b}) as response:
            self.assertEqual(response.status, 202)
            self.assertTrue(json.loads(response.read())['accepted'])
        self.assertEqual(len(plan_calls), 1)
        self.assertEqual(app.d['plan_intent']['duration_hours'], 1.0)
        self.assertNotIn('draft_token', app.d['plan_intent'])
        self.assertIsNone(adapter.ev_draft)

        current = json.loads(urlopen(base + '/api/state', timeout=3).read())
        post_commit_stage_token = current['ev']['stage_token']
        self.assertNotEqual(post_commit_stage_token, stage_b['stage_token'])
        with self.assertRaises(HTTPError) as err:
            self._post(base, 'ev_plan_cancel', {})
        self.assertEqual(err.exception.code, 409)
        self.assertEqual(len(plan_calls), 1)
        with self._post(base, 'ev_plan_cancel',
                        {'stage_token': post_commit_stage_token}) as response:
            self.assertEqual(response.status, 202)
        self.assertEqual(len(plan_calls), 2)
        self.assertNotIn('plan_intent', app.d)
        self.assertIsNone(adapter.ev_draft)
        self.assertNotEqual(adapter.state()['ev']['stage_token'], post_commit_stage_token)

    def test_ev_browser_keeps_stage_result_token_for_its_commit(self):
        html = dashboard_html(CSRF).decode()
        self.assertIn("stage_token:state?.ev?.stage_token", html)
        self.assertIn("return {draft_token:stagedEV.draft_token}", html)
        self.assertIn("stagedEV={fields,draft_token:obj.draft_token}", html)
        self.assertIn("const value=stagedEV?.fields?.[f.key]??f.value", html)
        self.assertIn("evSummary(stagedEV.fields)", html)
        self.assertIn("r.status===409&&obj.status==='draft_conflict'", html)

    def test_ev_soc_single_tab_stage_commit_and_cancel(self):
        app = self._fake_app()
        adapter = NativeDashboardRuntime(app)
        base = self._server(adapter)
        state = json.loads(urlopen(base + '/api/state', timeout=3).read())
        stage = {'method': 'SOC',
                 'start_iso': datetime.fromtimestamp(app.peer.t + 900, app.source.zone).isoformat(),
                 'start_soc': 20, 'target_soc': 30, 'duration_hours': None,
                 'stage_token': state['ev']['stage_token']}
        with self._post(base, 'ev_plan_stage', stage) as response:
            body = json.loads(response.read())
        self.assertEqual(body['status'], 'ev_staged')
        with self._post(base, 'ev_plan_commit', {'draft_token': body['draft_token']}) as response:
            self.assertEqual(response.status, 202)
        self.assertEqual(app.d['plan_intent']['method'], 'SOC')
        self.assertEqual((app.d['plan_intent']['start_soc'], app.d['plan_intent']['target_soc']), (20, 30))
        state = json.loads(urlopen(base + '/api/state', timeout=3).read())
        with self._post(base, 'ev_plan_cancel', {'stage_token': state['ev']['stage_token']}) as response:
            self.assertEqual(response.status, 202)
        self.assertNotIn('plan_intent', app.d)
        self.assertIsNone(adapter.ev_draft)


if __name__ == '__main__':
    unittest.main()
